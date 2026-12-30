#!/usr/bin/env python3
"""Read-only HTTP preflight for a kb-scout deployment.

Checks health, stats/write-lock convention, strict CSP/dashboard asset wiring and
same-origin CSS/JS delivery. Exits non-zero on the first failed group.

Usage:
    python3 deploy/verify_deployment.py --base-url http://127.0.0.1:8117
    python3 deploy/verify_deployment.py --base-url http://127.0.0.1:8117 \
        --expect-write-lock /var/lib/kb-scout/index.db.write.lock
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

EXPECTED_CSP = (
    "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; "
    "img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


def _fetch(url: str, timeout: float) -> tuple[int, dict[str, str], bytes]:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        headers = {k.lower(): v for k, v in resp.headers.items()}
        return resp.status, headers, resp.read()


def _json(raw: bytes, label: str) -> dict:
    try:
        value = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError(f"{label}: invalid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"{label}: expected a JSON object")
    return value


def verify(base_url: str, expect_write_lock: str | None = None,
           expect_version: str | None = None, timeout: float = 10.0) -> list[str]:
    base = base_url.rstrip("/")
    failures: list[str] = []

    def check(label: str, condition: bool, detail: str = "") -> None:
        if condition:
            print(f"ok   {label}")
        else:
            print(f"FAIL {label}{': ' + detail if detail else ''}")
            failures.append(label)

    try:
        status, _headers, raw = _fetch(base + "/health", timeout)
        health = _json(raw, "/health")
        check("/health status", status == 200)
        check("/health ok", health.get("ok") is True)
        check("/health version", isinstance(health.get("version"), str) and bool(health["version"]),
              str(health.get("version")))
        if expect_version:
            check("/health version matches", health.get("version") == expect_version, str(health.get("version")))
        check("/health docs", isinstance(health.get("docs"), int) and health["docs"] >= 0)
    except (OSError, ValueError, RuntimeError, urllib.error.URLError) as exc:
        failures.append(f"/health: {exc}")
        print(f"FAIL /health: {exc}")
        return failures

    try:
        status, _headers, raw = _fetch(base + "/stats", timeout)
        stats = _json(raw, "/stats")
        check("/stats status", status == 200)
        lock = stats.get("write_lock")
        check("/stats write_lock reported", isinstance(lock, str) and bool(lock), str(lock))
        if expect_write_lock:
            matches = isinstance(lock, str) and (lock == expect_write_lock or
                                                os.path.realpath(lock) == os.path.realpath(expect_write_lock))
            check("/stats write_lock convention matches", matches,
                  f"actual={lock!r} expected={expect_write_lock!r}")
        check("/stats docs match /health", stats.get("docs") == health.get("docs"))
        check("/stats writes_enabled is bool", isinstance(stats.get("writes_enabled"), bool))
    except (OSError, ValueError, RuntimeError, urllib.error.URLError) as exc:
        failures.append(f"/stats: {exc}")
        print(f"FAIL /stats: {exc}")

    csp = ""
    try:
        status, headers, raw = _fetch(base + "/", timeout)
        html = raw.decode("utf-8", "replace")
        csp = headers.get("content-security-policy", "")
        check("/ status", status == 200)
        check("CSP is strict (no unsafe-inline)", "unsafe-inline" not in csp, csp)
        check("CSP matches expected policy", csp == EXPECTED_CSP, csp)
        check("security headers", headers.get("x-content-type-options") == "nosniff"
              and headers.get("x-frame-options") == "DENY" and bool(headers.get("referrer-policy")))
        check("dashboard links external CSS", "/assets/dashboard.css" in html)
        check("dashboard links external JS", "/assets/dashboard.js" in html)
        check("dashboard has no inline style/script",
              "style=" not in html and "<style" not in html and "<script>" not in html)
    except (OSError, urllib.error.URLError) as exc:
        failures.append(f"/: {exc}")
        print(f"FAIL /: {exc}")

    for asset, ctype in (("/assets/dashboard.css", "text/css"),
                         ("/assets/dashboard.js", "application/javascript")):
        try:
            status, headers, raw = _fetch(base + asset, timeout)
            check(f"{asset} status/type/body",
                  status == 200 and headers.get("content-type", "").startswith(ctype) and len(raw) > 0,
                  f"status={status} type={headers.get('content-type')} bytes={len(raw)}")
        except (OSError, urllib.error.URLError) as exc:
            failures.append(f"{asset}: {exc}")
            print(f"FAIL {asset}: {exc}")

    if failures:
        print(f"verify-deployment: {len(failures)} failure(s)")
    else:
        print(f"verify-deployment: OK ({base}, version {health.get('version')}, "
              f"docs {health.get('docs')}, write_lock {stats.get('write_lock')})")
    return failures


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base-url", default="http://127.0.0.1:8117")
    p.add_argument("--expect-write-lock", default=None,
                   help="assert /stats.write_lock equals this shared/default path")
    p.add_argument("--expect-version", default=None)
    p.add_argument("--timeout", type=float, default=10.0)
    args = p.parse_args(argv)
    return 1 if verify(args.base_url, args.expect_write_lock, args.expect_version, args.timeout) else 0


if __name__ == "__main__":
    sys.exit(main())
