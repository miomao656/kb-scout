# Hardening follow-up — 1.3.0 (2026-12-30)

Implements the three remaining follow-ups from [REVIEW-2026-12-30.md](REVIEW-2026-12-30.md) and
[CONSOLIDATION-2026-12-30.md](CONSOLIDATION-2026-12-30.md).

## 1. Inter-process write serialization

`put()`/`delete()` already serialized threads through a per-`KB` lock and serialized index rebuilds through
`<index>.lock`. Conditional writes were still only safe within one process: two processes sharing an index path
could both pass the ETag check before either wrote.

- `_file_lock()` was factored into `_lock_file(path)` (POSIX `flock` / Windows `msvcrt`), used for both the index
  lock (`<index>.lock`) and a new write lock (`<index>.write.lock`).
- `put()` and `delete()` acquire the in-process lock and then `<index>.write.lock` for the whole
  lookup → ETag check → write/replace → reindex sequence. Lock order is always process lock → write lock → index
  lock, so a concurrent `reindex()` cannot deadlock with a writer.
- Scope: this coordinates processes **sharing the same index path** (the normal multi-worker/same-host case).
  Different hosts that write the same Markdown through different local indexes are still outside the lock; keep one
  writer host for a shared tree, as documented.
- Regression: `test_conditional_put_is_serialized_across_kb_instances` (two `KB` instances over one index, same
  base etag, delayed first write → exactly one 200 and one 409).

## 2. Strict dashboard CSP (no `unsafe-inline`)

The dashboard was a single HTML page with inline CSS/JS and inline `style=` attributes, so the CSP had to allow
`'unsafe-inline'`.

- `dashboard.py` now exports `DASHBOARD_CSS`, `DASHBOARD_JS` and `DASHBOARD_HTML`. The HTML links
  `/assets/dashboard.css` and loads `/assets/dashboard.js`; ~15 KB of CSS/JS moved out of the HTML.
- Inline styles were replaced with classes: `.hidden`, `.table-wrap`, `.dialog.narrow`, `button.danger-solid`,
  `td.actions`, `h2.subhead(.spaced)`. `search-panel` toggling uses `classList`, not `.style.display`.
- HTTP serves both assets with ETag/304 (`Cache-Control: no-cache`, gzip for larger bodies via `_send`), and the
  shared CSP is now:
  `default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'`.
- Regressions: `test_dashboard_assets_strict_csp_and_304`, plus the updated dashboard read test. `node --check` on
  the extracted JS passes.

## 3. Directory fsync after Markdown replace

`put()` already fsynced the temporary file before `os.replace()`, but a crash could lose the directory entry rename.

- `_atomic_write()` now calls `_fsync_dir(path.parent)` after `os.replace()`.
- `_fsync_dir()` opens the directory `O_RDONLY`, fsyncs it, and closes it; `os.open`/`os.fsync` failures are
  ignored so platforms where directory fsync is unsupported (Windows) keep working. Markdown writes therefore do
  file fsync + atomic replace + best-effort parent-directory fsync.
- Regressions: `test_atomic_write_fsyncs_parent_directory`, `test_fsync_dir_handles_missing_and_unsupported`.

## Validation

- **202 tests, 100 % statement + 100 % branch coverage**, ruff clean; four new tests in
  `tests/test_hardening_20261230.py`; JS syntax checked with Node.
- Clean-venv wheel smoke and reference-deployment checks are recorded in the 1.3.0 release/history evidence.
- Follow-up 1.4.0: the 30 s timeout / 2 MB cap are configurable (`--request-timeout`/`--max-body`, env
  `KB_HTTP_TIMEOUT`/`KB_HTTP_MAX_BODY`), and cross-host writers with separate indexes can share one lock via
  `--write-lock-file`/`KB_WRITE_LOCK_FILE`; see [CONFIG-2026-12-30.md](CONFIG-2026-12-30.md).
