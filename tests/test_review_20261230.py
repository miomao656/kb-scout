"""Regression tests from the 2026-12-30 service review (pool, paths, races, transport)."""
import pathlib
import socket
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer

from kb_scout import KB
from kb_scout import http as http_mod
from kb_scout import stdio as stdio_mod

DOC = "---\nid: %s\ntitle: %s\nupdated: 2026-12-30\n---\n\n%s\n"


def _serve(kb):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), http_mod.make_handler(kb))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]


def _read_response(sock):
    data = b""
    while b"\r\n\r\n" not in data:
        part = sock.recv(65536)
        if not part:
            break
        data += part
    head, body = data.split(b"\r\n\r\n", 1)
    length = 0
    for line in head.split(b"\r\n")[1:]:
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1])
    while len(body) < length:
        part = sock.recv(65536)
        if not part:
            break
        body += part
    return head, body


def test_pooled_reads_are_thread_safe(tmp_path):
    root = tmp_path / "kb"
    root.mkdir()
    (root / "a.md").write_text(DOC % ("alpha", "Alpha", "needle alpha"))
    (root / "b.md").write_text(DOC % ("beta", "Beta", "needle beta"))
    kb = KB(root)
    kb.reindex()
    assert kb.search("needle", log=False)["n"] == 2          # warm the read pool in this thread
    with ThreadPoolExecutor(max_workers=4) as pool:
        outs = list(pool.map(lambda _: kb.search("needle", log=False), range(8)))
    assert all(out["n"] == 2 for out in outs)
    assert all({h["id"] for h in out["hits"]} == {"alpha", "beta"} for out in outs)


def test_reserved_paths_are_not_readable_writable_or_deletable(tmp_path):
    root = tmp_path / "kb"
    root.mkdir()
    (root / "ops").mkdir()
    (root / "_meta").mkdir()
    (root / "_sources").mkdir()
    (root / ".git").mkdir()
    (root / "ops" / "real.md").write_text(DOC % ("real", "Real", "real body"))
    (root / "INDEX.md").write_text("generated index\n")
    (root / "_meta" / "hidden.md").write_text(DOC % ("hidden", "Hidden", "hidden body"))
    (root / "_sources" / "staged.md").write_text(DOC % ("staged", "Staged", "staged body"))
    (root / ".git" / "junk.md").write_text(DOC % ("gitdoc", "Git", "git body"))
    kb = KB(root)
    kb.token_file.write_text("tok\n")
    for target in ("INDEX.md", "_meta/hidden.md", "_sources/staged.md", ".git/junk.md"):
        assert kb.show(target) is None
        assert kb.delete(target, token="tok", reason="x")["code"] == 404
    assert (root / "INDEX.md").read_text() == "generated index\n"
    assert (root / "_meta" / "hidden.md").exists()
    before = (root / "INDEX.md").read_text()
    for path in ("_meta/new.md", "_sources/new.md", "INDEX.md", "ops/../INDEX.md"):
        res = kb.put(DOC % ("new", "New", "new body"), token="tok", path=path)
        assert res["ok"] is False and res["code"] == 400
    res = kb.put("---\nid: INDEX\ntitle: Bad Index\n---\n\nbad\n", token="tok")
    assert res["ok"] is False and res["code"] == 400
    assert (root / "INDEX.md").read_text() == before
    assert kb.show("\x00") is None
    assert kb.delete("\x00", token="tok")["code"] == 404
    assert kb.put(DOC % ("fine", "Fine", "fine body"), token="tok", path="ops/fine.md")["ok"] is True


def test_malformed_frontmatter_scalars_are_coerced(tmp_path):
    root = tmp_path / "kb"
    root.mkdir()
    (root / "bad.md").write_text(
        "---\nid: [bad, list]\ntitle: [Not, A, String]\nupdated: [2026-12-30]\n---\n\nneedle body\n"
    )
    kb = KB(root)
    hits = kb.search("needle", log=False)["hits"]
    assert hits and hits[0]["id"] == "bad" and hits[0]["title"] == "bad"
    listed = kb.list()
    assert listed == [{"id": "bad", "title": "bad", "updated": "", "domain": "",
                       "path": "bad.md", "tags": []}]
    assert kb.show("bad")["id"] == "bad"
    assert kb.doctor() == []
    assert kb.count() == 1


