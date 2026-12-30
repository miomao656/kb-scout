<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg">
    <img src="assets/logo.svg" alt="kb-scout" width="140">
  </picture>
</p>

# kb-scout

**A zero-dependency markdown knowledge base for agent harnesses** — SQLite FTS5 search over a folder of markdown
files, exposed as an MCP server (stdio + HTTP), a CLI, a REST API and a dashboard.

*Previously `kb-mcp`; renamed to avoid a PyPI name collision. The package/import name is now `kb-scout` /
`kb_scout`.*

Markdown is the source of truth. The index is disposable. No database server, no embeddings, no background daemon,
no Python dependencies.

```bash
./install.sh                              # one command: uv → pipx → pip --user
kb-scout --root ~/kb serve --port 8117      # MCP + REST + dashboard
```

[![ci](https://github.com/miomao656/kb-scout/actions/workflows/ci.yml/badge.svg)](https://github.com/miomao656/kb-scout/actions/workflows/ci.yml)

## What you get

- **Ranked search** — FTS5 BM25 (`title ×10, tags ×5, hosts ×3, body ×1`) + recency boost, diacritic folding,
  tag/domain filters.
- **MCP tools** — `kb_search`, `kb_show`, `kb_list`, `kb_gaps`, `kb_stats`, `kb_put` over stdio or `POST /mcp`.
- **Docs as MCP resources** — `kb://doc/{id}` resource template/read support in addition to tools.
- **Tool schemas** — `outputSchema` and `structuredContent` for all tools; `kb_put` dry-run validation.
- **Harness-friendly MCP** — `initialize`/`server/discover` instructions, real `isError` failures, structured
  content, tool annotations, paged search/show/list results, and explicit AND/OR relaxation.
- **Modern MCP** — dual-era support: `server/discover` and stateless `2026-07-28` requests, plus legacy
  `initialize` clients (`2025-06-18`, `2025-03-26`, `2024-11-05`).
- **Curated by evidence** — every query is logged; `kb_gaps` shows the queries that found nothing (your docs backlog).
- **Drop-in for simple clients** — `GET /docs` raw export, token-gated `POST /feedback`, and legacy-compatible
  fields on `/search`, `/gaps`, `/doctor` and `/health`.
- **Safe by default** — reads only; reserved paths (`INDEX.md`, `_meta/`, `_sources/`, `.git/`) are never served,
  written or deleted as documents; writes need a token file, and every deletion is audited.
- **Safe concurrent writes** — atomic UTF-8 writes, optional SHA-256 ETags (`etag` / `If-Match`) serialized through
  the write/reindex path so stale concurrent updates get 409, an inter-process write lock for processes sharing the
  same index (or a configurable shared lock path for separate indexes), and a cross-process index lock. Markdown
  replaces also fsync the parent directory (best-effort).
- **Fast read APIs** — index-backed list/stats/count/frontmatter-id lookup, cached doctor/gaps/pruned,
  a dashboard `/overview` snapshot, HTTP/1.1 keep-alive, gzip and static ETag/304. HTTP requests carry a
  configurable socket timeout/body cap (defaults 30 s / 2 MB; flags or env), static security headers with a strict
  CSP (dashboard CSS/JS served from `/assets/dashboard.{css,js}`, no `unsafe-inline`) and `HEAD` support.
- **Incremental indexing** — edits/puts/deletes update changed docs transactionally using `docstat`
  instead of rebuilding the whole index; a full rebuild remains the explicit/fallback path.
- **Optional scale optimizations** — deferred snippet computation for the returned search window,
  a bounded thread-safe SQLite read-connection pool (safe across HTTP worker threads), and opt-in buffered query logging
  (`--query-log-buffer` / `KB_QUERY_LOG_BUFFER=1`).
- **Deployment checks** — `/stats.write_lock`, `deploy/verify_deployment.py` (health, strict CSP, asset and
  write-lock convention preflight), `deploy/lock_probe.py` (cross-host lock probe), and a CI `browser` job that
  runs the dashboard/CSP check in headless Chromium.
- **Fast** — ~0.08 s rebuild for 300 docs, single-digit-ms HTTP search, no dependencies.

## Install

```bash
./install.sh                     # CLI + library; add --systemd for a user service
./install.sh --print-mcp         # print the MCP JSON for your harness
./install.sh --uninstall
```

Or straight from the release / git:

```bash
uv tool install "git+https://github.com/miomao656/kb-scout"
python3 -m pip install --user https://github.com/miomao656/kb-scout/releases/download/v1.5.0/kb_scout-1.5.0-py3-none-any.whl
```

Python 3.10+, stdlib only.

## 60-second start

```bash
mkdir -p ~/kb/ops && cat > ~/kb/ops/gateway.md <<'MD'
---
id: gateway
title: Gateway configuration
tags: [net]
---

The gateway runs the DNS resolver on port 53.
MD

kb-scout --root ~/kb reindex
kb-scout --root ~/kb search "dns resolver"     # ranked hits + snippets
kb-scout --root ~/kb serve --port 8117         # MCP + REST + dashboard on :8117
```

## Connect an agent

| harness | config |
|---|---|
| DSH | `@deepseek-ai/dsh-mcp-client` entry, `command: kb-scout`, `args: ["--root", "/home/me/kb", "mcp"]` |
| pi | `pi mcp add kb -- kb-scout --root /home/me/kb mcp` |
| opencode | `opencode mcp add kb --global -- kb-scout --root /home/me/kb mcp` |
| generic | `{"mcpServers": {"kb": {"command": "kb-scout", "args": ["--root", "/home/me/kb", "mcp"]}}}` |
| HTTP-only | `{ "url": "http://127.0.0.1:8117/mcp" }` |

Tool names appear as `kb_search`/`kb_show` (or `mcp__kb__kb_search` in DSH).

`kb-scout harness dsh|pi|opencode|generic` prints a copy-paste MCP setup snippet for the selected harness.

## Why kb-scout?

`kb-scout` is for small, trustworthy, human-curated docs that agents need to find reliably on the machine that
owns them. It is a deliberate contrast to heavier memory and RAG products:

- **vs [Basic Memory](https://github.com/basicmachines-co/basic-memory):** no required model/embedding stack,
  no account or cloud, MIT instead of AGPL, deterministic results and one tiny service. Basic Memory is the
  better choice if you want automatic memory, a semantic knowledge graph, cloud sync/teams, or reranking.
- **vs [markdown-vault-mcp](https://github.com/pvliesdonk/markdown-vault-mcp):** no Python dependencies,
  no vector store or auth/heavy server setup; search and curation stay small. Choose markdown-vault-mcp for
  hybrid recall, link/citation analysis, rich writes, OIDC and Git-integrated vault workflows.
- **vs Khoj / RAGFlow / AnythingLLM:** no document ingestion pipeline, chat UI or model hosting; `kb-scout`
  is a narrow tool an agent calls, not a second brain you operate.

The distinctive loop is **queries your agents made that found nothing**: `kb_gaps` turns misses into a
documentation backlog. If you want a small, offline-capable, auditable KB for agents without a model in the
read path, this is the trade-off. If you need natural-language recall over a large corpus, choose a semantic
system instead.

## Docs

| doc | contents |
|---|---|
| [ONBOARDING.md](ONBOARDING.md) | five-minute paths: library, CLI, MCP server, systemd service + verify checklist |
| [docs/diagrams/onboarding.html](docs/diagrams/onboarding.html) | illustrated flow: install → index → use → wire a harness |
| [docs/architecture.md](docs/architecture.md) | data model, index lifecycle, ranking, concurrency, security |
| [docs/mcp.md](docs/mcp.md) | tools, JSON-RPC details, protocol negotiation, harness configs |
| [docs/deployment.md](docs/deployment.md) | systemd, exposure/auth, backups, upgrades, Docker |
| [docs/operations.md](docs/operations.md) | curation loop, deletion audit, performance, troubleshooting |
| [docs/production.md](docs/production.md) | production checklist: permissions, exposure, services, backups/upgrades, capacity |
| [docs/versioning.md](docs/versioning.md) | 1.x API compatibility, deprecation and release policy |
| [docs/REVIEW-2026-12-30.md](docs/REVIEW-2026-12-30.md) | service review: edge cases, fixed defects and remaining recommendations |
| [docs/CONSOLIDATION-2026-12-30.md](docs/CONSOLIDATION-2026-12-30.md) | consolidating a legacy REST KB onto kb-scout: compatibility, hardening and rollout |
| [docs/HARDENING-2026-12-30.md](docs/HARDENING-2026-12-30.md) | 1.3.0: inter-process write lock, strict CSP dashboard assets, directory fsync |
| [docs/CONFIG-2026-12-30.md](docs/CONFIG-2026-12-30.md) | 1.4.0: configurable HTTP limits, shared write-lock path, browser pass |
| [docs/CI-AND-DEPLOYMENT-2026-12-30.md](docs/CI-AND-DEPLOYMENT-2026-12-30.md) | 1.5.0: CI browser gate, deployment preflight, shared-lock convention |
| [USE-CASES.md](USE-CASES.md) | supported contract: 76 use cases → the test proving each |
| [CHANGELOG.md](CHANGELOG.md) | version history |
| [SECURITY.md](SECURITY.md) | threat model, reporting and exposure guidance |
| [CONTRIBUTING.md](CONTRIBUTING.md) | development, design rules and release checklist |

Writes (opt-in): create `<root>/_meta/token`, then `kb-scout put`/`POST /put` (REST requires `X-KB-Token`).
Pass `--etag` / `etag` / `If-Match` to make an update conditional on the current document version.
The dashboard is read-only until a token is entered. Bind to localhost or put it behind your own auth.

## Development

```bash
uv run --extra dev python -m pytest --cov=kb_scout --cov-branch  # 208 tests, 100 % statement / 100 % branch (gate 100 %)
uv run --extra dev python -m ruff check src tests
bash -n install.sh
```

The CI `browser` job additionally runs `deploy/verify_deployment.py` and
`node tests/browser/dashboard_csp_check.mjs` against a fixture server; see
[docs/CI-AND-DEPLOYMENT-2026-12-30.md](docs/CI-AND-DEPLOYMENT-2026-12-30.md) for local invocations.

MIT licensed.
