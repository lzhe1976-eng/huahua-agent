# Changelog

## v0.1.5 — 2026-12-01
- Client: `health` no longer needs a token file (other endpoints still do).
- Tests: added `tests/test_agent.py` (cross-platform smoke test) and
  GitHub Actions CI (byte-compile + smoke test on every push).
- Docs: `requirements.txt`, this changelog.

## v0.1.5 — 2026-11-30
- New endpoints: `/mouse` (click/move/scroll/drag), `/send_keys` (real
  keystrokes/hotkeys), `/idle` (seconds since last input), `/ocr`
  (RapidOCR, Chinese + English).
- `/run` children get `CREATE_NO_WINDOW`, so no visible console flashes.
- Hourly keep-alive (`agent-hourly-check.ps1`) replaces the 5-minute
  watchdog; battery settings fixed so Task Scheduler no longer kills the
  service on battery switch.

## v0.1.4 — 2026-11-29
- `/screenshot` via PIL ImageGrab (pywinauto has no `capture_as_image`).
- One-click updater (`update-agent.py`) with backup + sha256 verify +
  detached restart + `/health` polling.

## v0.1.0 — 2026-11-29
- First release: `/health`, `/run`, `/read_file`, `/write_file`,
  `/uia_tree`, `/uia_click`, `/uia_set_text`, `/screenshot`,
  `/launch_app`, `/list_windows`; Bearer token + IP whitelist + file
  roots; `install-agent.bat` / `stop-agent.bat`.