def test_stale_indexed_id_is_not_returned(tmp_path):
    root = tmp_path / "kb"
    (root / "ops").mkdir(parents=True)
    doc = root / "ops" / "weird.md"
    doc.write_text(DOC % ("gateway", "GW", "gateway body"))
    kb = KB(root)
    kb.reindex()
    doc.write_text(DOC % ("renamed", "Renamed", "renamed body"))
    assert kb.show("gateway") is None
    assert kb.show("renamed")["path"] == "ops/weird.md"
    kb.reindex(force=True)
    assert kb.show("renamed")["id"] == "renamed"


def test_indexed_id_read_error_falls_back_to_scan(tmp_path, monkeypatch):
    root = tmp_path / "kb"
    (root / "ops").mkdir(parents=True)
    (root / "ops" / "weird.md").write_text(DOC % ("gateway", "GW", "gateway body"))
    kb = KB(root)
    kb.reindex()
    original = pathlib.Path.read_text
    calls = []

    def flaky(self, *args, **kwargs):
        if self.name == "weird.md" and not calls:
            calls.append(1)
            raise OSError("read failed")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", flaky)
    assert kb.show("gateway")["id"] == "gateway"


def test_conditional_put_is_serialized(tmp_path, monkeypatch):
    root = tmp_path / "kb"
    root.mkdir()
    (root / "a.md").write_text(DOC % ("a", "A", "base"))
    kb = KB(root)
    kb.meta.mkdir(exist_ok=True)
    kb.token_file.write_text("tok\n")
    assert kb.put(DOC % ("a", "A", "base"), token="tok")["ok"]
    etag = kb.show("a")["etag"]
    original = kb._atomic_write
    started = threading.Event()
    results = []

    def slow_write(path, text):
        started.set()
        time.sleep(0.25)
        return original(path, text)

    monkeypatch.setattr(kb, "_atomic_write", slow_write)

    def writer(n):
        results.append(kb.put(DOC % ("a", "A", f"writer {n}"), token="tok", etag=etag))

    first = threading.Thread(target=writer, args=(1,))
    first.start()
    assert started.wait(3)
    second = threading.Thread(target=writer, args=(2,))
    second.start()
    first.join(3)
    second.join(3)
    assert not first.is_alive() and not second.is_alive()
    assert len(results) == 2
    assert sum(1 for res in results if res["ok"]) == 1
    assert any(res.get("code") == 409 for res in results)
    assert kb.show("a")["body"].strip() in ("writer 1", "writer 2")


def test_incremental_reindex_falls_back_when_any_changed_file_fails(tmp_path, monkeypatch):
    root = tmp_path / "kb"
    root.mkdir()
    (root / "a.md").write_text(DOC % ("a", "A", "old alpha"))
    (root / "b.md").write_text(DOC % ("b", "B", "old beta"))
    kb = KB(root)
    kb.reindex()
    (root / "a.md").write_text(DOC % ("a", "A", "new alpha longer"))
    (root / "b.md").write_text(DOC % ("b", "B", "new beta longer"))
    original = pathlib.Path.read_text

    def flaky(self, *args, **kwargs):
        if self.name == "b.md":
            raise OSError("unreadable")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", flaky)
    assert kb.reindex(force=False) is True
    assert kb.count() == 1
    assert [h["id"] for h in kb.search("new", log=False)["hits"]] == ["a"]
    assert kb.search("beta", log=False)["hits"] == []


