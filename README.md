# huahua-agent

A small resident agent service for a Windows PC. It exposes structured JSON
tools over HTTP so an AI assistant (or any controller) can drive the PC:
run commands, read/write files, inspect the UI Automation tree, click
controls by name, take screenshots, move the mouse, send real keystrokes,
check idle time, and OCR the screen — all without guessing pixel
coordinates from screenshots.

The service runs in the user's desktop session (a scheduled task at logon),
binds one address only (never `0.0.0.0`), requires a Bearer token, and
whitelists caller IPs. It is meant to ride a private network such as
Tailscale — no ports are opened to the internet.

## What it can do

| Endpoint | Method | Auth | What it does |
|---|---|---|---|
| `/health` | GET | No (unless a wrong token is presented) | `{"ok", "version", "uptime_seconds", "uia_available"}` |
| `/run` | POST | Yes | `{"cmd", "timeout"}` → stdout/stderr/exit_code. PowerShell on Windows. |
| `/read_file` | POST | Yes | `{"path"}` → base64 content + sha256 + size (max 10 MB). |
| `/write_file` | POST | Yes | `{"path", "content_b64"}` or `{"path", "content_text"}` → sha256 + size. Atomic (tmp + rename). |
| `/uia_tree` | POST | Yes | `{"window": "<title substring>"}` → UI Automation tree as text. |
| `/uia_click` | POST | Yes | `{"window", "title", "control_type?", "automation_id?"}` → click by name/id. |
| `/uia_set_text` | POST | Yes | `{"window", "title", "text"}` → set an edit control's text. |
| `/screenshot` | POST | Yes | `{}` → PNG as base64. |
| `/launch_app` | POST | Yes | `{"path", "args?"}` → pid. |
| `/list_windows` | POST | Yes | `{}` → visible top-level windows (title, handle, pid, rect). |
| `/mouse` | POST | Yes | `{"action": "click"\|"move"\|"scroll"\|"drag", ...}` → low-level mouse by screen coordinates. |
| `/send_keys` | POST | Yes | `{"keys": "..."}` (pywinauto syntax: `{ENTER}`, `^c`, `%f`) or `{"text": "..."}` → real keystrokes / hotkeys. |
| `/idle` | POST | Yes | `{}` → `{"idle_seconds", "is_idle"}` (idle ≥ 60 s). |
| `/ocr` | POST | Yes | `{"source": "screen"}` or `{"path": "..."}` → OCR text with bounding boxes (RapidOCR, Chinese + English). |

All responses are JSON: `{"ok": true, ...}` or
`{"ok": false, "error": "<code>", "detail": "..."}`.

### Two ways to drive the UI

- **UI Automation (preferred):** `uia_click` / `uia_set_text` address controls
  by name — fast, reliable, needs no focus, does not move the mouse or
  steal the keyboard. Use this whenever the control has a name.
- **Mouse / keyboard (fallback):** `mouse` / `send_keys` send real input —
  for controls with no name, hotkeys (`Ctrl+C`, `Alt+Tab`), right-click,
  drag, scroll, and typing into custom-drawn fields. `ocr` finds on-screen
  text (e.g. in images) so `mouse` can click it by coordinates.

## Files

| File | What it is |
|---|---|
| `huahua-agent-service.py` | The PC service (stdlib only; pywinauto / RapidOCR used only if present). |
| `huahua-agent-client.py` | Controller-side client (stdlib only). |
| `install-agent.bat` | Self-elevating installer: writes `huahua-agent.env`, creates the `HuaHuaAgent` scheduled task (logon, `/it`, `/rl HIGHEST`), starts the service, verifies `/health`. ASCII only. |
| `stop-agent.bat` | Kill switch: stops **all** matching service processes. `stop-agent.bat uninstall` also deletes the scheduled task. ASCII only. |
| `restart-agent.ps1` | Restart helper used by one-click updates (detached). |
| `update-agent.py` | One-click remote update: backs the running copy up, pushes a new service file, restarts, polls `/health` until the new version answers. |
| `agent-hourly-check.ps1` | Light hourly keep-alive: restarts the agent task if the port stops answering. Logs only on action. |
| `setup-hourly-check.ps1` | Creates the `HuaHuaAgentHourlyCheck` scheduled task (hourly, hidden). |
| `run-hourly-check-hidden.vbs` | Hidden launcher for the hourly check (avoids a flashing console window). |
| `huahua-agent.env.example` | Example config file (copy to `huahua-agent.env`). |
| `requirements.txt` | PC-side dependencies (`pip install -r requirements.txt`). |
| `tests/test_agent.py` | Cross-platform smoke test (see Testing). |
| `.github/workflows/ci.yml` | CI: byte-compile + smoke test on every push. |
| `CHANGELOG.md` | Version history. |

No `.ps1` files are used for the installer itself. Inline PowerShell in the
`.bat` files is PowerShell 5.1 syntax only, and every `powershell` call
carries `-ExecutionPolicy Bypass`.

## Requirements

