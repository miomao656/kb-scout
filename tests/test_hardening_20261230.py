"""Regression tests for the 1.3.0 hardening: cross-process writes, strict CSP, dir fsync."""
import pathlib
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from kb_scout import KB, core
from kb_scout import http as http_mod

DOC = "---\nid: %s\ntitle: %s\nupdated: 2026-12-30\n---\n\n%s\n"


def _serve(kb):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), http_mod.make_handler(kb))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


def _kb(tmp_path):
    root = tmp_path / "kb"
    (root / "ops").mkdir(parents=True)
    (root / "ops" / "a.md").write_text(DOC % ("a", "Alpha", "base body"))
    kb = KB(root)
    kb.meta.mkdir(exist_ok=True)
    kb.token_file.write_text("tok")
    return kb


def test_conditional_put_is_serialized_across_kb_instances(tmp_path, monkeypatch):
    kb1 = _kb(tmp_path)
    kb2 = KB(kb1.root)
    assert kb1.put(DOC % ("a", "Alpha", "base body"), token="tok")["ok"]
    etag = kb1.show("a")["etag"]
    original = kb1._atomic_write
    started = threading.Event()
    results = []

    def slow_write(path, text):
        started.set()
        time.sleep(0.25)
        return original(path, text)

    monkeypatch.setattr(kb1, "_atomic_write", slow_write)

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
    assert len(results) == 2
    assert sum(1 for res in results if res["ok"]) == 1
    assert any(res.get("code") == 409 for res in results)
    assert (kb1.root / "_meta" / "index.db.write.lock").exists()
    assert (kb1.root / "ops" / "a.md").read_text().splitlines()[-1] in ("writer 1", "writer 2")


def test_atomic_write_fsyncs_parent_directory(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    seen = []
    monkeypatch.setattr(core, "_fsync_dir", lambda path: seen.append(pathlib.Path(path)))
    res = kb.put(DOC % ("new", "New", "body"), token="tok", path="ops/new.md")
    assert res["ok"] is True
    assert seen == [kb.root / "ops"]
    assert kb.delete("new", token="tok", reason="x")["ok"] is True


def test_fsync_dir_handles_missing_and_unsupported(tmp_path, monkeypatch):
    core._fsync_dir(tmp_path / "does-not-exist")       # os.open fails -> no-op
    monkeypatch.setattr(core.os, "fsync", lambda _fd: (_ for _ in ()).throw(OSError("no fsync")))
    core._fsync_dir(tmp_path)                           # os.fsync fails -> best-effort no-op


def test_dashboard_assets_strict_csp_and_304(tmp_path):
    kb = _kb(tmp_path)
    httpd, base = _serve(kb)
    try:
        with urllib.request.urlopen(base + "/", timeout=5) as r:
            html = r.read().decode()
            csp = r.headers["Content-Security-Policy"]
        assert "unsafe-inline" not in csp
        assert "script-src 'self'" in csp and "style-src 'self'" in csp
        assert "/assets/dashboard.css" in html and "/assets/dashboard.js" in html
        assert "style=" not in html and "<style" not in html and "<script>" not in html
        assert "style=" not in http_mod.DASHBOARD_JS
        for asset, ctype, needle in [
            ("/assets/dashboard.css", "text/css", ".hidden"),
            ("/assets/dashboard.js", "application/javascript", "use strict"),
        ]:
            with urllib.request.urlopen(base + asset, timeout=5) as r:
                body = r.read().decode()
                assert r.headers["Content-Type"].startswith(ctype)
                assert r.headers["X-Content-Type-Options"] == "nosniff"
                etag = r.headers["ETag"]
            assert needle in body
            req = urllib.request.Request(base + asset, headers={"If-None-Match": etag})
            try:
                urllib.request.urlopen(req, timeout=5)
                raise AssertionError("expected 304")
            except urllib.error.HTTPError as exc:
                assert exc.code == 304
    finally:
        httpd.shutdown()
        httpd.server_close()
