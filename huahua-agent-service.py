# -*- coding: utf-8 -*-
"""
huahua-agent-service.py -- resident agent service for a Windows PC.

Runs on the PC in the user's desktop session (scheduled task, /it, /rl HIGHEST,
same pattern as the existing huahua_receiver). Exposes structured JSON tools
over HTTP so the VM can drive the PC without the old push-job / poll / pull
dance, and can read the UI Automation tree instead of guessing pixel
coordinates from screenshots.

Endpoints (all JSON; POST unless noted):
  GET  /health        -> {"ok": true, "version": ..., "uptime_seconds": ...}
                       No token needed when no Authorization header is sent.
                       A present-but-invalid token is still rejected (401).
  POST /run           {"cmd": "...", "timeout": 120} -> stdout/stderr/exit_code.
                       Runs PowerShell on Windows; falls back to /bin/sh on
                       non-Windows hosts (dev/test only).
  POST /read_file     {"path": "..."} -> base64 content + sha256 + size.
  POST /write_file    {"path": "...", "content_b64": "..."} (or "content_text")
                       -> sha256 + size. Atomic write (tmp + rename).
  POST /uia_tree      {"window": "<title substring, empty = foreground>"}
                       -> UI Automation tree as text.
  POST /uia_click     {"window": "...", "title": "...",
                       "control_type": "...", "automation_id": "..."}
                       -> click a control by name/id, not coordinates.
  POST /uia_set_text  {"window": "...", "title": "...", "text": "..."}
                       -> set text of an edit control.
  POST /screenshot    {} -> PNG screenshot as base64.
  POST /launch_app    {"path": "...", "args": "..."} -> pid.
  POST /list_windows  {} -> visible top-level windows.
  POST /mouse         {"action": "click"|"move"|"scroll"|"drag", ...}
                       -> low-level mouse by screen coordinates.
  POST /send_keys     {"keys": "..."} or {"text": "..."}
                       -> real keystrokes / hotkeys.
  POST /idle          {} -> {"idle_seconds": ..., "is_idle": ...}.
  POST /ocr           {"source": "screen"} or {"path": "..."}
                       -> OCR text with bounding boxes (RapidOCR).

Auth:
  Bearer token read from a token file beside this script
  (huahua-agent.token; created with a random value on first start if missing).
  Required on every endpoint except /health (see above).
  The token VALUE is never written to any log.

IP whitelist (others get 403):
  127.0.0.1 and ::1 (localhost) by default. Add your own addresses
  (e.g. your Tailscale IPs) with HUAHUA_AGENT_ALLOWED_IPS,
  comma-separated.

Config precedence: env vars > huahua-agent.env file beside the script > defaults.
  HUAHUA_AGENT_BIND        default 127.0.0.1
  HUAHUA_AGENT_PORT        default 8901
  HUAHUA_AGENT_ALLOWED_IPS (comma-separated)  default 127.0.0.1,::1
  HUAHUA_AGENT_ROOTS (os.pathsep-separated)   default <script dir>
  HUAHUA_AGENT_TOKEN_FILE  default <script dir>/huahua-agent.token

UIA endpoints need pywinauto + a real Windows desktop. Without them (e.g. on
the Linux VM used for development) the service still starts and serves
health/run/file endpoints; UIA endpoints return a clean JSON error
{"ok": false, "error": "uia_unavailable"} instead of crashing.

Security notes:
  - Binds one address only (never 0.0.0.0); no new firewall port is opened,
    it rides the existing Tailscale network.
  - allow_reuse_address is deliberately False: on Windows SO_REUSEADDR lets
    several processes bind the same port (the receiver once piled up 10
    instances this way). A second instance fails to start instead of
    silently duplicating. Bind is retried for up to 5 minutes to cover
    "Tailscale IP not assigned yet at logon" and TIME_WAIT.
  - read_file/write_file stay inside the allowed roots (symlinks/junctions
    resolved); anything outside is rejected with 403.
"""

import base64
import ctypes
import hashlib
import hmac
import io
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "0.1.5"
STARTED_AT = time.time()

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.join(SCRIPT_DIR, "huahua-agent.env")
DEFAULT_TOKEN_FILE = os.path.join(SCRIPT_DIR, "huahua-agent.token")

