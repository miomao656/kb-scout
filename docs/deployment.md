# Deployment

## One-command install

```sh
./install.sh                 # CLI only: uv → pipx → pip --user
./install.sh --systemd       # + systemd --user unit, serving 127.0.0.1:8117
./install.sh --uninstall
```

Environment: `KB_ROOT` (default `~/.kb`), `KB_BIND` (`127.0.0.1`), `KB_PORT` (`8117`), `KB_TOKEN` (optional MCP write
fallback), `KB_WRITE_LOCK_FILE` (shared cross-process write lock; default `<index>.write.lock`),
`KB_HTTP_MAX_BODY` (request body cap in bytes; default 2,000,000) and `KB_HTTP_TIMEOUT` (socket timeout seconds;
default 30). `serve` accepts matching `--write-lock-file` (global option), `--max-body` and `--request-timeout`
flags, which take precedence over environment values. The installer prints whether lingering is enabled —
`sudo loginctl enable-linger $(id -un)` keeps the service alive after logout.

## systemd (manual)

```ini
# ~/.config/systemd/user/kb-scout.service
[Unit]
Description=kb-scout
After=network-online.target

[Service]
Type=simple
Environment=KB_ROOT=%h/.kb
ExecStart=%h/.local/bin/kb-scout --root %h/.kb serve --bind 127.0.0.1 --port 8117 --quiet
Restart=on-failure

[Install]
WantedBy=default.target
```

`systemctl --user daemon-reload && systemctl --user enable --now kb-scout`, then
`curl -s localhost:8117/health`.

## Where to run it

- **On the machine that owns the documents** (simplest): stdio MCP for local harnesses, HTTP on localhost.
- **On an always-on box** (NAS/hub): point `KB_ROOT` at the mounted/git-synced docs directory and let all harnesses
  use `http://that-host:8117/mcp` or a local stdio spawn.
- **One writer per tree.** If two hosts mount the same directory with their own indexes, writes can race. Prefer one
  owner host and read-only replicas; alternatively point every writer's `--write-lock-file`/`KB_WRITE_LOCK_FILE` at
  one shared lock file on a filesystem where `flock`/`msvcrt` locking is reliable. External editors still bypass the
  lock.

## Exposure and auth

- Default bind is `127.0.0.1`. For LAN use, bind a private interface or put nginx/tailscale-serve in front and add
  auth there — kb-scout itself has no user accounts.
- To enable writes, create the token (`install -m600 /dev/null <root>/_meta/token`, then write the secret into it) or
  pass `--token`/`KB_TOKEN` (MCP fallback only).
- Read endpoints (`/search`, `/show`, `/list`, `/gaps`, `/stats`, …, dashboard) are unauthenticated by design; do not
  expose them to the internet as-is.

## Index and backups

`KB_ROOT` is the backup unit: markdown in git or your file backup. `<root>/_meta/index.db`, `queries.jsonl`,
`pruned.jsonl` are derived/local state — excluding them from backups is fine (the index rebuilds, the logs are
operational telemetry).

## Upgrades

```sh
git -C ~/projects/kb-scout pull && ./install.sh && systemctl --user restart kb-scout
kb-scout --version      # installed version
```

Configuration is filesystem-based, so an upgrade never migrates state: restart the service and the index rebuilds if
the document set changed.

## Docker (optional, no image published)

A single-file Python service with no dependencies also fits into a tiny image:

```dockerfile
FROM python:3.14-slim
RUN pip install --no-cache-dir git+https://github.com/miomao656/kb-scout
EXPOSE 8117
ENTRYPOINT ["kb-scout", "--root", "/kb", "serve", "--bind", "0.0.0.0", "--port", "8117", "--quiet"]
```

Mount the docs at `/kb`. The token file lives at `/kb/_meta/token` inside the mount.
