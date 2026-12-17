#!/usr/bin/env python3
"""Read-only lesson player for a phone (binds 127.0.0.1; `tailscale serve` puts it on your own tailnet).

Separate from server.py on purpose: this process has no route for settings, API keys, notes or builds,
so nothing reachable from the phone can read or change them. GET/HEAD only:

- /  and the few files in FILES : the phone page (phone/) and the helpers it shares with web/
- /lessons                      : summaries of the YouTube lessons, newest first (other sites cannot be embedded)
- /lessons/<id>.json            : one lesson

The Host header must be this machine (127.0.0.1 / localhost with the port) or a name given with --host.
"""
import argparse
import gzip
import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")
JS, CSS = "text/javascript; charset=utf-8", "text/css; charset=utf-8"
FILES = {
    "/": ("phone/index.html", "text/html; charset=utf-8"),
    "/app.js": ("phone/app.js", JS),
    "/style.css": ("phone/style.css", CSS),
    "/icon.png": ("phone/icon.png", "image/png"),
    "/manifest.webmanifest": ("phone/manifest.webmanifest", "application/manifest+json"),
    "/timing.js": ("web/timing.js", JS),
    "/dict.js": ("web/dict.js", JS),
}
CSP = ("default-src 'none'; script-src 'self' https://www.youtube.com; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' https://i.ytimg.com; connect-src 'self'; manifest-src 'self'; "
       "frame-src https://www.youtube.com; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class Handler(BaseHTTPRequestHandler):
    root: Path = ROOT
    hosts: frozenset = frozenset()
    summaries: dict = {}  # path -> (mtime_ns, size, row)
    lock = threading.Lock()

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        port = self.server.server_address[1]
        if (self.headers.get("Host") or "").lower() not in {f"127.0.0.1:{port}", f"localhost:{port}", *self.hosts}:
            return self._send(421, b"Unexpected Host", "text/plain")
        path = urlsplit(self.path).path
        if path in FILES:
            name, ctype = FILES[path]
            return self._file(self.root / name, ctype)
        if path == "/lessons":
            return self._send(200, json.dumps(self._lessons(), ensure_ascii=False).encode(), "application/json")
        m = re.fullmatch(r"/lessons/([^/]+)\.json", path)
        if m and YOUTUBE_ID.fullmatch(m[1]):
            return self._file(self.root / "data" / "lessons" / f"{m[1]}.json", "application/json")
        self._send(404, b"Not found", "text/plain")

    def _file(self, path, ctype):
        try:
            body = path.read_bytes()
        except OSError:
            return self._send(404, b"Not found", "text/plain")
        self._send(200, body, ctype)

    def _send(self, code, body, ctype):
        zipped = len(body) > 1024 and not ctype.startswith("image/") and "gzip" in (self.headers.get("Accept-Encoding") or "")
        if zipped:
            body = gzip.compress(body, 5)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if zipped:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")  # the YouTube embed needs a referrer
        self.send_header("Content-Security-Policy", CSP)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _lessons(self):
        rows = []
        for f in (self.root / "data" / "lessons").glob("*.json"):
            if not YOUTUBE_ID.fullmatch(f.stem):
                continue
            try:
                st = f.stat()
                with self.lock:
                    hit = self.summaries.get(f)
                if not hit or hit[:2] != (st.st_mtime_ns, st.st_size):  # parsing every lesson takes a while
                    j = json.loads(f.read_text("utf-8"))
                    hit = (st.st_mtime_ns, st.st_size, {
                        "videoId": f.stem, "title": j.get("title"), "channel": j.get("channel"),
                        "duration": j.get("duration"), "vocabCount": len(j.get("vocab") or []),
                        "generatedAt": j.get("generatedAt") or ""})
                    with self.lock:
                        self.summaries[f] = hit
                rows.append(hit[2])
            except (OSError, ValueError, AttributeError, TypeError):
                continue
        return sorted(rows, key=lambda r: str(r["generatedAt"]), reverse=True)

    def log_request(self, code="-", size="-"):
        if int(code) >= 400:  # the process never restarts on its own: keep the log small
            super().log_request(code, size)

    def log_message(self, fmt, *args):
        print("phone - " + fmt % args, file=sys.stderr, flush=True)


def make_server(root=ROOT, port=8766, hosts=()):
    attrs = {"root": Path(root).resolve(), "hosts": frozenset(h.lower() for h in hosts), "summaries": {}}
    srv = ThreadingHTTPServer(("127.0.0.1", port), type("BoundHandler", (Handler,), attrs))
    srv.daemon_threads = True
    return srv


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="yt-learn phone player (read-only)")
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--host", action="append", default=[], help="extra accepted Host name, e.g. mac.tailnet.ts.net:8443")
    a = ap.parse_args()
    print(f"yt-learn phone player on http://127.0.0.1:{a.port}", flush=True)
    make_server(port=a.port, hosts=a.host).serve_forever()
