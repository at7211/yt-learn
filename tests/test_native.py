"""native/host.py and native/install.py, plus the server's --idle-exit."""
import io
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import server
from native import host, install

REPO = Path(__file__).resolve().parent.parent


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def server_cmd(root, port):
    code = f"import server; server.make_server({str(root)!r}, {port}).serve_forever()"
    return [sys.executable, "-c", f"import sys, os; sys.path.insert(0, {str(REPO)!r}); "
                                  f"open('pid', 'a').write(str(os.getpid()) + chr(10)); {code}"]


def test_framing_round_trip():
    buf = io.BytesIO()
    host.write_message(buf, {"a": "中文"})
    buf.seek(0)
    assert host.read_message(buf) == {"a": "中文"}
    assert host.read_message(buf) is None


def test_start_launches_once_detached_and_then_reuses(tmp_path):
    port = free_port()
    cmd = server_cmd(tmp_path, port)
    replies = []
    threads = [threading.Thread(target=lambda: replies.append(host.start(tmp_path, port, cmd))) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    pids = [int(x) for x in (tmp_path / "pid").read_text().split()]
    try:
        assert sorted(r["started"] for r in replies) == [False, False, True] and all(r["ok"] for r in replies)
        assert len(pids) == 1
        assert os.getsid(pids[0]) == pids[0]  # its own session: killing the host does not touch it
    finally:
        for p in pids:
            os.kill(p, signal.SIGKILL)


def test_start_reports_a_foreign_port_and_a_crash(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        s.settimeout(0)
        r = host.start(tmp_path, s.getsockname()[1], ["false"])
        assert r["ok"] is False and "占用" in r["error"]
    r = host.start(tmp_path, free_port(), [sys.executable, "-c", "raise SystemExit(3)"])
    assert r["ok"] is False and "exit 3" in r["error"]


def test_start_reports_a_non_http_program_on_the_port(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()

        def serve():
            for _ in range(2):  # the connect check, then the HTTP request
                c, _a = s.accept()
                c.sendall(b"SSH-2.0-x\r\n")
                c.close()
        threading.Thread(target=serve, daemon=True).start()
        r = host.start(tmp_path, s.getsockname()[1], ["false"])
    assert r["ok"] is False and "占用" in r["error"]


def test_start_overrides_an_inherited_port(tmp_path, monkeypatch):
    monkeypatch.setenv("PORT", "1")
    port = free_port()
    out = tmp_path / "port"
    host.start(tmp_path, port, [sys.executable, "-c", f"import os; open({str(out)!r}, 'w').write(os.environ['PORT'])"])
    assert out.read_text() == str(port)


def test_unknown_request_is_refused():
    buf = io.BytesIO()
    host.write_message(buf, {"type": "run", "cmd": "ls"})
    p = subprocess.run([sys.executable, str(REPO / "native" / "host.py")], input=buf.getvalue(), capture_output=True)
    assert host.read_message(io.BytesIO(p.stdout)) == {"ok": False, "error": "unknown request"}


def test_install_and_uninstall(tmp_path):
    root, home = tmp_path / "my repo", tmp_path / "home"
    (root / "extension").mkdir(parents=True)
    (root / "extension" / "manifest.json").write_text((REPO / "extension" / "manifest.json").read_text("utf-8"), "utf-8")
    launcher, reg = install.install(root, home, which=lambda n: {"claude": "/x y/bin/claude"}.get(n))
    assert os.access(launcher, os.X_OK) and "/x y/bin:" in launcher.read_text()
    subprocess.run(["/bin/sh", "-n", str(launcher)], check=True)
    d = json.loads(reg.read_text())
    assert reg.name == d["name"] + ".json" and d["path"] == str(launcher)
    assert d["allowed_origins"] == [f"chrome-extension://{install.extension_id(REPO / 'extension' / 'manifest.json')}/"]
    assert f"'{d['name']}'" in (REPO / "extension" / "background.js").read_text("utf-8")
    assert set(install.uninstall(root, home)) == {launcher, reg} and not reg.exists()


@pytest.fixture
def idle(tmp_path):
    srv = server.make_server(tmp_path, 0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv, t
    srv.shutdown()
    srv.server_close()


def test_idle_exit_stops_the_server(idle):
    srv, t = idle
    srv.exit_when_idle(0.3, poll_s=0.05)
    t.join(5)
    assert not t.is_alive()


def test_idle_exit_waits_for_requests_and_work(idle):
    srv, t = idle
    release = threading.Event()
    srv.handler_class.explains.start("k", lambda: release.wait(10))
    srv.exit_when_idle(0.3, poll_s=0.05)
    time.sleep(0.8)
    assert t.is_alive()  # an explanation is pending
    release.set()
    for _ in range(8):  # requests keep it up
        time.sleep(0.1)
        socket.create_connection(srv.server_address, timeout=2).close()
    assert t.is_alive()
    t.join(5)
    assert not t.is_alive()


def test_queue_busy_while_a_build_is_pending(idle):
    q = idle[0].handler_class.queue
    assert q.busy() is False
    q._pending.add("x")
    assert q.busy() is True
    q._pending.clear()
