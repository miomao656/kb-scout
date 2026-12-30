"""Regression tests for the 2026-12-30 consolidation and hardening follow-up."""
import io
import json
import pathlib
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from kb_scout import KB, core
from kb_scout import http as http_mod
from kb_scout import stdio as stdio_mod
from kb_scout.tools import execute

DOC = "---\nid: %s\ntitle: %s\nupdated: 2026-12-30\n---\n\n%s\n"


def _serve(kb, token=None):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), http_mod.make_handler(kb, token))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


def _post(base, path, body, headers=None):
    data = json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def _kb(tmp_path):
    root = tmp_path / "kb"
    (root / "ops").mkdir(parents=True)
    (root / "ops" / "a.md").write_text(DOC % ("a", "Alpha", "needle alpha body"))
    kb = KB(root)
    kb.meta.mkdir(exist_ok=True)
    kb.token_file.write_text("tok")
    return kb


def test_docs_endpoint_exports_raw_markdown_and_skips_reserved(tmp_path):
    kb = _kb(tmp_path)
    (kb.root / "INDEX.md").write_text("generated\n")
    (kb.root / "_meta" / "hidden.md").write_text(DOC % ("hidden", "Hidden", "hidden"))
    (kb.root / "_sources").mkdir()
    (kb.root / "_sources" / "staged.md").write_text(DOC % ("staged", "Staged", "staged"))
    raw = kb.raw_docs()
    assert list(raw) == ["ops/a.md"]
    assert raw["ops/a.md"] == (kb.root / "ops" / "a.md").read_text()
    httpd, base = _serve(kb)
    try:
        with urllib.request.urlopen(base + "/docs", timeout=5) as r:
            assert json.loads(r.read()) == raw
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_raw_docs_skips_unreadable_file(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    (kb.root / "ops" / "b.md").write_text(DOC % ("b", "Beta", "other"))
    original = pathlib.Path.read_text

    def flaky(self, *args, **kwargs):
        if self.name == "b.md":
            raise OSError("unreadable")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", flaky)
    assert list(kb.raw_docs()) == ["ops/a.md"]


def test_legacy_compatibility_fields(tmp_path):
    kb = _kb(tmp_path)
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    kb.meta.mkdir(exist_ok=True)
    (kb.meta / "queries.jsonl").write_text(
        json.dumps({"ts": now, "q": "missing one", "n": 0}) + "\n" +
        json.dumps({"ts": now, "q": "missing one", "n": 0}) + "\n" +
        json.dumps({"ts": now, "q": "found", "n": 1}) + "\n")
    assert kb.gaps(days=7)["searches"] == 3
    execute(kb, "kb_gaps", {"days": 7})   # the MCP schema accepts the compatibility fields
    httpd, base = _serve(kb)
    try:
        with urllib.request.urlopen(base + "/health", timeout=5) as r:
            health = json.loads(r.read())
        assert health["relax"] is True and health["meta_aware"] is True
        with urllib.request.urlopen(base + "/gaps?days=7", timeout=5) as r:
            gaps = json.loads(r.read())
        assert gaps["window_days"] == 7 and gaps["searches"] == 3
        assert gaps["distinct"] == 2 and gaps["zero_result"] == 2
        with urllib.request.urlopen(base + "/doctor", timeout=5) as r:
            doctor = json.loads(r.read())
        assert doctor["ok"] is True and doctor["issues"] == [] and doctor["issue_count"] == 0
        assert doctor["docs"] == 1 and doctor["domains"] == 1 and doctor["queries_logged"] == 3
        assert doctor["problems"] == []
        with urllib.request.urlopen(base + "/search?q=needle", timeout=5) as r:
            search = json.loads(r.read())
        assert search["total"] == search["n"] == 1
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_gaps_reads_rotated_query_log_and_invalidates(tmp_path):
    kb = _kb(tmp_path)
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    log = kb.meta / "queries.jsonl"
    rotated = kb.meta / "queries.jsonl.1"
    rotated.write_text(json.dumps({"ts": now, "q": "old gap", "n": 0}) + "\n")
    log.write_text(json.dumps({"ts": now, "q": "new gap", "n": 0}) + "\n")
    first = kb.gaps(days=7)
    assert [q for _, q in first["misses"]] == ["old gap", "new gap"]
    assert first["searches"] == 2 and first["distinct"] == 2 and first["zero_result"] == 2
    rotated.write_text(rotated.read_text() +
                       json.dumps({"ts": now, "q": "another old gap", "n": 0}) + "\n")
    second = kb.gaps(days=7)
    assert second["searches"] == 3 and second["zero_result"] == 3
    assert "another old gap" in [q for _, q in second["misses"]]


def test_feedback_endpoint_requires_token_and_appends(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    httpd, base = _serve(kb)
    try:
        status, body = _post(base, "/feedback", {"id": "a", "useful": True})
        assert status == 403 and body["ok"] is False
        status, body = _post(base, "/feedback", {"id": "a", "useful": True, "note": "ok"},
                             {"X-KB-Token": "tok", "X-KB-Client": "tester"})
        assert status == 200 and body == {"ok": True}
        rec = json.loads((kb.meta / "feedback.jsonl").read_text().splitlines()[-1])
        assert rec["id"] == "a" and rec["useful"] is True and rec["note"] == "ok"
        assert rec["client"] == "tester" and rec["ts"]
        # No X-KB-Client header still records the peer address.
        status, _ = _post(base, "/feedback", {"id": "a", "useful": False}, {"X-KB-Token": "tok"})
        assert status == 200
        rec = json.loads((kb.meta / "feedback.jsonl").read_text().splitlines()[-1])
        assert rec["client"] == "127.0.0.1"
        status, body = _post(base, "/feedback", [1, 2], {"X-KB-Token": "tok"})
        assert status == 400 and body["code"] == 400
        # Invalid JSON is a 400 and an oversized body is a 413 (covers both branches).
        req = urllib.request.Request(base + "/feedback", data=b"{bad", method="POST",
                                     headers={"Content-Type": "application/json",
                                              "X-KB-Token": "tok"})
        with pytest.raises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(req, timeout=5)
        assert caught.value.code == 400
        monkeypatch.setattr(http_mod, "MAX_BODY", 5)
        status, body = _post(base, "/feedback", {"id": "a"}, {"X-KB-Token": "tok"})
        assert status == 413
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_record_feedback_validation_and_io_error(tmp_path):
    kb = _kb(tmp_path)
    assert kb.record_feedback({"id": "a"}, token="bad")["code"] == 403
    assert kb.record_feedback([], token="tok")["code"] == 400
    assert kb.record_feedback({"x": object()}, token="tok")["code"] == 400
    assert kb.record_feedback({"id": "a"}, token="tok")["ok"] is True
    (kb.meta / "feedback.jsonl").unlink()
    (kb.meta / "feedback.jsonl").mkdir()
    assert kb.record_feedback({"id": "a"}, token="tok")["code"] == 500


def test_http_head_timeout_and_security_headers(tmp_path):
    kb = _kb(tmp_path)
    assert http_mod.make_handler(kb).timeout == http_mod.REQUEST_TIMEOUT
    httpd, base = _serve(kb)
    try:
        with urllib.request.urlopen(base + "/health", timeout=5) as r:
            get_body = r.read()
            assert r.headers["X-Content-Type-Options"] == "nosniff"
            assert r.headers["X-Frame-Options"] == "DENY"
            assert r.headers["Referrer-Policy"] == "no-referrer"
            assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
        req = urllib.request.Request(base + "/health", method="HEAD")
        with urllib.request.urlopen(req, timeout=5) as r:
            assert r.status == 200 and r.read() == b""
            assert int(r.headers["Content-Length"]) == len(get_body)
            assert r.headers["Content-Type"].startswith("application/json")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_notifications_without_id_and_invalid_batch_entries(tmp_path):
    kb = _kb(tmp_path)
    for method in ("initialize", "ping", "tools/list", "nope"):
        assert stdio_mod.handle(kb, {"jsonrpc": "2.0", "method": method}, None) is None
    # An explicit null id is not a missing id: errors still come back with id null.
    assert stdio_mod.handle(kb, {"jsonrpc": "2.0", "id": None, "method": "ping",
                                 "params": "bad"}, None)["error"]["code"] == -32602
    out = io.StringIO()
    lines = [
        json.dumps([]),
        json.dumps([42, "bad", {"jsonrpc": "2.0", "id": 1, "method": "ping"}]),
    ]
    stdio_mod.serve(kb, stdin=io.StringIO("\n".join(lines)), stdout=out)
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert replies[0]["error"]["code"] == -32600 and replies[0]["id"] is None
    assert [r["id"] for r in replies[1]] == [None, None, 1]
    assert all(r.get("error", {}).get("code") == -32600 for r in replies[1][:2])


def test_http_empty_and_invalid_batches(tmp_path):
    kb = _kb(tmp_path)
    httpd, base = _serve(kb)
    try:
        status, body = _post(base, "/mcp", [])
        assert status == 400 and body["error"]["code"] == -32600
        status, body = _post(base, "/mcp", [42, {"jsonrpc": "2.0", "id": 1, "method": "ping"}])
        assert status == 400
        assert body[0]["error"]["code"] == -32600 and body[1]["id"] == 1
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_put_empty_payload_etag_does_not_fall_back_to_if_match(tmp_path):
    kb = _kb(tmp_path)
    httpd, base = _serve(kb)
    try:
        status, body = _post(base, "/put", {"text": DOC % ("a", "Alpha", "base")},
                             {"X-KB-Token": "tok"})
        assert status == 200
        etag = body["etag"]
        status, body = _post(base, "/put", {"text": DOC % ("a", "Alpha", "explicit blank"),
                                            "etag": ""},
                             {"X-KB-Token": "tok", "If-Match": etag})
        assert status == 409 and body["code"] == 409
        assert "base" in kb.show("a")["body"]
        status, body = _post(base, "/put", {"text": DOC % ("a", "Alpha", "header works")},
                             {"X-KB-Token": "tok", "If-Match": etag})
        assert status == 200
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_reindex_retries_permission_error_and_cleans_up(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    original = core.os.replace
    calls = []

    def flaky(src, dst):
        calls.append(1)
        if len(calls) == 1:
            raise PermissionError("index busy")
        return original(src, dst)

    monkeypatch.setattr(core.os, "replace", flaky)
    monkeypatch.setattr(core.time, "sleep", lambda _s: None)
    assert kb.reindex(force=True) is True
    assert len(calls) == 2
    monkeypatch.setattr(core.os, "replace", lambda src, dst: (_ for _ in ()).throw(
        PermissionError("still busy")))
    with pytest.raises(PermissionError):
        kb.reindex(force=True)
    assert list(kb.index_path.parent.glob("*.tmp")) == []
