# Production operations checklist

kb-scout is a small local service, not a multi-tenant platform. This checklist is for running it reliably on a
machine that owns a curated Markdown corpus (on-prem, homelab, developer workstation or an air-gapped box).

## Supported environment

- Python **3.10–3.14**, standard library only (SQLite must be built with FTS5; `kb-scout doctor` probes FTS5
  availability and reports it as a problem when missing).
- Linux and macOS are the primary targets; Windows uses an `msvcrt` byte-range lock alongside the POSIX `flock`
  path. The index lock coordinates kb-scout processes; external Markdown writers are not coordinated.
- One authoritative Markdown tree per `KB_ROOT`. Git/file backups are the source-of-truth backup; `_meta/` is derived
  operational state (index, query log, prune log, token).

## Deployment checklist

1. **Permissions**
   - Run as an unprivileged user that can read `KB_ROOT` and write only the intended `_meta/` + Markdown tree.
   - If writes are needed, `chmod 600 <root>/_meta/token`; never commit the token or put it in Markdown. Use
     `KB_TOKEN_FILE` or `--token-file` if the token lives elsewhere. Prefer MCP stdio/env tokens for local harnesses.
   - Set a restrictive umask; keep backups of the Markdown tree and token separately.
2. **Bind/auth**
   - Keep the default `--bind 127.0.0.1`; use stdio for local harnesses. Reads/dashboard are intentionally open.
   - For LAN/remote use, put HTTPS + authentication/authorization in front of the service, limit source networks, and
     set firewall rules. Never expose the raw HTTP service to the public internet. See `SECURITY.md`.
   - Do not expose `--token` in shell history/process lists; prefer env/token file.
3. **Service management**
   - Use `./install.sh --systemd` or `deploy/kb-scout.service`; set `Restart=on-failure`, a dedicated user and
     explicit `KB_ROOT`; `RestartSec` avoids tight crash loops. Keep logs on stderr/journald.
   - `GET /health` is lightweight (uses the index count when present); monitor it and `/overview` for docs, errors and
     doctor problems. `/overview` is a snapshot and may scan on first use if the index is not built.
   - Run `kb-scout doctor` before releases/backup restores; it flags duplicate/unsafe ids and secret-like lines.
   - HTTP handlers enforce a socket timeout (default 30 s; `--request-timeout`/`KB_HTTP_TIMEOUT`), a body cap
     (default 2,000,000 bytes; `--max-body`/`KB_HTTP_MAX_BODY`), send nosniff/no-referrer/frame-deny and a strict CSP
     (`script-src 'self'; style-src 'self'`; dashboard assets are `/assets/dashboard.{css,js}`) and answer `HEAD`
     for `GET` routes. Keep them behind TLS/reverse proxy for remote exposure; `/docs` returns the full raw corpus
     to any reader, so restrict the bind/firewall accordingly.
4. **Index and updates**
   - Build the index with `kb-scout --root ... reindex` after bulk imports. Normal searches/list/stats rebuild lazily
     and update changed documents incrementally (schema versioned; old/corrupt indexes fall back to full rebuild).
   - Search/list/stats reflect the index snapshot: external edits can take up to the 30s lazy interval to appear;
     writes through `kb-scout put`/`delete` update the index immediately. For a service that must notice external
     edits immediately, set `KB_REINDEX_INTERVAL=0` or pass `--reindex-interval 0` (each request checks the tree
     signature, trading CPU for freshness). Call `reindex` after large external changes.
   - Do not copy `_meta/index.db` between hosts as truth; copy Markdown and rebuild. Writes are atomic on POSIX
     (file fsync + replace + best-effort parent-directory fsync) and ETag-conditional; use `kb_show.etag` →
     `kb_put.etag` for agent edits. Writers sharing one index path are serialized by `<index>.write.lock`; writers
     using separate indexes over one tree can share one lock via `--write-lock-file`/`KB_WRITE_LOCK_FILE` (where
     locking is reliable on the shared filesystem), or otherwise designate one writer host (read-only replicas are
     fine). External editors are still uncoordinated.
   - Index/lock files (`<index>.lock`, `<index>.write.lock`) and `-journal`/`-wal` side files are disposable; a
     corrupt index is rebuilt on the next index operation. Keep the index directory and both lock files on a local
     writable filesystem where `flock` is reliable; it may be unreliable on some NFS/SMB mounts.