# ---------------------------------------------------------------- config

def _read_env_file(path):
    values = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                val = val.strip().strip('"').strip("'")
                values[key.strip()] = val
    except FileNotFoundError:
        pass
    except OSError:
        pass
    return values


_ENV_FILE_VALUES = _read_env_file(ENV_FILE)


def _cfg(*names, default=None):
    """Env var (first name wins) > huahua-agent.env file > default."""
    for name in names:
        val = os.environ.get(name)
        if val:
            return val
    for name in names:
        if name in _ENV_FILE_VALUES:
            return _ENV_FILE_VALUES[name]
    return default


BIND = _cfg("HUAHUA_AGENT_BIND", default="127.0.0.1")
try:
    PORT = int(_cfg("HUAHUA_AGENT_PORT", default="8901"))
except ValueError:
    PORT = 8901

_DEFAULT_ROOTS = [SCRIPT_DIR]
_roots_raw = _cfg("HUAHUA_AGENT_ROOTS", default=None)
if _roots_raw:
    ALLOWED_ROOTS = [r for r in _roots_raw.split(os.pathsep) if r.strip()]
else:
    ALLOWED_ROOTS = list(_DEFAULT_ROOTS)

TOKEN_FILE = _cfg("HUAHUA_AGENT_TOKEN_FILE", default=DEFAULT_TOKEN_FILE)

# ---------------------------------------------------------------- logging
# NOTE (2026-11-29): pythonw.exe runs with sys.stderr == None, so any bare
# sys.stderr.write() crashes the process at the first log call -- which
# happens right after the token file is created. That is exactly what was
# seen on the PC: token file exists, but nothing listens and the process
# is gone. Log to a file first; stderr only best-effort.

LOG_FILE = os.path.join(SCRIPT_DIR, "huahua-agent.log")
LOG_MAX_BYTES = 1 * 1024 * 1024


def _rotate_log():
    try:
        if os.path.getsize(LOG_FILE) > LOG_MAX_BYTES:
            try:
                os.replace(LOG_FILE, LOG_FILE + ".1")
            except OSError:
                pass
    except OSError:
        pass


_rotate_log()


def log(msg):
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    line = "[%s] %s\n" % (ts, msg)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass
    try:
        if sys.stderr is not None:
            sys.stderr.write(line)
            sys.stderr.flush()
    except (AttributeError, OSError, ValueError):
        pass


def _log_uncaught(exc_type, exc, tb):
    try:
        import traceback
        log("uncaught exception:\n" + "".join(
            traceback.format_exception(exc_type, exc, tb)))
    except Exception:
        pass


sys.excepthook = _log_uncaught


# ---------------------------------------------------------------- token

def load_or_create_token(path):
    """Read the token file; create a random one if missing. Never log it."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            token = f.read().strip()
        if token:
            log("token loaded from %s" % path)
            return token
    except FileNotFoundError:
        pass
    except OSError as exc:
        log("cannot read token file %s: %s" % (path, exc))
    token = secrets.token_urlsafe(32)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(token + "\n")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass  # Windows: best effort only
    log("token file created at %s (value not logged)" % path)
    return token


TOKEN = load_or_create_token(TOKEN_FILE)

# ---------------------------------------------------------------- guards

_allowed_raw = _cfg("HUAHUA_AGENT_ALLOWED_IPS", default=None)
if _allowed_raw:
    ALLOWED_IPS = {ip.strip() for ip in _allowed_raw.split(",") if ip.strip()}
else:
    ALLOWED_IPS = {"127.0.0.1", "::1"}
MAX_BODY = 16 * 1024 * 1024          # 16 MB request body cap
MAX_FILE = 10 * 1024 * 1024          # 10 MB file read/write cap
MAX_OUTPUT_CHARS = 1_000_000         # per-stream cap for /run output
MAX_TREE_CHARS = 200_000             # cap for /uia_tree output

# pywinauto is Windows-only and needs a desktop. Import once, guarded.
try:
    from pywinauto import Application, Desktop  # noqa: F401
    UIA_AVAILABLE = True
except Exception:
    Application = None
    Desktop = None
    UIA_AVAILABLE = False


def decode_output(raw):
    """PowerShell on the PC emits GBK by default; try UTF-8, fall back to GBK."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gbk", errors="replace")


