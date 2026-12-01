#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
huahua-agent-client.py -- controller-side client for huahua-agent-service.py.

Stdlib only. Reads the Bearer token from a local token file
(default ./huahua-agent.token, or $HUAHUA_AGENT_TOKEN_FILE, or --token-file)
and POSTs JSON to the service, printing pretty JSON.

The token value is never printed. `health` needs no token file;
every other endpoint requires one.

Usage:
  python3 huahua-agent-client.py [--url URL] [--token-file PATH]
                                 [--timeout SECS] <endpoint> [json-payload]

Examples:
  python3 huahua-agent-client.py health
  python3 huahua-agent-client.py run '{"cmd": "whoami"}'
  python3 huahua-agent-client.py read_file '{"path": "C:\\\\agent\\\\notes.txt"}'
  python3 huahua-agent-client.py uia_tree '{"window": "Notepad"}'

Exit codes: 0 when the service answered {"ok": true},
            1 when it answered {"ok": false} or an HTTP error,
            2 on usage errors (bad JSON, missing token file, ...).
"""

import argparse
import http.client
import json
import os
import sys
from urllib.parse import urlparse

DEFAULT_URL = os.environ.get("HUAHUA_AGENT_URL", "http://127.0.0.1:8901")
DEFAULT_TOKEN_FILE = os.path.join(os.getcwd(), "huahua-agent.token")


def load_token(path, required=True):
    """Read the token file. When required=False (health check), a missing
    or empty file just means 'no token' instead of an error."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            token = f.read().strip()
    except OSError as exc:
        if not required:
            return None
        print("error: cannot read token file %s: %s" % (path, exc),
              file=sys.stderr)
        sys.exit(2)
    if not token:
        if not required:
            return None
        print("error: token file %s is empty" % path, file=sys.stderr)
        sys.exit(2)
    return token


def call(url, method, body, headers, timeout):
    """One direct HTTP call. Returns (status, raw_bytes)."""
    parts = urlparse(url)
    host = parts.hostname
    port = parts.port or 80
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        try:
            conn.close()
        except Exception:
            pass


def main():
    parser = argparse.ArgumentParser(
        description="Client for the huahua resident agent service.")
    parser.add_argument("endpoint", help="e.g. health, run, read_file, "
                        "uia_tree (leading '/' is optional)")
    parser.add_argument("payload", nargs="?", default="",
                        help="JSON object payload for POST endpoints")
    parser.add_argument("--url", default=DEFAULT_URL,
                        help="service base URL (default: %(default)s; "
                        "or set HUAHUA_AGENT_URL)")
    parser.add_argument("--token-file", default=os.environ.get(
        "HUAHUA_AGENT_TOKEN_FILE", DEFAULT_TOKEN_FILE),
        help="path to the token file (default: %(default)s)")
    parser.add_argument("--timeout", type=float, default=150.0,
                        help="HTTP timeout in seconds (default: %(default)s)")
    args = parser.parse_args()

    endpoint = args.endpoint.lstrip("/")
    url = args.url.rstrip("/") + "/" + endpoint
    # /health needs no token; every other endpoint does. When the token
    # file is missing for a health check, just call without one.
    needs_token = not (endpoint == "health" and not args.payload)
    token = load_token(args.token_file, required=needs_token)

    headers = {}
    if token:
        headers["Authorization"] = "Bearer " + token
    if endpoint == "health" and not args.payload:
        method, body = "GET", None
    else:
        try:
            payload = json.loads(args.payload) if args.payload else {}
        except json.JSONDecodeError as exc:
            print("error: payload is not valid JSON: %s" % exc,
                  file=sys.stderr)
            return 2
        if not isinstance(payload, dict):
            print("error: payload must be a JSON object", file=sys.stderr)
            return 2
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        method = "POST"
        headers["Content-Type"] = "application/json; charset=utf-8"

    try:
        status, raw = call(url, method, body, headers, args.timeout)
    except (OSError, TimeoutError) as exc:
        print("error: request failed: %s" % exc, file=sys.stderr)
        return 1

    try:
        obj = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        print("error: non-JSON response (HTTP %d):" % status, file=sys.stderr)
        sys.stdout.write(raw.decode("utf-8", errors="replace"))
        return 1
    print(json.dumps(obj, ensure_ascii=False, indent=2))
    return 0 if (status < 400 and obj.get("ok") is True) else 1


if __name__ == "__main__":
    sys.exit(main())