- **PC:** Windows 10/11, Python 3.11+ with `pywinauto`
  (`pip install -r requirements.txt`). OCR needs `rapidocr-onnxruntime`
  (included in `requirements.txt`).
- **Remote access (optional):** Tailscale (or another private network) so
  the controller can reach the PC without opening ports.
- **Controller:** any machine that can reach the PC over HTTP (Python 3
  for the client, or any HTTP client with the Bearer token).

## Install (on the PC)

1. Copy this folder to the PC, e.g. `C:\huahua-agent\`.
2. Double-click `install-agent.bat` (UAC → yes). It writes
   `huahua-agent.env` (bind address = Tailscale IPv4 if found, else
   `127.0.0.1`), creates task `HuaHuaAgent`, starts the service, and
   verifies `/health`.
3. Copy the token file (`huahua-agent.token`, created on first start) to
   your controller. **Never paste the token in chat, and never commit it.**
4. From the controller, verify:
   ```
   python3 huahua-agent-client.py --url http://<PC-IP>:8901 health
   python3 huahua-agent-client.py --url http://<PC-IP>:8901 run '{"cmd": "whoami"}'
   ```
5. Optional keep-alive: double-click `setup-hourly-check.ps1` to create the
   hourly check task (restarts the agent if the port stops answering).

## Configuration

Precedence: environment variables → `huahua-agent.env` beside the script →
defaults. Copy `huahua-agent.env.example` to `huahua-agent.env` and edit it.

| Setting | Default | Meaning |
|---|---|---|
| `HUAHUA_AGENT_BIND` | `127.0.0.1` | Address to bind (one address only, never `0.0.0.0`). Set to your Tailscale IP for remote access. |
| `HUAHUA_AGENT_PORT` | `8901` | Port to listen on. |
| `HUAHUA_AGENT_ALLOWED_IPS` | `127.0.0.1,::1` | Comma-separated IPs allowed to call the service. Add your controller's IP (e.g. its Tailscale IP). Anything else gets 403. |
| `HUAHUA_AGENT_ROOTS` | `<script dir>` | `os.pathsep`-separated folders `read_file` / `write_file` may touch. Outside → 403. |
| `HUAHUA_AGENT_TOKEN_FILE` | `<script dir>/huahua-agent.token` | Bearer token file (created with a random value on first start). |

## Security notes

- **Token:** required on every endpoint except `/health` (no header →
  allowed; a present-but-wrong token → 401 everywhere). The token value is
  **never** written to any log.
- **IP whitelist:** only the addresses in `HUAHUA_AGENT_ALLOWED_IPS` (plus
  localhost) can call the service.
- **Bind:** one address only, never `0.0.0.0`. It rides an existing private
  network (Tailscale); no new firewall port is opened.
- **Singleton:** `allow_reuse_address` is deliberately `False` — on Windows
  `SO_REUSEADDR` lets several processes bind one port. A second instance
  fails to start instead of silently duplicating. Bind is retried for up
  to 5 minutes (covers "Tailscale IP not assigned yet at logon").
- **File roots:** `read_file` / `write_file` stay inside the allowed roots
  (symlinks/junctions resolved); anything outside is rejected with 403.
- **Limits:** request body 16 MB, files 10 MB, `/run` output 1 MB per
  stream (truncated, flagged), `/run` timeout 1–600 s (default 120 s).
- **Battery:** on laptops, set the scheduled tasks to allow start on
  battery and not stop on battery switch — otherwise Task Scheduler kills
  the service when the machine switches to battery power.
  (`setup-hourly-check.ps1` already does this for the hourly task; do the
  same for `HuaHuaAgent` in Task Scheduler if needed.)

## Updating

Edit `huahua-agent-service.py`, then from the controller:
```
python3 update-agent.py [--url URL] [--token-file PATH] \
  --remote-service 'C:\huahua-agent\huahua-agent-service.py'
```
It backs the running copy up to `<remote-service>.bak`, pushes the new
file (sha256-verified), restarts detached, and polls `/health` until the
new version answers. If it never comes back, re-run with the `.bak` file
to roll back.

## Testing

The cross-platform endpoints (health, run, files, auth, permission
boundaries) are covered by a smoke test that needs no Windows desktop:

```
python3 tests/test_agent.py
```

It starts the service on a test port in a temp directory and checks
every endpoint above, including that the Windows-only endpoints
(`/uia_tree`, `/mouse`, `/send_keys`, `/idle`, `/ocr`) fail with a clean
JSON error instead of crashing. GitHub Actions runs this plus a
byte-compile on every push. A quick manual check needs no token file:

```
python3 huahua-agent-client.py health
```

## What this does NOT do

- The PC must be awake, lid open, and on the private network.
- Big-file transfer is not its job; use a file-sync or download link for
  large files.
- UI work is much sturdier with name-based clicks, but not 100% stable:
  app redesigns, lost logins, and captchas can still break it.
- It does not bypass logins, captchas, or anything that proves a human
  is present — those steps stay human.

## License

MIT — see `LICENSE`.