def truncate(text, limit=MAX_OUTPUT_CHARS):
    if len(text) > limit:
        return text[:limit], True
    return text, False


def within_roots(path):
    """True if the resolved absolute path sits inside an allowed root."""
    try:
        ap = os.path.normcase(os.path.realpath(os.path.abspath(path)))
    except OSError:
        return False
    for root in ALLOWED_ROOTS:
        try:
            r = os.path.normcase(os.path.realpath(os.path.abspath(root)))
        except OSError:
            continue
        try:
            if os.path.commonpath([ap, r]) == r:
                return True
        except ValueError:
            # Different drives on Windows -> not inside this root.
            continue
    return False


# ---------------------------------------------------------------- handlers

def handle_run(payload):
    cmd = payload.get("cmd")
    if not isinstance(cmd, str) or not cmd.strip():
        return 400, {"ok": False, "error": "bad_request",
                     "detail": "field 'cmd' must be a non-empty string"}
    try:
        timeout = int(payload.get("timeout", 120))
    except (TypeError, ValueError):
        timeout = 120
    timeout = max(1, min(timeout, 600))

    ps = shutil.which("powershell") or shutil.which("powershell.exe")
    if ps:
        # Ask PowerShell for UTF-8 output so Chinese comes back clean;
        # GBK fallback in decode_output covers child processes that emit GBK.
        full_cmd = ("[Console]::OutputEncoding = "
                    "[System.Text.Encoding]::UTF8; " + cmd)
        argv = [ps, "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-Command", full_cmd]
    else:
        argv = ["sh", "-c", cmd]  # non-Windows dev/test fallback
    try:
        # CREATE_NO_WINDOW: the service runs under pythonw (no console), so
        # a child powershell.exe would otherwise get its own VISIBLE blue
        # console window on every /run call. Suppress it entirely.
        no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(argv, capture_output=True, timeout=timeout,
                              creationflags=no_window)
    except subprocess.TimeoutExpired:
        return 200, {"ok": False, "error": "timeout",
                     "detail": "command exceeded %d seconds" % timeout}
    except OSError as exc:
        return 500, {"ok": False, "error": "run_failed", "detail": str(exc)}
    out, out_trunc = truncate(decode_output(proc.stdout))
    err, err_trunc = truncate(decode_output(proc.stderr))
    return 200, {"ok": True, "stdout": out, "stderr": err,
                 "exit_code": proc.returncode,
                 "stdout_truncated": out_trunc,
                 "stderr_truncated": err_trunc}


def handle_read_file(payload):
    path = payload.get("path")
    if not isinstance(path, str) or not path:
        return 400, {"ok": False, "error": "bad_request",
                     "detail": "field 'path' is required"}
    if not within_roots(path):
        return 403, {"ok": False, "error": "forbidden",
                     "detail": "path is outside the allowed roots"}
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        return 404, {"ok": False, "error": "not_found", "detail": str(exc)}
    if size > MAX_FILE:
        return 400, {"ok": False, "error": "too_large",
                     "detail": "file exceeds %d bytes" % MAX_FILE}
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as exc:
        return 500, {"ok": False, "error": "read_failed", "detail": str(exc)}
    digest = hashlib.sha256(data).hexdigest()
    return 200, {"ok": True, "path": os.path.abspath(path),
                 "size": len(data), "sha256": digest,
                 "content_b64": base64.b64encode(data).decode("ascii")}