5. **Backups and restore**
   - Back up the Markdown tree (git is ideal), token and any operational logs you need. Excluding `_meta/index.db` is
     safe; excluding `queries.jsonl`/`pruned.jsonl` loses gap/audit history, not documents.
   - Restore documents/token, run `kb-scout reindex --force` (or simply query) and `kb-scout doctor`; the disposable
     index never needs a backup. Test a restore into a temporary root before relying on it.
   - Deletions are operator actions via CLI/REST (no MCP delete tool) and are audited in `_meta/pruned.jsonl`.
     Retain and expire backups according to your own policy.
6. **Upgrades**
   - Back up Markdown/token; install the new wheel/release; restart the service. Follow `CHANGELOG.md` and
     `docs/versioning.md`; index schema changes rebuild automatically.
   - Run a post-upgrade smoke: `kb-scout --version`, `kb-scout doctor`, one search/show, `/health` and `/overview`,
     and (if used) a real MCP client `tools/list` + `kb_search` + `kb_show`.
7. **Capacity/limits**
   - Zero runtime dependencies; FTS5 search is fast at thousands of docs. Known synchronous/lazy trade-offs: 30s
     external-change interval, full rebuild fallback after corrupt/schema changes, list/stats served from index when
     present. Large write bursts still do signature scans; incremental updates are transactional.
   - The HTTP service is threaded; add a reverse proxy/rate limits if exposed beyond a small trusted group. Request
     bodies are capped at 2 MB; MCP responses have explicit pagination (`limit`/`offset`/`max_chars`).
   - Query/prune/feedback logs and the index are local state; rotate/back up as needed. `gaps` reads the active
     query log and its `.1` rotation, and its cache refreshes by both files' state plus a one-minute time bucket
     (so old queries age out).
   - Do not run multiple writers or multiple independent indexes against one tree unless you accept eventual/last
     writer wins; no user accounts/per-doc ACLs exist.

## Remedies for shared or high-scale deployments

- **Immediate external-edit visibility:** set `KB_REINDEX_INTERVAL=0` / `--reindex-interval 0` for the service, or
  call `kb-scout reindex` after bulk changes. The default is a 30-second lazy signature check.
- **Multiple users / per-document access control:** keep one `KB_ROOT` per user or team, front each service with an
  authenticated TLS reverse proxy (OIDC, SSO, mTLS), and route to the appropriate root/service. kb-scout
  intentionally has no accounts or per-document ACLs; add them at the gateway, not in the core.
- **Multiple writers:** designate one writer host and expose read-only replicas to other consumers; use ETag-
  conditional `kb_put`/`POST /put` (`If-Match`) for agent edits, and Git/backups for human changes. External editors
  and raw file writes cannot participate in the index lock.
- **Larger corpora:** 1.1.0 includes deferred snippet computation for the returned window, a bounded
  thread-safe SQLite read-connection pool and opt-in buffered query logging (`--query-log-buffer` /
  `KB_QUERY_LOG_BUFFER=1`; records flush at 100 entries, after 1 second, or on explicit `flush_queries()`).
  Default query logging remains synchronous for durability. Benchmark 10k–100k docs and concurrent agents
  before increasing limits; search candidates remain capped at 200 for ranking/meta correctness.

## Timely verification

```bash
kb-scout --root ~/kb doctor
kb-scout --root ~/kb stats
kb-scout --root ~/kb search "dns resolver" --json
curl -s localhost:8117/health
curl -s localhost:8117/overview | python3 -m json.tool >/dev/null
# A harness: initialize/tools/list, then kb_search + kb_show + kb_gaps
```

For failure playbooks, see `docs/operations.md`, `docs/deployment.md`, `SECURITY.md` and `CHANGELOG.md`.

Automated/post-deploy preflight:

```bash
python3 deploy/verify_deployment.py --base-url http://127.0.0.1:8117 \
  --expect-write-lock /var/lib/kb-scout/index.db.write.lock
# Browser/CSP gate (Node >= 22 + Chromium); CI runs this against a 3-doc fixture.
KB_URL=http://127.0.0.1:8117/ EXPECT_DOCS=389 EXPECT_QUERY=kb-scout \
  BROWSER_OUT=tests/browser/out node tests/browser/dashboard_csp_check.mjs
```

For multiple writer hosts, use `deploy/lock_probe.py` to prove the shared lock path excludes across hosts before
trusting it, and add `--expect-write-lock <shared path>` to each host's preflight.
