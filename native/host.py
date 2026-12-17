"""Native messaging host: starts the local server when the extension finds it down.

The browser runs this (through the launcher native/install.py writes) and talks over stdin/stdout:
4-byte native-endian length + JSON. One request, {"type": "start"}; one reply, {"ok": true, "started": bool}
or {"ok": false, "error": str}. The server is detached (own session, own log), so it outlives both this
process and the browser's connection; it exits by itself after IDLE_EXIT_S without requests.
"""
import fcntl
import http.client
import json
import os
import socket
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = 8765  # the extension's SERVER
IDLE_EXIT_S = 1800
START_TIMEOUT_S = 10.0
MAX_MESSAGE = 1024 * 1024


def read_message(stream):
    head = stream.read(4)
    if len(head) < 4:
        return None
    size = struct.unpack("=I", head)[0]
    if size > MAX_MESSAGE:
        raise ValueError("message too large")
    return json.loads(stream.read(size))


def write_message(stream, obj):
    body = json.dumps(obj).encode("utf-8")
    stream.write(struct.pack("=I", len(body)) + body)
    stream.flush()


def probe(port) -> str:
    """"down" (nothing listens), "ok" (yt-learn answers) or "other" (something else, or a hung server)."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
    except ConnectionRefusedError:
        return "down"
    except OSError:
        return "other"
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/settings", timeout=3) as r:
            data = json.loads(r.read())
        return "ok" if isinstance(data, dict) and "settings" in data else "other"
    except (OSError, ValueError, http.client.HTTPException):
        return "other"


def start(root=ROOT, port=PORT, cmd=None, timeout=START_TIMEOUT_S) -> dict:
    cmd = cmd or [sys.executable, str(ROOT / "server.py"), "--idle-exit", str(IDLE_EXIT_S)]
    data = Path(root) / "data"
    data.mkdir(parents=True, exist_ok=True)
    # One starter at a time: a second server would sweep the first one's builds before failing to bind.
    with open(data / "server-start.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = probe(port)
        if state == "ok":
            return {"ok": True, "started": False}
        if state == "other":
            return {"ok": False, "error": f"port {port} 已被占用，但不是正常回應的 yt-learn server"}
        with open(data / "server.log", "ab") as log:
            proc = subprocess.Popen(cmd, cwd=str(root), env={**os.environ, "PORT": str(port)},
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return {"ok": False, "error": f"server 啟動失敗（exit {proc.returncode}），請看 data/server.log"}
            if probe(port) == "ok":
                return {"ok": True, "started": True}
            time.sleep(0.1)
        proc.terminate()
        return {"ok": False, "error": "server 啟動逾時，請看 data/server.log"}


def main():
    msg = read_message(sys.stdin.buffer)
    if msg is None:
        return
    if not isinstance(msg, dict) or msg.get("type") != "start":
        reply = {"ok": False, "error": "unknown request"}
    else:
        try:
            reply = start()
        except Exception as e:  # the extension shows this; a crash would only say "host has exited"
            reply = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    write_message(sys.stdout.buffer, reply)


if __name__ == "__main__":
    main()