def handle_write_file(payload):
    path = payload.get("path")
    if not isinstance(path, str) or not path:
        return 400, {"ok": False, "error": "bad_request",
                     "detail": "field 'path' is required"}
    if not within_roots(path):
        return 403, {"ok": False, "error": "forbidden",
                     "detail": "path is outside the allowed roots"}
    if "content_b64" in payload:
        try:
            data = base64.b64decode(payload["content_b64"], validate=True)
        except Exception:
            return 400, {"ok": False, "error": "bad_request",
                         "detail": "content_b64 is not valid base64"}
    elif "content_text" in payload:
        if not isinstance(payload["content_text"], str):
            return 400, {"ok": False, "error": "bad_request",
                         "detail": "content_text must be a string"}
        data = payload["content_text"].encode("utf-8")
    else:
        return 400, {"ok": False, "error": "bad_request",
                     "detail": "provide content_b64 or content_text"}
    if len(data) > MAX_FILE:
        return 400, {"ok": False, "error": "too_large",
                     "detail": "content exceeds %d bytes" % MAX_FILE}
    parent = os.path.dirname(os.path.abspath(path))
    if not parent or not os.path.isdir(parent):
        return 400, {"ok": False, "error": "bad_request",
                     "detail": "parent directory does not exist: %s" % parent}
    tmp = os.path.join(parent, ".huahua-agent-tmp-%d" % os.getpid())
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except OSError as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return 500, {"ok": False, "error": "write_failed", "detail": str(exc)}
    digest = hashlib.sha256(data).hexdigest()
    return 200, {"ok": True, "path": os.path.abspath(path),
                 "size": len(data), "sha256": digest}


def _uia_guard():
    if not UIA_AVAILABLE:
        return 200, {"ok": False, "error": "uia_unavailable",
                     "detail": "pywinauto is not available (no Windows desktop)"}
    return None


def _find_window(title_substr):
    """Return the first top-level window whose title contains the substring
    (case-insensitive); empty substring means the foreground window.
    Exact title match wins first, so a helper window like
    'app.mangodisk.desktop-siw' never shadows the real 'MangoDisk'."""
    desktop = Desktop(backend="uia")
    wins = desktop.windows()
    if not title_substr:
        for w in wins:
            try:
                if w.is_active():
                    return w
            except Exception:
                continue
        return wins[0] if wins else None
    needle = title_substr.lower()
    for w in wins:
        try:
            if (w.window_text() or "").lower() == needle:
                return w
        except Exception:
            continue
    for w in wins:
        try:
            if needle in (w.window_text() or "").lower():
                return w
        except Exception:
            continue
    return None


def _find_control(window, title=None, control_type=None, automation_id=None):
    """Best-match descendant control inside a window."""
    descs = window.descendants()
    cands = []
    for d in descs:
        try:
            name = d.window_text() or ""
            ctype = d.element_info.control_type or ""
            aid = ""
            try:
                aid = d.element_info.automation_id or ""
            except Exception:
                pass
            score = 0
            if automation_id and aid == automation_id:
                score += 10
            if control_type and ctype.lower() == control_type.lower():
                score += 5
            if title:
                if name.lower() == title.lower():
                    score += 10  # exact title wins over substring
                elif title.lower() in name.lower():
                    score += 5
                elif not name:
                    score -= 1
            if score > 0:
                cands.append((score, d, name, ctype, aid))
        except Exception:
            continue
    if not cands:
        return None
    cands.sort(key=lambda item: -item[0])
    return cands[0]


def _dump_tree(window):
    """One line per control: type, name, automation id, rectangle.
    (pywinauto 0.6.9's UIAWrapper has no print_control_identifiers --
    that method lives on WindowSpecification -- so walk descendants().)"""
    lines = []
    try:
        lines.append("Window: %r" % (window.window_text() or ""))
    except Exception:
        pass
    try:
        descs = window.descendants()
    except Exception as exc:
        return "descendants() failed: %s" % exc
    for d in descs:
        try:
            name = d.window_text() or ""
            ctype = d.element_info.control_type or ""
            aid = ""
            try:
                aid = d.element_info.automation_id or ""
            except Exception:
                pass
            rect = ""
            try:
                r = d.rectangle()
                rect = " [%d,%d-%d,%d]" % (r.left, r.top, r.right, r.bottom)
            except Exception:
                pass
            lines.append("%s %r aid=%r%s" % (ctype, name, aid, rect))
        except Exception:
            continue
    return "\n".join(lines)


