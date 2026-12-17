"""phone/server.py: what the phone can reach, and above all what it cannot."""
import gzip
import http.client
import importlib.util
import json
import re
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("phone_server", REPO / "phone" / "server.py")
phone = importlib.util.module_from_spec(spec)
spec.loader.exec_module(phone)
A, B = "AAAAAAAAAAA", "BBBBBBBBBBB"


@pytest.fixture
def get(tmp_path):
    for d in ("phone", "web"):
        (tmp_path / d).symlink_to(REPO / d)
    lessons = tmp_path / "data" / "lessons"
    lessons.mkdir(parents=True)
    for name, at in ((A, "2026-01-01"), (B, "2026-02-01"), ("netflix.81234567", "2026-03-01")):
        (lessons / f"{name}.json").write_text(json.dumps(
            {"title": "標題 " + name, "duration": 60, "vocab": [1, 2], "generatedAt": at, "words": ["x" * 3000]}), "utf-8")
    (lessons / "CCCCCCCCCCC.json").write_text("{broken", "utf-8")
    (tmp_path / "data" / "keys.json").write_text('{"anthropic": "sk-secret"}', "utf-8")
    srv = phone.make_server(tmp_path, 0, ["Mac.tail.ts.net"])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]

    def call(path, method="GET", host=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request(method, path, headers={"Host": host or f"127.0.0.1:{port}", **(headers or {})})
        r = c.getresponse()
        return r.status, r.read(), r
    call.lessons = lessons
    yield call
    srv.shutdown()
    srv.server_close()


def test_lists_only_youtube_lessons_newest_first_and_skips_broken_files(get):
    rows = json.loads(get("/lessons")[1])
    assert [r["videoId"] for r in rows] == [B, A] and rows[0]["vocabCount"] == 2 and rows[0]["title"] == "標題 " + B


def test_list_notices_a_rebuilt_and_a_deleted_lesson(get):
    get("/lessons")
    (get.lessons / f"{A}.json").write_text('{"title": "新", "generatedAt": "2026-04-01"}', "utf-8")
    (get.lessons / f"{B}.json").unlink()
    assert [(r["videoId"], r["title"]) for r in json.loads(get("/lessons")[1])] == [(A, "新")]


def test_lesson_is_served_whole_and_gzipped(get):
    plain = get(f"/lessons/{A}.json")[1]
    code, body, r = get(f"/lessons/{A}.json", headers={"Accept-Encoding": "gzip"})
    assert code == 200 and r.getheader("Content-Encoding") == "gzip" and len(body) < len(plain)
    assert gzip.decompress(body) == plain


@pytest.mark.parametrize("path", [
    "/settings", "/keys", "/usage", "/jobs/" + A, "/notes/" + A, "/data/keys.json", "/data/lessons/" + A + ".json",
    "/server.py", "/phone/server.py", "/lessons/netflix.81234567.json", "/lessons/../keys.json",
    "/lessons/..%2Fkeys.json", "/../data/keys.json", "/%2e%2e/data/keys.json", "/lessons/ZZZZZZZZZZZ.json"])
def test_nothing_else_is_reachable(get, path):
    code, body, _ = get(path)
    assert code == 404 and b"secret" not in body


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "OPTIONS"])
def test_only_get_and_head(get, method):
    assert get("/lessons", method)[0] == 501
    assert get("/lessons", "HEAD")[:2] == (200, b"")


def test_host_must_be_this_machine_or_the_configured_name(get):
    assert get("/", host="mac.tail.ts.net")[0] == 200
    for host in ("evil.example", "other.ts.net", "mac.tail.ts.net.evil.example"):
        assert get("/", host=host)[0] == 421


def test_every_file_the_page_needs_is_served(get):
    wanted = set(re.findall(r'(?:href|src)="(/[^"]+)"', get("/")[1].decode()))
    wanted |= {"/" + m for m in re.findall(r"from '\./([^']+)'", get("/app.js")[1].decode())}
    assert {"/app.js", "/timing.js", "/dict.js"} <= wanted
    for path in wanted:
        assert get(path)[0] == 200, path


def test_installer_never_replaces_another_tailscale_service():
    s = importlib.util.spec_from_file_location("phone_install", REPO / "phone" / "install.py")
    inst = importlib.util.module_from_spec(s)
    s.loader.exec_module(inst)

    def web(proxy):
        return {"TCP": {"443": {"HTTPS": True}}, "Web": {"m.ts.net:443": {"Handlers": {"/": {"Proxy": proxy}}}}}
    assert not inst.serves_something_else({}) and not inst.serves_something_else(web(inst.TARGET))
    assert inst.serves_something_else(web("http://127.0.0.1:3000"))
    assert inst.serves_something_else({"TCP": {"22": {"TCPForward": "127.0.0.1:22"}}})
    args = inst.agent(Path("/r"), "/usr/bin/python3", "m.ts.net")["ProgramArguments"]
    assert args[1] == "/r/phone/server.py" and args[-2:] == ["--host", "m.ts.net"]
