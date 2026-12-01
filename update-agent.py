#!/usr/bin/env python3
"""update-agent.py -- one-click remote update of the huahua resident agent.

Pushes a new huahua-agent-service.py to the PC over the agent's own
/write_file endpoint, backs the running copy up first, restarts the
service detached, and polls /health until the new version answers.

Usage:
  python3 update-agent.py [service.py] [--url URL] [--token-file PATH]
                          [--remote-service PATH] [--remote-restart PATH]

  service.py        local service file (default: ./huahua-agent-service.py)
  --url             service base URL (default: $HUAHUA_AGENT_URL or
                    http://127.0.0.1:8901)
  --token-file      token file (default: ./huahua-agent.token)
  --remote-service  service path on the PC (default:
                    $HUAHUA_AGENT_REMOTE_SERVICE)
  --remote-restart  restart helper path on the PC (default: restart-agent.ps1
                    in the same folder as --remote-service)

Rollback: if the new version never answers, the previous service file is
kept at <remote-service>.bak on the PC; re-run with that file to restore it.
"""
import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CLIENT = os.path.join(HERE, "huahua-agent-client.py")


def client(url, token_file, endpoint, payload=None):
    """Call the agent client; returns parsed JSON (or raises)."""
    cmd = ["python3", CLIENT, "--url", url,
           "--token-file", token_file, endpoint]
    if payload is not None:
        cmd.append(json.dumps(payload))
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    try:
        return json.loads(out.stdout)
    except Exception:
        raise RuntimeError("client %s failed: %s %s"
                           % (endpoint, out.stdout[-500:], out.stderr[-500:]))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("service", nargs="?",
                        default=os.path.join(HERE, "huahua-agent-service.py"))
    parser.add_argument("--url", default=os.environ.get(
        "HUAHUA_AGENT_URL", "http://127.0.0.1:8901"))
    parser.add_argument("--token-file", default=os.environ.get(
        "HUAHUA_AGENT_TOKEN_FILE",
        os.path.join(os.getcwd(), "huahua-agent.token")))
    parser.add_argument("--remote-service", default=os.environ.get(
        "HUAHUA_AGENT_REMOTE_SERVICE"))
    parser.add_argument("--remote-restart", default=os.environ.get(
        "HUAHUA_AGENT_REMOTE_RESTART"))
    args = parser.parse_args()

    if not args.remote_service:
        print("error: set --remote-service (or $HUAHUA_AGENT_REMOTE_SERVICE)\n"
              "to the service path on the PC, e.g.\n"
              "  E:\\huahua\\resident-agent\\huahua-agent-service.py",
              file=sys.stderr)
        return 2
    remote_service = args.remote_service
    remote_dir = remote_service.rsplit("\\", 1)[0]
    remote_restart = args.remote_restart or (remote_dir + "\\restart-agent.ps1")

    data = open(args.service, "rb").read()
    m = re.search(rb'VERSION = "([^"]+)"', data)
    version = m.group(1).decode() if m else "?"
    sha = hashlib.sha256(data).hexdigest()
    print("local: %s  version %s  sha256 %s" % (args.service, version, sha[:12]))

    # 1. back up the running copy on the PC
    cur = client(args.url, args.token_file, "read_file",
                 {"path": remote_service})
    if cur.get("ok"):
        cur_sha = cur.get("sha256", "")
        print("pc current sha256 %s" % cur_sha[:12])
        if cur_sha == sha:
            print("already up to date on the PC (same sha256). Restarting only.")
        else:
            bak = remote_service + ".bak"
            client(args.url, args.token_file, "write_file",
                   {"path": bak, "content_b64": cur["content_b64"]})
            print("backed up running copy to %s" % bak)
    else:
        print("WARN: could not read current service file: %s" % cur)

    # 2. write the new service file, verify sha256
    w = client(args.url, args.token_file, "write_file",
               {"path": remote_service,
                "content_b64": base64.b64encode(data).decode()})
    assert w.get("ok"), w
    assert w.get("sha256") == sha, "sha256 mismatch after write: %s" % w
    print("wrote new service file, sha256 verified")

    # 3. ensure the restart helper is on the PC
    rs_path = os.path.join(HERE, "restart-agent.ps1")
    rs = open(rs_path, "rb").read()
    r = client(args.url, args.token_file, "write_file",
               {"path": remote_restart,
                "content_b64": base64.b64encode(rs).decode()})
    assert r.get("ok"), r
    print("restart helper in place")

    # 4. trigger the detached restart
    cmd = ("Start-Process powershell.exe -ArgumentList "
           "'-NoProfile -ExecutionPolicy Bypass -File \"%s\"' "
           "-WindowStyle Hidden" % remote_restart.replace('"', '`"'))
    t = client(args.url, args.token_file, "run", {"cmd": cmd})
    print("restart triggered: %s" % t.get("ok"))

    # 5. poll /health until the new version answers
    deadline = time.time() + 120
    while time.time() < deadline:
        time.sleep(5)
        try:
            h = client(args.url, args.token_file, "health")
        except Exception as exc:
            print("health poll error: %s" % exc)
            continue
        if h.get("ok") and h.get("version") == version:
            print("SUCCESS: agent now v%s (uptime %ss)"
                  % (h["version"], h.get("uptime_seconds")))
            return 0
        print("waiting... health=%s version=%s"
              % (h.get("ok"), h.get("version")))
    print("FAIL: agent did not come back as v%s within 120s" % version)
    print("Rollback: re-run with the .bak copy as the service file.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
