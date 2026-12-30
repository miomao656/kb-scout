"""Tests for configurable HTTP limits and shared write-lock paths (1.4.0)."""
import argparse
import json
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from kb_scout import KB, cli
from kb_scout import http as http_mod

DOC = "---\nid: %s\ntitle: %s\nupdated: 2026-12-30\n---\n\n%s\n"


def _kb(tmp_path):
    root = tmp_path / "kb"
    (root / "ops").mkdir(parents=True)
    (root / "ops" / "a.md").write_text(DOC % ("a", "Alpha", "base body"))
    kb = KB(root)
    kb.meta.mkdir(exist_ok=True)
    kb.token_file.write_text("tok")
    return kb


def test_shared_write_lock_file_serializes_separate_indexes(tmp_path):
    root = tmp_path / "kb"
    (root / "ops").mkdir(parents=True)
    (root / "ops" / "a.md").write_text(DOC % ("a", "Alpha", "base body"))
    shared = tmp_path / "shared-write.lock"
    kb1 = KB(root, index_path=root / "_meta" / "one.db", write_lock_file=shared)
    kb2 = KB(root, index_path=root / "_meta" / "two.db", write_lock_file=shared)
    kb1.meta.mkdir(exist_ok=True)
    kb1.token_file.write_text("tok")
    assert kb1.put(DOC % ("a", "Alpha", "base body"), token="tok")["ok"]
    etag = kb1.show("a")["etag"]
    original = kb1._atomic_write
    started = threading.Event()

    def slow_write(path, text):
        started.set()
        time.sleep(0.25)
        return original(path, text)

    kb1._atomic_write = slow_write
    results = []

    def writer(kb, n):
        results.append(kb.put(DOC % ("a", "Alpha", f"writer {n}"), token="tok", etag=etag))

    first = threading.Thread(target=writer, args=(kb1, 1))
    first.start()
    assert started.wait(3)
    second = threading.Thread(target=writer, args=(kb2, 2))
    second.start()
    first.join(5)
    second.join(5)
    assert not first.is_alive() and not second.is_alive()
    assert sum(1 for res in results if res["ok"]) == 1
    assert any(res.get("code") == 409 for res in results)
    assert shared.exists()
    assert not (root / "_meta" / "one.db.write.lock").exists()
    assert not (root / "_meta" / "two.db.write.lock").exists()


def test_write_lock_file_default_and_cli_env(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    assert kb.write_lock_file == kb.index_path.with_name("index.db.write.lock")
    monkeypatch.delenv("KB_WRITE_LOCK_FILE", raising=False)
    base = {"root": str(tmp_path), "index": None, "token_file": None, "reindex_interval": None,
            "query_log_buffer": None}
    arg = tmp_path / "arg.lock"
    assert cli.build_kb(argparse.Namespace(**base, write_lock_file=str(arg))).write_lock_file == arg
    env = tmp_path / "env.lock"
    monkeypatch.setenv("KB_WRITE_LOCK_FILE", str(env))
    assert cli.build_kb(argparse.Namespace(**base)).write_lock_file == env
    monkeypatch.delenv("KB_WRITE_LOCK_FILE")
    default = cli.build_kb(argparse.Namespace(**base))
    assert default.write_lock_file == default.index_path.with_name("index.db.write.lock")


def test_http_limits_override_defaults(tmp_path):
    kb = _kb(tmp_path)
    handler = http_mod.make_handler(kb, max_body=5, request_timeout=2.5)
    assert handler.timeout == 2.5
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        req = urllib.request.Request(base + "/mcp", data=b'{"a":1}', method="POST",
                                     headers={"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(req, timeout=5)
        assert caught.value.code == 413
        assert "over 5 bytes" in json.loads(caught.value.read())["error"]
        small = urllib.request.Request(base + "/mcp", data=b"{}", method="POST",
                                       headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(small, timeout=5) as r:
            assert r.status == 202
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_serve_limits_resolution_and_validation(tmp_path, monkeypatch):
    for key in ("KB_HTTP_MAX_BODY", "KB_HTTP_TIMEOUT"):
        monkeypatch.delenv(key, raising=False)
    assert cli._serve_limits(argparse.Namespace()) == (None, None)
    monkeypatch.setenv("KB_HTTP_MAX_BODY", "100")
    monkeypatch.setenv("KB_HTTP_TIMEOUT", "2.5")
    assert cli._serve_limits(argparse.Namespace()) == (100, 2.5)
    assert cli._serve_limits(argparse.Namespace(max_body=50, request_timeout=1.5)) == (50, 1.5)
    monkeypatch.setenv("KB_HTTP_MAX_BODY", "bad")
    monkeypatch.setenv("KB_HTTP_TIMEOUT", "worse")
    assert cli._serve_limits(argparse.Namespace()) == (None, None)
    with pytest.raises(ValueError, match="max body"):
        cli._serve_limits(argparse.Namespace(max_body=0))
    with pytest.raises(ValueError, match="request timeout"):
        cli._serve_limits(argparse.Namespace(request_timeout=-1))


def test_cli_serve_passes_limits_and_reports_errors(tmp_path, monkeypatch, capsys):
    kb = _kb(tmp_path)
    calls = {}
    monkeypatch.setattr(http_mod, "serve", lambda kb, **kw: calls.setdefault("http", kw))
    for key in ("KB_HTTP_MAX_BODY", "KB_HTTP_TIMEOUT", "KB_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    args = argparse.Namespace(cmd="serve", bind="127.0.0.1", port=0, token=None, quiet=True,
                              max_body=777, request_timeout=2.5)
    assert cli._run(kb, args) == 0
    assert calls["http"]["max_body"] == 777 and calls["http"]["request_timeout"] == 2.5
    assert calls["http"]["bind"] == "127.0.0.1" and calls["http"]["port"] == 0
    bad = argparse.Namespace(cmd="serve", bind="127.0.0.1", port=0, token=None, quiet=True,
                             max_body=0, request_timeout=None)
    assert cli._run(kb, bad) == 2
    assert "max body" in capsys.readouterr().err


def test_stats_reports_write_lock_path(tmp_path):
    kb = _kb(tmp_path)
    assert kb.stats()["write_lock"] == str(kb.index_path.with_name("index.db.write.lock"))
    custom = tmp_path / "shared-write.lock"
    assert KB(kb.root, write_lock_file=custom).stats()["write_lock"] == str(custom)
