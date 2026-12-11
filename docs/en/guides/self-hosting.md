<!-- lang-switch -->
**English** · [简体中文](../../zh/guides/self-hosting.md)

# Self-Hosting Handbook (Docker)

> Deploy, configure, upgrade, and back up DramaClaw CE with Docker.

CE ships three containers: `api` + `newapi` (the bundled DramaClaw gateway, idle until you switch to Custom or Local + Official Hybrid mode) + `web`, with **no PostgreSQL / no Redis / no Celery** (`ST_EDITION=ce`; tasks run inline within the process). Models go through the official DramaClaw gateway by default.

Two compose files ship in the repo: `docker-compose.yml` builds all three services from source (the default entry point — `docker compose up -d --build`), and `docker-compose.release.yml` only pulls published images (`docker compose -f docker-compose.release.yml up -d`). `docker-compose.yml` extends `docker-compose.release.yml` for the shared runtime definition (env / ports / volumes / healthchecks), adding local builds, local image names and source-runtime overrides.

## 1. Prerequisites

- Docker + `docker compose`.
- Docker Compose ≥ 2.24 (`docker compose version`).
- Resources: ≥ 2 vCPU / 4GB recommended (excluding model inference, which runs through an external gateway).
- A DC key (the default official gateway is RelayClaw, see <https://relayclaw.cdnfg.com>), or your own OpenAI-compatible gateway.

## 2. Get the compose file and configuration

```bash
git clone https://github.com/dramaclaw/dramaclaw.git
git clone https://github.com/dramaclaw/dramaclaw-gateway.git   # only for the source build; image mode does not need it
cd dramaclaw
cp .env.example .env
```

Choose one of the two files; configure the release versions in `.env` as shown below:

| File | Mode | Command |
|---|---|---|
| `docker-compose.yml` | Source build (default) — builds `api` and `web` from this checkout and the bundled gateway from `../dramaclaw-gateway` (override with `DRAMACLAW_GATEWAY_SRC`, a path or a git URL) | `docker compose up -d --build` |
| `docker-compose.release.yml` | Image only — pulls published images, never builds | `docker compose -f docker-compose.release.yml up -d` |

Key points shared by both (defined once in `docker-compose.release.yml`, reused by `docker-compose.yml` via `extends`):

| Item | Value | Notes |
|---|---|---|
| Services | `api` + `newapi` + `web` | No PG/Redis; `newapi` is the bundled gateway |
| Images (release) | `${DRAMACLAW_IMAGE_PREFIX:-claymorelab}/...` | Pulled from Docker Hub; set `DRAMACLAW_IMAGE_PREFIX` in `.env` to use the ACR mirror (pinned tags only) |
| Versions (release) | `DRAMACLAW_VERSION` (api/web), `DRAMACLAW_GATEWAY_VERSION` | For this release, explicitly set `2.2.0` / `v1.0.0-rc.24-dramaclaw.5` in `.env` |
| Agent backend | `DRAMACLAW_CHAT_BACKEND` | Both source and release Compose default to `codex` |
| Port | `8780:8780` | REST API |
| Gateway admin port | `${ST_NEWAPI_BIND:-127.0.0.1}:${ST_NEWAPI_PORT:-3000}:3000` | Bound to `127.0.0.1` by default; set `ST_NEWAPI_BIND=0.0.0.0` in `.env` to widen it |
| Enforced environment | `ST_EDITION=ce`, control-plane/Redis/Celery cleared | CE mode cannot be downgraded |
| Data volume | `ce-data:/data` (output at `/data/output`) | Persists project databases, settings, and generated media |

## 3. Configure `.env`

> ⚠️ **Secret-type defaults (such as `PROMPT_EXPORT_PASSWORD=change_me`) must be changed.** For the model gateway, see [Model Configuration](#model-configuration).

Groups (each item is commented inline in `.env.example`): local NewAPI provisioner, reference-media OSS relay (OSS_RELAY_*), Cognee knowledge graph, text/image/video/audio models, image and video base parameters, UI, and output directories. Channel selection, gateway address, and token are saved from the web UI to `settings.db`.

### Release versions and Agent backend

For the **v2.2.0 published images**, add or update these entries in `.env`:

```dotenv
DRAMACLAW_VERSION=2.2.0
DRAMACLAW_GATEWAY_VERSION=v1.0.0-rc.24-dramaclaw.5
```

These are also the current release Compose defaults. Explicit pins make the selected
version clear. Check the resolved images without starting anything:

```bash
docker compose -f docker-compose.release.yml config --images
```

Both release and source Compose select the bundled credential-safe Codex 0.162.0 runtime
at v2.2.0 by default. An explicit `DRAMACLAW_CHAT_BACKEND` value in your shell or `.env`
overrides the Compose default; use `codex` if an older configuration selects another backend.
Agent backend selection
does not select your Official/Custom/Hybrid model gateway mode; configure that in the UI.

Source builds use the local checkout's Dockerfile and code. Setting `DRAMACLAW_VERSION`
does not upgrade a source build or change its Codex pin; pull the desired code and rebuild.

### Running the Codex App Server in a separate container

Use the same application image and UID for the API and the App Server. On a private
network, run `python -m novelvideo.chat.codex_app_server_launcher` in the App Server
container. Give the launcher its own environment. The API supplies model credentials
and tool authorization for each turn, so keep platform keys, storage credentials and
database connection strings out of the launcher environment.

| Set on | Environment variable | Purpose |
| --- | --- | --- |
| API | `DRAMACLAW_CODEX_APP_SERVER_URL` | Private WebSocket address, for example `ws://codex:8791`. |
| API | `DRAMACLAW_CODEX_TOOL_API_URL` | API address reachable from the Codex tool container, for example `http://api:8780`. |
| App Server | `DRAMACLAW_CODEX_APP_SERVER_LISTEN` | Optional IP and port. Defaults to `0.0.0.0:8791`. |
| Both | `CODEX_BIN` | Absolute path of the bundled executable. Use the same path on both sides. |
| Both | `NOVELVIDEO_STATE_DIR`, `NOVELVIDEO_RUNTIME_DIR`, `NOVELVIDEO_OUTPUT_DIR` | Mount shared state, runtime and project output at matching absolute paths. The launcher reads active turn records from state, and CE obtains the Agent gateway and model from the shared settings database. |
| Both | `DRAMACLAW_CODEX_APP_SERVER_TOKEN_FILE` | Optional path to the shared capability-token file. Defaults to `codex/control/ws-token` under the runtime directory. The launcher creates the file with mode `0600`. |
| Both | `DRAMACLAW_CODEX_HOME`, `DRAMACLAW_CODEX_MODEL_CATALOG_FILE`, `CODEX_REASONING_EFFORT` | If you override the image defaults, use the same values on both sides so their configuration signatures match. |

When `DRAMACLAW_CODEX_TOOL_API_URL` is unset or blank, Codex tools fall back to `DRAMACLAW_API_URL` or the usual API default.
Keep a non-loopback plain-HTTP container address out of `DRAMACLAW_API_URL` because remote MCP refuses bearer-key requests with that setting.

The API passes `DRAMACLAW_AGENT_TOKEN_FILE`, `DRAMACLAW_CANVAS_COMMAND_BRIDGE_DIR`
and `DRAMACLAW_SKILLS_DIR` to the tools that use them. These paths point into the
shared mounts. The API also supplies the project, canvas and turn identifiers.
Keep these values scoped to the turn.

For configuration reloads, the launcher drains active turns before restarting its
child process. Container shutdown follows a different path. The launcher forwards
`SIGTERM` immediately, so replacing the container can interrupt an active conversation.

### Model Configuration

Recommended and alternative options (see [Configuring Model Providers](../getting-started/configuring-models.md) for details):

- **A. DC official key (recommended)**: the default compose already uses the official gateway. After bringing the stack up, open `http://localhost:8080` → Settings → Model Configuration → Official Channel → paste your DC key and save to start using it, **no model mapping required**. Get a key at <https://relayclaw.cdnfg.com>.
- **B. Local NewAPI**: the bundled gateway is already running; open Settings → Model Configuration → Custom, click Initialize, then configure upstream channels and model mappings from the Local NewAPI page.

Local NewAPI must map DramaClaw's logical models to real upstream models. The reference-image feature needs `OSS_RELAY_AK/SK` (you can skip it for a text-only workflow).

## 4. Start / Stop

Source build:

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f api
docker compose down
```

Published images (after setting the versions above):

```bash
docker compose -f docker-compose.release.yml pull
docker compose -f docker-compose.release.yml up -d
docker compose -f docker-compose.release.yml ps
docker compose -f docker-compose.release.yml logs -f api
docker compose -f docker-compose.release.yml down
```

Both Docker modes serve the UI at `http://localhost:8080` and API at
`http://localhost:8780`. Source Docker is not hot-reloading: rebuild after code changes.
For Python/Vite development outside Docker (UI at `http://localhost:5173`), see the
[installation guide](../getting-started/installation.md).

## 5. Where the data lives / Backup, restore & migrate

- Project databases, settings, and generated media live in the named volume `ce-data` (`/data` inside the container); generated media is written to `/data/output`. Removing or rebuilding a container keeps this volume. Only an explicit `docker compose down -v` removes it.
- Back up the data volume:

```bash
docker run --rm -v dramaclaw-ce_ce-data:/data -v "$PWD":/backup alpine \
  tar czf /backup/ce-data-backup.tar.gz -C /data .
```

(The volume name is prefixed with the compose project name; run `docker volume ls` to confirm the actual name.)

- Restore, or move to a new machine — copy `ce-data-backup.tar.gz` to the target host, then unpack it back into the data volume (the `-v` mount creates the volume if it does not exist yet):

```bash
docker run --rm -v dramaclaw-ce_ce-data:/data -v "$PWD":/backup alpine \
  tar xzf /backup/ce-data-backup.tar.gz -C /data
```

Then bring the stack up as usual (`docker compose up -d`). The volume backup already includes generated media; back up `.env` separately.

- The `newapi-data` volume holds the bundled gateway's SQLite database (upstream channels, keys, tokens) and is not regenerable — back it up the same way:

```bash
docker run --rm -v dramaclaw-ce_newapi-data:/data -v "$PWD":/backup alpine \
  tar czf /backup/newapi-data.tgz -C /data .
```

Restore it the same way, into the target volume:

```bash
docker run --rm -v dramaclaw-ce_newapi-data:/data -v "$PWD":/backup alpine \
  tar xzf /backup/newapi-data.tgz -C /data
```

## 6. Upgrades

**Voice design costs.** If you used the old environment variables to control voice design costs, review your gateway's model access and budget before upgrading. After the upgrade, `VOICE_DESIGN_ENABLED=0` no longer disables voice design, and `VOICE_DESIGN_DAILY_LIMIT` and `VOICE_DESIGN_CHANNEL_DAILY_LIMIT` no longer limit calls. Generation can incur charges when the active catalog has an available voice design model and your gateway allows the request.

Source build (both checkouts):

```bash
git -C ../dramaclaw-gateway pull   # first time after upgrading from an older checkout: git clone https://github.com/dramaclaw/dramaclaw-gateway.git ../dramaclaw-gateway
git pull
docker compose up -d --build
```

`docker compose up -d --build` also rebuilds the bundled gateway from `../dramaclaw-gateway` (Go + bun, several minutes); `git pull` there too when you want a newer gateway. When only DramaClaw code changed, rebuild just the two local services: `docker compose up -d --build api web`; when only the gateway changed, `docker compose up -d --build newapi`.

Image mode:

```bash
# edit .env: DRAMACLAW_VERSION=2.2.0 (and DRAMACLAW_GATEWAY_VERSION if the release notes say so)
docker compose -f docker-compose.release.yml pull
docker compose -f docker-compose.release.yml up -d
```

Your `.env` is never touched by the upgrade. The `ce-data` and `newapi-data` volumes are reused.

Release preparation updates the API/Web defaults in `docker-compose.release.yml`
together with the application version before merging to main and creating the tag.
Publishing the GitHub Release then triggers image builds from that tag. An explicit
version in your `.env` still overrides these defaults; update it for each upgrade.

If an older release wrote media to `/app/output` inside the container, run the one-time migration **before** starting the new version (zip users: download `scripts/migrate_docker_output.py` from GitHub instead of `git pull`):

```bash
git pull
docker compose exec -T api python - < scripts/migrate_docker_output.py
docker compose up -d
```

On Windows PowerShell:

```powershell
git pull
Get-Content scripts/migrate_docker_output.py -Raw | docker compose exec -T api python -
docker compose up -d
```

The script copies only missing files, never overwrites or deletes the source, and backs up `projects.db` before updating project paths. Files that existed only in an already-removed container layer cannot be recovered from the data volume.

### Upgrading from a previous checkout

`docker-compose.selfhosted.yml` and `docker-compose.selfhosted.release.yml` have been removed. Use the two files above instead — service names and the `ce-data` / `newapi-data` volumes are unchanged, so existing data carries over as-is.

| Before | Now |
|---|---|
| `docker compose up -d --build` (official gateway, source build) | Same command, **after** `git clone https://github.com/dramaclaw/dramaclaw-gateway.git ../dramaclaw-gateway` (or `DRAMACLAW_GATEWAY_SRC=https://github.com/dramaclaw/dramaclaw-gateway.git#main` in `.env` to skip the clone); it now also builds the bundled gateway (host-only by default, idle until used). Without the clone the build stops with `unable to prepare context: path ".../dramaclaw-gateway" not found` |
| `docker compose -f docker-compose.release.yml up -d` | Same command; the gateway image is now `claymorelab/dramaclaw-gateway` |
| `docker compose -f docker-compose.selfhosted.yml up -d --build` | Clone the gateway as above, then `docker compose up -d --build`; the `newapi-data` volume is reused — back it up first (rc.21 → rc.24 only adds tables) |
| `docker compose -f docker-compose.selfhosted.release.yml up -d` | Use `docker compose -f docker-compose.release.yml up -d` instead; same as above |
| `.env`'s `NEWAPI_BASE_URL` / `NEWAPI_API_KEY` / `ST_*_PORT` / `INSTALL_WORLD` / `NEWAPI_PROVISIONER_ENABLED` | Unchanged, still effective |

## 7. Troubleshooting

| Symptom | What to check |
|---|---|
| Container won't start | `docker compose logs api`; usually the `.env` gateway address/key was not changed or is unreachable |
| Port 8780 already in use | Change the left-hand value of `ports` in compose, e.g. `8888:8780` |
| Port 3000 already in use (bundled gateway fails to start) | Set `ST_NEWAPI_PORT=<free port>` in `.env` and start the stack again. Note the gateway port is bound to `127.0.0.1` by default; `api` no longer waits on the gateway's health, so this does not block `api`. |
| Model call errors | Confirm the gateway is reachable and that the `*_MODEL` names exist in the gateway backend |

## Related

- [Quickstart](../getting-started/quickstart.md) ｜ [Configuring Model Providers](../getting-started/configuring-models.md)
