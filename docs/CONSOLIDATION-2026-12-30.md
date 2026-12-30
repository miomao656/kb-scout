# Consolidating a legacy REST KB onto kb-scout — 2026-12-30

This note records the 1.2.0 follow-up to [REVIEW-2026-12-30.md](REVIEW-2026-12-30.md): making kb-scout a drop-in
for the older read/write REST service so a deployment can run **one** KB service, one index and one write path,
then hardening the remaining HTTP/protocol edges.

## Compatibility surface added in 1.2.0

| Legacy client call | kb-scout response / behaviour |
|---|---|
| `GET /docs` | `{relative path: raw markdown}` for every indexed document; reserved paths and unreadable files are omitted, matching `/list`/`/show` visibility |
| `GET /search?...` | existing hits/n/offset fields plus **`total`** (same value as `n`) |
| `GET /gaps?days=N` | existing misses/frequent plus **`window_days`**, **`searches`**, **`distinct`**, **`zero_result`**; reads both `queries.jsonl` and `queries.jsonl.1` |
| `GET /doctor` | existing **`problems`** plus **`ok`**, **`issues`**, **`issue_count`**, **`docs`**, **`domains`**, **`queries_logged`** |
| `GET /health` | existing ok/docs/tools/version plus **`relax: true`** and **`meta_aware: true`** |
| `POST /put` | unchanged `{"text": ...}` + token header; validated id/`path`, atomic write, reindex, etag/`If-Match` support |
| `POST /delete` | unchanged `{"id": ..., "reason": ...}` + token header; audited deletion |
| `POST /feedback` | token-gated JSON object appended to `_meta/feedback.jsonl` with `ts` and `client` |

`kb_gaps`'s structured result and output schema also expose the new gap totals. `/docs` and `/feedback` are intentionally
small compatibility surfaces, not a new primary workflow; the MCP tools and `/search`/`/show` remain the agent path.

## Client/side changes used in the reference rollout

- Point each `kb` CLI copy at the kb-scout URL and change its legacy help strings; the command set it uses
  (`/docs`, `/search`, `/gaps`, `/doctor`, `/put`, `/feedback`) is covered above. `--host` now maps to kb-scout's
  `host` filter instead of the old `domain` parameter.
- Point `kb-curate` (`KB_API`) and `kb-gaps-digest` (`KB_URL`) at kb-scout. The curator's `/docs` bulk read, `/search`,
  `/gaps`, `/put` and `/delete` calls work unchanged with the new `/docs` and token file.
- Give the kb-scout service the existing token file (`--token-file`), keeping mode `0600`; verify
  `GET /stats` reports `writes_enabled: true` while `kb_put` without a header still returns 403. Token-gated HTTP
  writes were previously only on the legacy service; verify with one disposable document (create → search → delete)
  before switching clients.
- Point the services dashboard KB card and health probe at kb-scout (`/health`, which now reports the version and
  counts) and restart it.
- Only after all callers pass against kb-scout, stop and disable the legacy unit. Keep the old script, unit and
  index as rollback copies; leave the legacy URL unreferenced.

## Rollback

1. Re-enable/start the legacy service from its backup unit/script and check its `/health`.
2. Point `kb` CLI copies, `kb-curate`, `kb-gaps-digest` and the dashboard card back to the legacy URL.
3. Restore kb-scout's previous package directory if needed and restart it. Markdown is the source of truth, so no
   document data lives only in either service's SQLite index.

## Hardening in the same release

- **HTTP:** 30-second request socket timeout; `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
  `X-Frame-Options: DENY`, and a same-origin CSP on responses; `HEAD` on all GET routes; body errors close the
  connection. These are defence-in-depth; keep the service behind TLS/reverse-proxy auth for non-local exposure.
- **Query-log retention:** `gaps()` reads the active log and its `.1` rotation; rotation no longer silently drops
  part of the 7/30-day history. Cache keys include both file states.
- **JSON-RPC:** methods sent without an `id` are notifications (no stdio line; HTTP 202); an explicit `id: null`
  still receives a null-id response. Non-object batch entries return `-32600` with `id: null`; an empty batch is
  rejected rather than treated as a notification.
- **Conditional writes:** an explicitly empty payload `etag` is no longer treated as absent and cannot fall back
  to a matching `If-Match` header; omitted/`null` payload etag still uses `If-Match`.
- **Index replacement:** idle pooled readers are invalidated before `os.replace`, and `PermissionError` from a
  transient reader handle is retried 5 × 50 ms before failing. This targets Windows-style sharing violations; the
  POSIX path is unchanged.

## Validation

- Local suite: **198 tests, 100 % statement + 100 % branch coverage**; ruff clean. The new regression module is
  `tests/test_consolidation_20261230.py`; the legacy client shapes are exercised through HTTP and direct API tests.
- Clean-venv wheel smoke: version, CLI search/doctor, HTTP health, concurrent search, `/docs`, `/gaps`, `/doctor`,
  `/feedback` auth, `HEAD`, and security headers verified.
- Reference deployment: 1.2.0 installed with the legacy service still running; a disposable token-gated
  create/search/delete cycle passed on kb-scout; `kb list/search/show/gaps/doctor`, `kb-curate digest/prune --dry-run`,
  `kb-gaps-digest` (temporary root) and the services-dashboard KB probe were exercised against kb-scout before the
  legacy unit was disabled; `/stats` reported `writes_enabled: true`, MCP reported version 1.2.0, and `kb_put`
  without a token still returned 403. After retirement, the legacy unit was inactive/disabled, `:8094` no longer
  served the KB, and kb-scout `/health` reported version 1.2.0 with 389 documents.
- Rollout cleanup: 36 zero-hit `kb-scout` records created by pre-fix concurrency testing were removed from the
  reference query log (backup `_meta/queries.jsonl.bak-20261230-pre-consolidation` kept); the gap report no longer
  lists `kb-scout` as undocumented.

## Follow-up implemented in 1.3.0 (same day)

See [HARDENING-2026-12-30.md](HARDENING-2026-12-30.md).

- **Cross-process write serialization:** `put`/`delete` now hold `<index>.write.lock` across the compare-and-write
  and reindex sequence, so processes sharing an index path cannot both pass the ETag check.
- **Strict dashboard CSP:** dashboard CSS/JS moved to `/assets/dashboard.css` and `/assets/dashboard.js`; inline
  style attributes were removed, and the CSP no longer needs `'unsafe-inline'`.
- **Directory fsync:** Markdown `_atomic_write` now fsyncs the parent directory after `os.replace` (best-effort).
- **Follow-up 1.4.0:** the 30 s timeout/2 MB body limit are configurable (`--request-timeout`/`--max-body`, env
  `KB_HTTP_TIMEOUT`/`KB_HTTP_MAX_BODY`), and writers using separate indexes can point at one shared lock path via
  `--write-lock-file`/`KB_WRITE_LOCK_FILE`; see [CONFIG-2026-12-30.md](CONFIG-2026-12-30.md).