def test_search_limit_zero_next_offset_is_none(tmp_path):
    root = tmp_path / "kb"
    root.mkdir()
    (root / "a.md").write_text(DOC % ("a", "A", "needle body"))
    kb = KB(root)
    out = kb.search("needle", limit=0, log=False)
    assert out["n"] == 1 and out["returned"] == 0 and out["hits"] == []
    assert out["next_offset"] is None


def test_tool_errors_have_structured_content_and_validate_types(tmp_path):
    root = tmp_path / "kb"
    root.mkdir()
    (root / "a.md").write_text(DOC % ("a", "A", "needle body"))
    kb = KB(root)

    def call(name, args):
        msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": name, "arguments": args}}
        return stdio_mod.handle(kb, msg, None)["result"]

    for name, args, needle in [
        ("kb_list", {"tag": 3}, "tag must be a string"),
        ("kb_list", {"domain": 3}, "domain must be a string"),
        ("kb_search", {"query": 3}, "query must be a string"),
        ("nope", {}, "unknown tool"),
    ]:
        result = call(name, args)
        assert result["isError"] is True
        assert result["structuredContent"]["ok"] is False
        assert needle in result["structuredContent"]["error"]
    missing = call("kb_show", {})
    assert missing["isError"] is True
    assert isinstance(missing["structuredContent"]["id"], str)
    assert missing["structuredContent"]["code"] == 404


def test_doctor_reports_missing_fts5(tmp_path, monkeypatch):
    root = tmp_path / "kb"
    root.mkdir()
    (root / "a.md").write_text(DOC % ("a", "A", "body"))
    kb = KB(root)
    original = sqlite3.connect

    def fake_connect(database, *args, **kwargs):
        if str(database) == ":memory:":
            raise sqlite3.OperationalError("no such module: fts5")
        return original(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", fake_connect)
    problems = kb.doctor()
    assert any("SQLite FTS5 is unavailable" in p for p in problems)


def test_snippets_error_returns_empty(tmp_path, monkeypatch):
    root = tmp_path / "kb"
    root.mkdir()
    (root / "a.md").write_text(DOC % ("a", "A", "needle body"))
    kb = KB(root)
    kb.reindex()

    def broken_connect(*args, **kwargs):
        raise sqlite3.Error("no db")

    monkeypatch.setattr(kb, "_connect", broken_connect)
    assert kb._snippets(["a"], '"needle"') == {}


def test_signature_mismatch_without_visible_changes_falls_back_to_full(tmp_path, monkeypatch):
    root = tmp_path / "kb"
    root.mkdir()
    (root / "a.md").write_text(DOC % ("a", "A", "body"))
    kb = KB(root)
    kb.reindex()
    monkeypatch.setattr(kb, "_signature", lambda: "different")
    assert kb.reindex(force=False) is True


def test_http_keepalive_and_body_error_close_behavior(tmp_path):
    root = tmp_path / "kb"
    root.mkdir()
    (root / "a.md").write_text(DOC % ("a", "A", "needle body"))
    kb = KB(root)
    httpd, port = _serve(kb)
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n")
            head, _body = _read_response(sock)
            assert b"200 OK" in head.split(b"\r\n")[0]
            assert b"Connection: close" not in head
            sock.sendall(b"GET /health HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
            head, _body = _read_response(sock)
            assert b"200 OK" in head.split(b"\r\n")[0]
            assert b"Connection: close" in head
        # An oversized body is refused and the connection is closed instead of desynchronising.
        raw = (b"POST /mcp HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
               b"Content-Length: 2000001\r\n\r\n" +
               b'{"jsonrpc":"2.0","id":1,"method":"ping"}\r\n')
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(raw)
            data = b""
            while True:
                try:
                    part = sock.recv(65536)
                except TimeoutError:
                    break
                if not part:
                    break
                data += part
        head = data.split(b"\r\n\r\n", 1)[0]
        assert b"413" in head.split(b"\r\n")[0]
        assert b"Connection: close" in head
        assert data.count(b"HTTP/1.1") == 1
    finally:
        httpd.shutdown()
        httpd.server_close()
