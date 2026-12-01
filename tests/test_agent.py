#!/usr/bin/env python3
"""Smoke test for huahua-agent-service.py (cross-platform endpoints).

Starts the service on a test port in a temp directory, then exercises
the endpoints that do not need a Windows desktop:
  - /health (no token, wrong token)
  - /run (no token -> 401, with token -> 200)
  - /write_file + /read_file round trip (sha256 must match)
  - /read_file outside the allowed roots -> 403
  - /uia_tree, /mouse, /send_keys, /idle, /ocr -> clean JSON errors,
    never a crash (on Linux they report uia_unavailable / not_windows).

Usage: python3 tests/test_agent.py
Exit 0 when every check passes, 1 otherwise. Stdlib only.
"""
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SERVICE = os.path.join(ROOT, "huahua-agent-service.py")
CLIENT = os.path.join(ROOT, "huahua-agent-client.py")


def free_port():
    """A port that is free right now (the service binds it immediately)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PORT = free_port()
BASE = "http://127.0.0.1:%d" % PORT

FAILURES = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (" | " + detail if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


def http(method, path, body=None, token=None):
    req = urllib.request.Request(BASE + path, method=method)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if body is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
        data = json.dumps(body).encode("utf-8")
    else:
        data = None
    try:
        with urllib.request.urlopen(req, data=data, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8"))
        except Exception:
            return exc.code, {}
    except Exception as exc:
        return 0, {"error": str(exc)}


def main():
    tmp = tempfile.mkdtemp(prefix="huahua-agent-test-")
    global _preexisting_logs
    _preexisting_logs = {n for n in ("huahua-agent.log", "huahua-agent.log.1")
                         if os.path.exists(os.path.join(ROOT, n))}
    env = dict(os.environ)
    env["HUAHUA_AGENT_BIND"] = "127.0.0.1"
    env["HUAHUA_AGENT_PORT"] = str(PORT)
    env["HUAHUA_AGENT_ALLOWED_IPS"] = "127.0.0.1,::1"
    env["HUAHUA_AGENT_ROOTS"] = tmp
    # Keep the token (and log) inside the temp dir, never next to the script.
    env["HUAHUA_AGENT_TOKEN_FILE"] = os.path.join(tmp, "huahua-agent.token")

    proc = subprocess.Popen(
        [sys.executable, SERVICE], cwd=tmp, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        # Wait for /health.
        token = None
        for _ in range(30):
            status, obj = http("GET", "/health")
            if status == 200 and obj.get("ok") is True:
                break
            time.sleep(0.5)
        else:
            check("service starts and /health answers", False, "no 200 in 15s")
            return 1
        check("service starts and /health answers", True)
        check("version is 0.1.5", obj.get("version") == "0.1.5",
              "got %r" % obj.get("version"))

        token_path = os.path.join(tmp, "huahua-agent.token")
        with open(token_path, "r", encoding="utf-8") as f:
            token = f.read().strip()
        check("token file created on first start", bool(token))

        status, _ = http("GET", "/health", token="wrongtoken")
        check("/health with wrong token -> 401", status == 401, "got %d" % status)

        status, _ = http("POST", "/run", {"cmd": "echo hi"}, token=None)
        check("/run without token -> 401", status == 401, "got %d" % status)

        status, obj = http("POST", "/run", {"cmd": "echo hello-repro"}, token=token)
        check("/run with token -> 200 + stdout",
              status == 200 and obj.get("stdout", "").strip() == "hello-repro",
              "got %d %r" % (status, obj))

        payload = "repro test 123"
        status, w = http("POST", "/write_file",
                         {"path": os.path.join(tmp, "notes.txt"),
                          "content_text": payload}, token=token)
        expect_sha = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        check("/write_file -> 200 + sha256",
              status == 200 and w.get("sha256") == expect_sha,
              "got %d %r" % (status, w))
        status, r = http("POST", "/read_file",
                         {"path": os.path.join(tmp, "notes.txt")}, token=token)
        check("/read_file round trip, sha256 matches",
              status == 200 and r.get("sha256") == expect_sha,
              "got %d %r" % (status, r))

        status, obj = http("POST", "/read_file",
                           {"path": "/etc/passwd"}, token=token)
        check("/read_file outside roots -> 403",
              status == 403 and obj.get("error") == "forbidden",
              "got %d %r" % (status, obj))

        for ep, payload in [
                ("uia_tree", {"window": ""}),
                ("mouse", {"action": "move", "x": 1, "y": 1}),
                ("send_keys", {"text": "hi"}),
                ("idle", {}),
                ("ocr", {"source": "screen"})]:
            status, obj = http("POST", "/" + ep, payload, token=token)
            check("/%s returns a clean JSON error (no crash)" % ep,
                  isinstance(obj, dict) and obj.get("ok") is False,
                  "got %d %r" % (status, obj))

        # The client: health works without a token file.
        out = subprocess.run(
            [sys.executable, CLIENT, "--url", BASE, "--token-file",
             os.path.join(tmp, "does-not-exist.token"), "health"],
            capture_output=True, text=True, timeout=30)
        try:
            obj = json.loads(out.stdout)
            ok = out.returncode == 0 and obj.get("ok") is True
        except Exception:
            ok = False
        check("client health works without a token file", ok,
              "rc=%d out=%r" % (out.returncode, out.stdout[:200]))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        # The service logs beside its own script file; remove the log if
        # this run created it (it is gitignored, but keep the tree clean).
        for name in ("huahua-agent.log", "huahua-agent.log.1"):
            p = os.path.join(ROOT, name)
            if os.path.exists(p) and name not in _preexisting_logs:
                try:
                    os.unlink(p)
                except OSError:
                    pass

    if FAILURES:
        print("\n%d FAILURES: %s" % (len(FAILURES), ", ".join(FAILURES)))
        return 1
    print("\nAll checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
