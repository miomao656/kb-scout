# Architecture

kb-scout is deliberately small: **markdown files are the source of truth, the SQLite index is disposable**, and every
consumer (stdio MCP, HTTP MCP, REST, CLI, dashboard) goes through the same `KB` object.

```
markdown tree (your docs, in git if you like)
        │  read + parse frontmatter
        ▼
   KB(root) ──► SQLite FTS5 index  <root>/_meta/index.db   (derived, safe to delete)
     │  │
     │  ├── query log  <root>/_meta/queries.jsonl(.1) → gaps()
     │  ├── delete audit <root>/_meta/pruned.jsonl    → pruned()
     │  └── feedback   <root>/_meta/feedback.jsonl    → legacy POST /feedback
     ▼
 tools (search/show/list/gaps/stats/put) ──► stdio MCP   (harness spawns it)
                                         └─► HTTP: POST /mcp + REST + dashboard
```

## Documents

- Any `*.md` under `KB_ROOT` is a document, except generated/hidden trees: `INDEX.md`, `_meta/`, `_sources/`,
  `.git/`, `__pycache__/`.
- Frontmatter is a small YAML subset: `id`, `title`, `updated`, `tags`, `keywords`, `hosts` (scalars or inline/block
  lists). `id` is what agents cite; it may differ from the filename and is resolved by relative path, filename/stem,
  an index `id → path` lookup, then a frontmatter scan. An index-served `id → path` hit is confirmed against the
  file's current frontmatter id before it is trusted, so external id edits cannot redirect `show`/`put`/`delete` to
  the wrong document during the lazy interval. List-valued `id`/`title`/`updated` fall back to the filename stem or
  an empty value instead of breaking indexing.
- The body is stored verbatim and indexed column-wise: `title ×10`, `tags ×5`, `hosts ×3`, `body ×1` (frontmatter
  `keywords` are indexed with tags). The tokenizer is `porter unicode61 remove_diacritics 2`, so
  `unslop`/`ümłaut` behave like their plain forms.

## Index lifecycle

1. `search`/`reindex` computes a signature over every document (`path:mtime_ns:size`) — cheap, no hashing of bodies.
2. If the signature differs from `meta.sig` (and the check interval, 30 s, has elapsed), the index is updated:
   a full build writes a **new index in a temp file and atomically `os.replace`s** it; when a usable index and
   `docstat` table exist, `force=False` instead updates only changed/new/removed documents in one SQLite
   transaction (`put`/`delete` use this path). Duplicate ids, unreadable/absent docstat, or errors fall back
   to the full rebuild.
3. With `force=False` an unchanged tree is a no-op; `--force` always does a full rebuild.
4. A corrupt index is treated as stale: it is rebuilt on the next search rather than raising. The disposable
   index is versioned (`INDEX_VERSION`) so older layouts are rebuilt safely.
5. After an index exists, `list`, `count`, `stats` and frontmatter-id `show` read SQLite `docmeta` (which stores
   tags/hosts JSON and per-file size) instead of reading every document; `/health` uses the index count. Fallback to
   `load()` covers a missing/corrupt/old index. `doctor`, `gaps` and `pruned` cache by source/log state.

There is no daemon and no filesystem watcher. Worst case a freshly written document appears in search after 30 s, or
immediately after an explicit `kb-scout reindex`.

## Ranking

BM25 (FTS5, weighted as above) plus a small recency boost:

```
adjusted = bm25 * (1 + 0.10 * exp(-age_days / 90))
```

Scores are exposed as `score` (higher = better). At least the first 200 matches (or `offset + limit`, if larger) are
read for boosts/ranking; snippets are computed only for the returned result window. If a query (or a filter) can
match more, a `count(*)` query supplies the exact `n`. Filters are applied in SQL, before the scan cap, so a rare tag
cannot be buried behind common ones.

## Concurrency and failure behaviour

