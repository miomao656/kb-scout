# CI browser gate, deployment preflight and shared-lock convention — 1.5.0 (2026-12-30)

Follow-up to [CONFIG-2026-12-30.md](CONFIG-2026-12-30.md): automates the dashboard/CSP check in CI and turns the
shared write-lock convention into a concrete deployment check.

## CI browser gate

`.github/workflows/ci.yml` gains a **`browser` job** (after `test`, alongside `build`) on `ubuntu-latest`:

1. Python 3.13 + Node 24; `pip install -e ".[dev]"`.
2. Chromium installed with `npx --yes playwright@latest install --with-deps chromium`; the executable path is put in
   `CHROMIUM` for the check. No npm package is imported at runtime.
3. A deterministic 3-document fixture (`needle`, `other`, `third`; token `ci-token`) is indexed and served on
   `127.0.0.1:8117`.
4. `deploy/verify_deployment.py --base-url http://127.0.0.1:8117 --expect-write-lock
   /tmp/kb-ci-dashboard/_meta/index.db.write.lock` runs the HTTP preflight.
5. `tests/browser/dashboard_csp_check.mjs` loads the page in headless Chromium via the DevTools Protocol and runs the
   same checks as the manual browser pass: strict CSP, CSS/JS delivery, computed styles, document table, search,
   viewer, delete dialog open/cancel (dummy token, no deletion), zero CSP violations/console errors/failed requests.
6. Screenshots + `browser-check-result.json` are uploaded as the `dashboard-browser-check` artifact.

The script needs Node >= 22 for its global `WebSocket` and no npm dependencies:

```bash
# after starting a fixture server on :8117
KB_URL=http://127.0.0.1:8117/ EXPECT_DOCS=3 EXPECT_QUERY=needle \
  BROWSER_OUT=tests/browser/out node tests/browser/dashboard_csp_check.mjs
```

Environment overrides for other deployments: `KB_URL`, `EXPECT_DOCS`, `EXPECT_QUERY`, `EXPECT_MIN_HITS`,
`BROWSER_OUT`, `CHROMIUM`, `CHROMIUM_NO_SANDBOX=1` (adds `--no-sandbox --disable-dev-shm-usage`, used by the
GitHub-hosted Linux runner where unprivileged user namespaces are unavailable). `tests/browser/out/` is git-ignored.
Local Chromium auto-discovery checks Playwright
caches on macOS/Linux, then system Chrome/Chromium/Brave paths.

## Deployment preflight

```bash
python3 deploy/verify_deployment.py \
  --base-url http://127.0.0.1:8117 \
  --expect-write-lock /var/lib/kb-scout/index.db.write.lock \
  [--expect-version 1.5.0]
```

It is read-only and checks: `/health` (`ok`, version, docs); `/stats` (`write_lock` present, docs match, optional
expected lock path using realpath comparison so `/tmp` vs `/private/tmp` is fine, `writes_enabled` boolean); `/` (200,
strict CSP equal to the expected policy with no `unsafe-inline`, security headers, external CSS/JS links, no inline
`style=`/`<script>`); and both `/assets/dashboard.{css,js}` (200, MIME, non-empty). Any failure prints `FAIL ...` and
exits 1.

`/stats` now reports **`write_lock`** (`KB.stats()` + `kb_stats` schema) so the effective cross-process lock path is
visible to deployment checks without guessing from flags.

## Shared write-lock convention for a second writer host

Current reference deployment remains **single writer host**: hub kb-scout owns the service and writes; the default
lock is `<index>.write.lock` next to the index, and no shared lock path is configured. A probe on the existing NAS
`_meta` path showed the second host could not open a hub-created probe file for writing, so that path is **not** a
valid shared lock candidate as mounted today.

If a second writer host is added:

1. Choose a shared lock path that is the **same file** from every writer host and lies on a filesystem with reliable
   cross-host `flock` (or Windows `msvcrt`) and write permissions for the writer user.
2. Point every writer at it: `--write-lock-file PATH` / `KB_WRITE_LOCK_FILE`, while each host keeps its own local
   `--index` path.
3. Prove exclusion before relying on it:
   - Host A: `python3 deploy/lock_probe.py hold /shared/path --seconds 5`
   - Host B (while A holds): `python3 deploy/lock_probe.py expect-blocked /shared/path`
   - `BLOCKED`/exit 0 means the lock works; `ACQUIRED`/exit 1 means it does **not** — keep one writer host.
4. Add `deploy/verify_deployment.py --expect-write-lock /shared/path` to each writer's deployment check; `/stats`
   must report that exact path.
5. Keep external editors out of the tree or accept they bypass the lock; never point the lock at a filesystem whose
   cross-host locking has not passed the probe.

`deploy/lock_probe.py` is standard-library only (`flock` on POSIX, `msvcrt` on Windows) and also helps diagnose lock
problems locally.

## Validation

- **208 tests, 100 % statement + 100 % branch coverage**, ruff clean; new `/stats.write_lock` test in
  `tests/test_config_20261230.py`; CI YAML parsed and the browser job's fixture flow exercised locally with the repo
  script (`BROWSER_CHECK_OK docs=3 query="needle" hits=1`), `deploy/verify_deployment.py` passed on the fixture and
  failed on a wrong expected lock path, and `deploy/lock_probe.py` returned `BLOCKED` while `hold` was active and
  `ACQUIRED` (exit 1) after release.
- The GitHub Actions `browser` job result for the 1.5.0 commit is recorded in the homelab history note/evidence.