def handle_uia_tree(payload):
    guard = _uia_guard()
    if guard:
        return guard
    title = payload.get("window", "") or ""
    try:
        window = _find_window(title)
        if window is None:
            return 404, {"ok": False, "error": "not_found",
                         "detail": "no window matches %r" % title}
        tree, truncated = truncate(_dump_tree(window), MAX_TREE_CHARS)
        return 200, {"ok": True, "window": window.window_text(),
                     "tree": tree, "truncated": truncated}
    except Exception as exc:
        return 500, {"ok": False, "error": "uia_failed", "detail": str(exc)}


def handle_uia_click(payload):
    guard = _uia_guard()
    if guard:
        return guard
    title = payload.get("title")
    if not isinstance(title, str) or not title:
        return 400, {"ok": False, "error": "bad_request",
                     "detail": "field 'title' is required"}
    try:
        window = _find_window(payload.get("window", "") or "")
        if window is None:
            return 404, {"ok": False, "error": "not_found",
                         "detail": "no window matches"}
        found = _find_control(window, title=title,
                              control_type=payload.get("control_type"),
                              automation_id=payload.get("automation_id"))
        if found is None:
            return 404, {"ok": False, "error": "not_found",
                         "detail": "no control matches title %r" % title}
        _, ctrl, name, ctype, aid = found
        ctrl.set_focus()
        try:
            ctrl.click_input()
        except Exception:
            ctrl.click()
        return 200, {"ok": True, "clicked": {"title": name,
                                              "control_type": ctype,
                                              "automation_id": aid}}
    except Exception as exc:
        return 500, {"ok": False, "error": "uia_failed", "detail": str(exc)}


def handle_uia_set_text(payload):
    guard = _uia_guard()
    if guard:
        return guard
    title = payload.get("title")
    text = payload.get("text")
    if not isinstance(title, str) or not title:
        return 400, {"ok": False, "error": "bad_request",
                     "detail": "field 'title' is required"}
    if not isinstance(text, str):
        return 400, {"ok": False, "error": "bad_request",
                     "detail": "field 'text' must be a string"}
    try:
        window = _find_window(payload.get("window", "") or "")
        if window is None:
            return 404, {"ok": False, "error": "not_found",
                         "detail": "no window matches"}
        found = _find_control(window, title=title,
                              control_type=payload.get("control_type"),
                              automation_id=payload.get("automation_id"))
        if found is None:
            return 404, {"ok": False, "error": "not_found",
                         "detail": "no control matches title %r" % title}
        _, ctrl, name, ctype, aid = found
        ctrl.set_focus()
        try:
            ctrl.set_edit_text(text)
        except Exception:
            ctrl.type_keys(text, with_spaces=True)
        return 200, {"ok": True, "set_text": {"title": name,
                                              "control_type": ctype,
                                              "automation_id": aid}}
    except Exception as exc:
        return 500, {"ok": False, "error": "uia_failed", "detail": str(exc)}


def handle_screenshot(payload):
    # v0.1.4: pywinauto Desktop has no capture_as_image (that method lives
    # on window wrappers, not Desktop) -- the old call always failed with
    # "wrapper method 'capture_as_image' were found". Use PIL ImageGrab
    # instead; Pillow ships with pywinauto so it is always present here.
    # No UIA guard: screenshots do not need pywinauto.
    try:
        from PIL import ImageGrab
        image = ImageGrab.grab()
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        png = buf.getvalue()
        return 200, {"ok": True, "format": "png", "size": len(png),
                     "png_b64": base64.b64encode(png).decode("ascii")}
    except Exception as exc:
        return 500, {"ok": False, "error": "screenshot_failed",
                     "detail": str(exc)}


def handle_launch_app(payload):
    path = payload.get("path")
    if not isinstance(path, str) or not path:
        return 400, {"ok": False, "error": "bad_request",
                     "detail": "field 'path' is required"}
    args = payload.get("args", "")
    if not isinstance(args, str):
        return 400, {"ok": False, "error": "bad_request",
                     "detail": "field 'args' must be a string"}
    try:
        if os.name == "nt":
            import shlex
            argv = [path] + shlex.split(args, posix=False)
        else:
            import shlex
            argv = [path] + shlex.split(args)
        proc = subprocess.Popen(argv)
    except OSError as exc:
        return 500, {"ok": False, "error": "launch_failed",
                     "detail": str(exc)}
    log("launched app: %s (pid %d)" % (path, proc.pid))
    return 200, {"ok": True, "pid": proc.pid, "path": path}