- One `KB` instance per process; index rebuilds take an in-process lock plus a cross-process file lock (POSIX
  `flock` or Windows `msvcrt`; a unique temp index is used everywhere). Read-only SQLite connections are reused
  from a bounded pool (`PRAGMA query_only`) with cross-thread reuse enabled (one request checks out a connection at
  a time) and are invalidated on reindex; the HTTP server is threaded, so many agents can read concurrently.
- `put` and `delete` are serialized per `KB` instance and through the write lock (`<index>.write.lock` by default;
  configurable via `write_lock_file`/`--write-lock-file`/`KB_WRITE_LOCK_FILE`) across processes, covering lookup →
  ETag check → write → reindex. `put` writes UTF-8 through a temp file + fsync +
  `os.replace`, then fsyncs the parent directory (best-effort; ignored where unsupported); it can return the current
  `etag`, and accepts an optional `etag`/`If-Match` to reject a stale overwrite with 409. Omitting the etag keeps
  last-writer-wins. Writers using separate indexes over a shared Markdown tree can point at one shared write-lock
  path; otherwise designate one writer host.
- Query logging and deletion auditing are best-effort: an I/O error there never fails the request, and both files are
  rotated/appended line-wise. `gaps()` reads both the active query log and its `.1` rotation, so one rotation does
  not lose the tail of the gap window.
- Reads degrade quietly: an unreadable document is skipped, a corrupt index yields no hits, until the next successful
  rebuild. If any changed document cannot be read during an incremental update, the update falls back to a full
  rebuild (which skips unreadable docs) instead of recording a signature that could hide stale index rows.
- HTTP uses `HTTP/1.1` keep-alive, gzip for larger bodies, and ETag/304/Cache-Control for static dashboard/tool
  responses. A request-body framing error (bad length, malformed chunking, over the 2 MB cap) closes the connection
  after the 400/413 response, so unread bytes can never be parsed as another request. The dashboard calls
  `GET /overview` once instead of separately scanning through stats/health/list/gaps/doctor/pruned. Requests have a
  configurable socket timeout/body cap (`--request-timeout`/`--max-body`, env `KB_HTTP_TIMEOUT`/`KB_HTTP_MAX_BODY`,
  defaults 30 s/2 MB), responses carry `X-Content-Type-Options`, `Referrer-Policy`, `X-Frame-Options` and a
  strict CSP (`script-src 'self'; style-src 'self'` — dashboard CSS/JS are served from `/assets/dashboard.{css,js}`,
  no inline styles), and `HEAD` is supported on all `GET` routes.
- A full index rebuild invalidates idle pooled readers and replaces the index atomically; on Windows-style sharing
  violations a `PermissionError` from `os.replace()` is retried (5 × 50 ms) before the rebuild fails. The write
  lock serializes `put`/`delete`, and query-log rotation keeps the previous file readable through `gaps()`.
- `GET /docs` exposes the raw Markdown export for simple legacy clients; it applies the same reserved-path,
  symlink and unreadable-file guards as the rest of the read path. `POST /feedback` is optional and token-gated.

## Security model

- **Reads are open** (bind to `127.0.0.1` or a private interface; put auth in front if exposed).
- **Writes require a token file** `<root>/_meta/token` (`chmod 600`). Without it `KB.put`/`KB.delete` refuse.
- REST writes (`POST /put`, `POST /delete`) require `X-KB-Token`/`Bearer`; the `--token` server option is only a
  fallback for the MCP `kb_put` tool over HTTP.
- Writes cannot escape the root: ids are restricted to `[A-Za-z0-9][A-Za-z0-9._-]{0,127}` and resolved paths
  (including symlinks) must stay inside `KB_ROOT`. Reads skip symlinked `.md` files whose resolved target leaves
  `KB_ROOT`. Reserved paths (`INDEX.md`, `_meta/`, `_sources/`, `.git/`, `_raw/`, `__pycache__/`) are excluded from
  indexing and rejected by `show`/`put`/`delete`, including when addressed by relative path.
- `doctor` probes SQLite FTS5 availability and flags duplicate ids, unsafe ids and lines that look like secrets;
  deletion is audited to `_meta/pruned.jsonl`.