def handle_list_windows(payload):
    guard = _uia_guard()
    if guard:
        return guard
    try:
        desktop = Desktop(backend="uia")
        out = []
        for w in desktop.windows():
            try:
                rect = w.rectangle()
                out.append({"title": w.window_text(), "handle": w.handle,
                            "process_id": w.process_id(),
                            "rect": [rect.left, rect.top,
                                     rect.right, rect.bottom]})
            except Exception:
                continue
        return 200, {"ok": True, "windows": out}
    except Exception as exc:
        return 500, {"ok": False, "error": "uia_failed", "detail": str(exc)}


def handle_mouse(payload):
    """v0.1.5: low-level mouse via pywinauto.mouse (absolute screen pixels).
    {"action": "click", "x": int, "y": int, "button": "left"|"right"|"middle",
     "double": bool}
    {"action": "move", "x": int, "y": int}
    {"action": "scroll", "x": int, "y": int, "clicks": int}  (positive = up)
    {"action": "drag", "x1": int, "y1": int, "x2": int, "y2": int,
     "button": "left"}
    Unlike uia_click (which clicks a named control), this clicks anywhere,
    so it works on UIs that expose no control names.
    """
    guard = _uia_guard()
    if guard:
        return guard
    action = payload.get("action")
    try:
        from pywinauto import mouse as _mouse
        if action == "click":
            x = int(payload.get("x")); y = int(payload.get("y"))
            button = payload.get("button", "left")
            if payload.get("double"):
                _mouse.double_click(button=button, coords=(x, y))
            else:
                _mouse.click(button=button, coords=(x, y))
            return 200, {"ok": True, "mouse": {"action": "click", "x": x,
                                                "y": y, "button": button}}
        if action == "move":
            x = int(payload.get("x")); y = int(payload.get("y"))
            _mouse.move(coords=(x, y))
            return 200, {"ok": True, "mouse": {"action": "move", "x": x, "y": y}}
        if action == "scroll":
            x = int(payload.get("x")); y = int(payload.get("y"))
            clicks = int(payload.get("clicks", 1))
            _mouse.scroll(coords=(x, y), wheel_dist=clicks)
            return 200, {"ok": True, "mouse": {"action": "scroll", "x": x,
                                                "y": y, "clicks": clicks}}
        if action == "drag":
            x1 = int(payload.get("x1")); y1 = int(payload.get("y1"))
            x2 = int(payload.get("x2")); y2 = int(payload.get("y2"))
            button = payload.get("button", "left")
            _mouse.press(button=button, coords=(x1, y1))
            _mouse.move(coords=(x2, y2))
            _mouse.release(button=button, coords=(x2, y2))
            return 200, {"ok": True, "mouse": {"action": "drag", "x1": x1,
                                                "y1": y1, "x2": x2, "y2": y2}}
        return 400, {"ok": False, "error": "bad_request",
                     "detail": "action must be click|move|scroll|drag"}
    except Exception as exc:
        return 500, {"ok": False, "error": "mouse_failed", "detail": str(exc)}


def _escape_keys_literal(text):
    """Escape pywinauto send_keys special chars so plain text types literally."""
    out = []
    for ch in text:
        if ch == "{":
            out.append("{{}")
        elif ch == "}":
            out.append("{}}")
        elif ch in "^%+~()":
            out.append("{" + ch + "}")
        else:
            out.append(ch)
    return "".join(out)


def handle_send_keys(payload):
    """v0.1.5: real keystrokes via pywinauto.keyboard.send_keys.
    {"keys": "..."} -> pywinauto syntax ({ENTER}, ^c, %f, {TAB}, {F5}...)
    {"text": "..."} -> type the literal text (special chars escaped).
    Unlike uia_set_text (which fills an edit control directly), this sends
    actual key events, so it works in any focused field and can do hotkeys.
    """
    guard = _uia_guard()
    if guard:
        return guard
    try:
        from pywinauto import keyboard as _kb
        if isinstance(payload.get("keys"), str):
            _kb.send_keys(payload["keys"], with_spaces=True, with_tabs=True)
            return 200, {"ok": True, "sent_keys": payload["keys"]}
        if isinstance(payload.get("text"), str):
            _kb.send_keys(_escape_keys_literal(payload["text"]),
                          with_spaces=True, with_tabs=True)
            return 200, {"ok": True, "typed_text": payload["text"]}
        return 400, {"ok": False, "error": "bad_request",
                     "detail": "field 'keys' or 'text' is required"}
    except Exception as exc:
        return 500, {"ok": False, "error": "send_keys_failed",
                     "detail": str(exc)}


class _LastInputInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


def handle_idle(payload):
    """v0.1.5: seconds since the last keyboard/mouse input (GetLastInputInfo).
    Returns idle_seconds and is_idle (idle >= 60s). Used before UI automation
    so scheduled jobs don't fight the user while they are using the PC: if they are
    active, tell the user first instead of silently proceeding or skipping.
    No pywinauto needed.
    """
    if os.name != "nt":
        return 200, {"ok": False, "error": "not_windows"}
    try:
        lii = _LastInputInfo()
        lii.cbSize = ctypes.sizeof(_LastInputInfo)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            return 500, {"ok": False, "error": "idle_failed"}
        now = ctypes.windll.kernel32.GetTickCount()
        idle_ms = (now - lii.dwTime) & 0xFFFFFFFF
        idle_s = idle_ms / 1000.0
        return 200, {"ok": True, "idle_seconds": round(idle_s, 1),
                     "is_idle": idle_s >= 60}
    except Exception as exc:
        return 500, {"ok": False, "error": "idle_failed", "detail": str(exc)}


_OCR_ENGINE = None


def _get_ocr_engine():
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR
        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def handle_ocr(payload):
    """v0.1.5: OCR text in a screenshot or an image file (RapidOCR, zh+en).
    {"source": "screen"} -> screenshot the desktop and OCR it.
    {"path": "..."} -> OCR the image file at path (must be under allowed roots).
    Returns [{text, box [[x,y]...], score}]. First call loads the models
    (slow, ~30s); later calls reuse the engine. Requires rapidocr-onnxruntime
    installed on the PC; otherwise returns ocr_unavailable.
    """
    try:
        import numpy as np
        from PIL import Image, ImageGrab
    except Exception as exc:
        return 500, {"ok": False, "error": "ocr_unavailable",
                     "detail": str(exc)}
    try:
        if payload.get("path"):
            path = payload["path"]
            if not within_roots(path):
                return 403, {"ok": False, "error": "forbidden",
                             "detail": "path outside allowed roots"}
            img = Image.open(path)
        else:
            img = ImageGrab.grab()
        arr = np.array(img.convert("RGB"))
        engine = _get_ocr_engine()
        result, _ = engine(arr)
        out = []
        if result:
            for box, text, score in result:
                out.append({"text": text,
                            "box": [[round(float(x)), round(float(y))]
                                    for x, y in box],
                            "score": round(float(score), 3)})
        return 200, {"ok": True, "count": len(out), "items": out}
    except ImportError as exc:
        return 500, {"ok": False, "error": "ocr_unavailable",
                     "detail": "rapidocr not installed: %s" % exc}
    except Exception as exc:
        return 500, {"ok": False, "error": "ocr_failed", "detail": str(exc)}


ROUTES = {
    "/run": handle_run,
    "/read_file": handle_read_file,
    "/write_file": handle_write_file,
    "/uia_tree": handle_uia_tree,
    "/uia_click": handle_uia_click,
    "/uia_set_text": handle_uia_set_text,
    "/screenshot": handle_screenshot,
    "/launch_app": handle_launch_app,
    "/list_windows": handle_list_windows,
    "/mouse": handle_mouse,
    "/send_keys": handle_send_keys,
    "/idle": handle_idle,
    "/ocr": handle_ocr,
}

# ---------------------------------------------------------------- HTTP layer


class AgentHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "HuahuaAgent/" + VERSION

    def log_message(self, fmt, *args):
        # One line per request; never log bodies or tokens.
        log("%s %s" % (self.client_address[0], fmt % args))

    def _send_json(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        # Always close the connection after a response. Otherwise an error
        # returned before the request body is read (e.g. 401/403) leaves
        # the body bytes in the socket, and the handler's keep-alive loop
        # parses them as a new request line ("Bad HTTP/0.9 request type").
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _check_ip(self):
        client_ip = self.client_address[0]
        if client_ip not in ALLOWED_IPS:
            self._send_json(403, {"ok": False, "error": "forbidden",
                                  "detail": "client IP not whitelisted"})
            return False
        return True

    def _check_token(self, required):
        """Return True when the request may proceed.
        Missing token: allowed only when not required (/health).
        Present-but-wrong token: always rejected, even on /health."""
        auth = self.headers.get("Authorization", "")
        if auth:
            if auth.startswith("Bearer "):
                presented = auth[len("Bearer "):].strip()
                if hmac.compare_digest(presented, TOKEN):
                    return True
            self._send_json(401, {"ok": False, "error": "unauthorized",
                                  "detail": "invalid token"})
            return False
        if required:
            self._send_json(401, {"ok": False, "error": "unauthorized",
                                  "detail": "missing token"})
            return False
        return True

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return None, (413, {"ok": False, "error": "too_large",
                                "detail": "request body exceeds %d bytes"
                                % MAX_BODY})
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}, None
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            return None, (400, {"ok": False, "error": "bad_json",
                                "detail": "request body is not valid JSON"})
        if not isinstance(payload, dict):
            return None, (400, {"ok": False, "error": "bad_json",
                                "detail": "request body must be a JSON object"})
        return payload, None

    def do_GET(self):
        if not self._check_ip():
            return
        if self.path.rstrip("/") in ("/health", ""):
            if not self._check_token(required=False):
                return
            self._send_json(200, {"ok": True, "version": VERSION,
                                  "uptime_seconds": int(time.time() - STARTED_AT),
                                  "uia_available": UIA_AVAILABLE})
            return
        self._send_json(404, {"ok": False, "error": "not_found",
                              "detail": "unknown endpoint: %s" % self.path})

    def do_POST(self):
        if not self._check_ip():
            return
        path = self.path.rstrip("/") or "/"
        handler = ROUTES.get(path)
        if handler is None:
            self._send_json(404, {"ok": False, "error": "not_found",
                                  "detail": "unknown endpoint: %s" % path})
            return
        if not self._check_token(required=True):
            return
        payload, err = self._read_json()
        if err is not None:
            self._send_json(err[0], err[1])
            return
        try:
            status, obj = handler(payload)
        except Exception as exc:  # never crash the connection on a bad call
            log("handler %s failed: %s" % (path, exc))
            status, obj = 500, {"ok": False, "error": "internal",
                                "detail": str(exc)}
        self._send_json(status, obj)

    do_PUT = do_POST
    do_DELETE = do_POST


class AgentServer(ThreadingHTTPServer):
    # Deliberately False: on Windows SO_REUSEADDR lets several processes bind
    # the same port (the receiver once piled up 10 instances this way).
    # A second instance must fail to start instead of silently duplicating.
    allow_reuse_address = False
    daemon_threads = True


def main():
    log("huahua-agent-service v%s starting" % VERSION)
    log("allowed file roots: %s" % "; ".join(ALLOWED_ROOTS))
    log("pywinauto/UIA available: %s" % UIA_AVAILABLE)
    server = None
    last_err = None
    for attempt in range(30):
        try:
            server = AgentServer((BIND, PORT), AgentHandler)
            break
        except OSError as exc:
            last_err = exc
            log("bind %s:%d failed (attempt %d/30): %s"
                % (BIND, PORT, attempt + 1, exc))
            time.sleep(10)
    if server is None:
        log("could not bind %s:%d after 30 attempts: %s" % (BIND, PORT, last_err))
        sys.exit(1)
    log("listening on %s:%d" % (BIND, PORT))

    def _shutdown(signum, frame):
        log("shutting down (signal %d)" % signum)
        threading.Thread(target=server.shutdown, daemon=True).start()

    try:
        signal.signal(signal.SIGINT, _shutdown)
        signal.signal(signal.SIGTERM, _shutdown)
    except (ValueError, OSError):
        pass  # not available on some platforms
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    log("stopped")


if __name__ == "__main__":
    main()
