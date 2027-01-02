# Holidarr

Dockerized Python utility that checks live Plex collections and removes **undownloaded** (`hasFile: false`) movies from Radarr for any seasonal collection no longer present in Plex.

Built for [Kometa](https://kometa.wiki/) seasonal collections: when a holiday collection rotates out of Plex, movies that already downloaded stay untouched, while still-missing movies tagged for that season are removed from Radarr so they stop cluttering your wanted queue and can be re-added next season.

## How It Works

1. Queries Plex for live collections in the configured movie library (`library_name`).
2. If Plex returns `0` collections and `abort_on_empty_plex_collections: true` (default), aborts safely without modifying Radarr.
3. Compares configured `Radarr tag -> Plex collection title` mappings against live Plex collections (case-insensitive).
4. Finds Radarr movies where:
   - `hasFile` is strictly `false`
   - The movie has at least one tag belonging to a seasonal collection **not** present in Plex
   - The movie does **not** also carry a tag for a seasonal collection that **is** currently active in Plex
   - If Seerr is configured, the movie's TMDB ID does **not** have a non-declined movie request in Seerr
5. In `dry_run: true` mode (default), logs all matching candidates without modifying Radarr. Otherwise removes each movie via Radarr v3 `DELETE /api/v3/movie/{id}` with `deleteFiles=false` and `addImportExclusion=false` by default.

## Configuration

Copy [`config.example.yml`](config.example.yml) to `./config/config.yml` (default path inside Docker is `/config/config.yml`, overridable via `CONFIG_PATH` or `--config`).

### Options Reference

| Section / Key | Default | Env Fallback / Override | Description |
| --- | --- | --- | --- |
| `plex.url` | *(required)* | `PLEX_URL` (fallback) | Base Plex server URL (e.g. `http://plex:32400`) |
| `plex.token` | *(required)* | `PLEX_TOKEN` (fallback) | Plex authentication token (sent via `X-Plex-Token` header) |
| `plex.library_name` | `"Movies"` | `PLEX_LIBRARY_NAME` (fallback) | Plex library title to resolve dynamically via `/library/sections` |
| `radarr.url` | *(required)* | `RADARR_URL` (fallback) | Base Radarr URL (e.g. `http://radarr:7878`) |
| `radarr.api_key` | *(required)* | `RADARR_API_KEY` (fallback) | Radarr API key (sent via `X-Api-Key` header) |
| `seerr.url` | *(optional)* | `SEERR_URL` (fallback) | Base Seerr (Overseerr/Jellyseerr) URL (e.g. `http://seerr:5055`) |
| `seerr.api_key` | *(optional)* | `SEERR_API_KEY` (fallback) | Seerr API key (sent via `X-Api-Key` header); skips movies with non-declined requests |
| `collections` | Built-in Kometa defaults | — | Mapping of Radarr tag -> Plex collection title (dict or list of `{tag, collection}`) |
| `settings.dry_run` | `true` | `DRY_RUN` (override) | Preview deletions without calling Radarr `DELETE` |
| `settings.run_once` | `true` | `RUN_ONCE` (override) | Run a single pass and exit; set `false` for scheduled loop |
| `settings.interval_hours` | `24` | — | Sleep duration between runs when `run_once: false` and `cron` is unset |
| `settings.cron` | `null` | `CRON` (override) | Optional 5-field cron expression (or `@hourly`, `@daily`, `@weekly`, `@monthly`, `@yearly`) used when `run_once: false`; overrides `interval_hours` and uses container local time (`TZ`) |
| `settings.delete_files` | `false` | — | Value sent to Radarr `deleteFiles` query parameter |
| `settings.add_exclusion` | `false` | — | Value sent to Radarr `addImportExclusion` query parameter |
| `settings.timeout_seconds` | `30` | — | HTTP timeout in seconds for Plex and Radarr requests |
| `settings.abort_on_empty_plex_collections` | `true` | — | Abort without deleting if Plex returns 0 collections |
| `settings.log_file` | `"/config/logs/holidarr.log"` | `LOG_FILE` (override) | Rotating log file path (written in addition to stdout; parent dirs created automatically; set `""` or `null` to disable) |
| `settings.log_max_bytes` | `5242880` | — | Max bytes per log file before rotating (5 MiB) |
| `settings.log_backup_count` | `3` | — | Number of rotated backup log files to keep |
| `webhook.enabled` | `false` | `WEBHOOK_ENABLED` (override) | Listen for Kometa `webhooks.run_end` HTTP POST triggers |
| `webhook.host` | `"0.0.0.0"` | `WEBHOOK_HOST` (override) | Bind address for webhook server |
| `webhook.port` | `9789` | `WEBHOOK_PORT` (override) | Bind port for webhook server |
| `webhook.path` | `"/webhook"` | — | URL path accepting `POST` triggers (`GET /health` always returns `200`) |
| `webhook.secret` | `null` | `WEBHOOK_SECRET` (fallback) | Optional shared secret (`X-Webhook-Secret` header or `?token=` query param) |
| `webhook.run_on_start` | `false` | — | Trigger one cleanup pass on webhook server startup |

Optional `LOG_LEVEL` environment variable sets log verbosity (`INFO` by default).

### Default Kometa Seasonal Mappings

Used automatically whenever `collections` is omitted, `null`, or empty (`{}` / `[]`). Covers all 19 collections from Kometa's [`defaults/movie/seasonal.yml`](https://github.com/Kometa-Team/Kometa/blob/master/defaults/movie/seasonal.yml):

| Kometa Key | Radarr Tag | Plex Collection Title |
| --- | --- | --- |
| `years` | `seasonal-newyears` | `New Year's Day Movies` |
| `valentine` | `seasonal-valentine` | `Valentine's Day Movies` |
| `patrick` | `seasonal-patrick` | `St. Patrick's Day Movies` |
| `easter` | `seasonal-easter` | `Easter Movies` |
| `mother` | `seasonal-mother` | `Mother's Day Movies` |
| `memorial` | `seasonal-memorial` | `Memorial Day Movies` |
| `father` | `seasonal-father` | `Father's Day Movies` |
| `independence` | `seasonal-independence` | `Independence Day Movies` |
| `labor` | `seasonal-labor` | `Labor Day Movies` |
| `halloween` | `seasonal-halloween` | `Halloween Movies` |
| `veteran` | `seasonal-veteran` | `Veteran's Day Movies` |
| `thanksgiving` | `seasonal-thanksgiving` | `Thanksgiving Movies` |
| `christmas` | `seasonal-christmas` | `Christmas Movies` |
| `aapi` | `seasonal-aapi` | `Asian American & Pacific Islander Heritage Month Movies` |
| `disabilities` | `seasonal-disabilities` | `Day of Persons with Disabilities Movies` |
| `black_history` | `seasonal-black-history` | `Black History Month Movies` |
| `lgbtq` | `seasonal-lgbtq` | `LGBTQ+ Pride Month Movies` |
| `latinx` | `seasonal-latinx` | `Latinx Heritage Month Movies` |
| `women` | `seasonal-women` | `Women's History Month Movies` |

Custom mappings support both formats:

```yaml
# Simple mapping
collections:
  seasonal-christmas: Christmas Movies
  seasonal-halloween: Halloween Movies
```

```yaml
# List of objects
collections:
  - tag: seasonal-christmas
    collection: Christmas Movies
  - tag: seasonal-halloween
    collection: Halloween Movies
```

## Docker Usage

### One-Shot Run (Cron / Manual)

```bash
mkdir -p config
cp config.example.yml config/config.yml
# Edit config/config.yml (or pass URLs, library name, and tokens via env vars)

# Dry run first
docker run --rm \
  -v "$(pwd)/config:/config" \
  -e PLEX_TOKEN="your-plex-token" \
  -e RADARR_API_KEY="your-radarr-api-key" \
  -e DRY_RUN=true \
  ghcr.io/connection-refused/holidarr:latest

# Live cleanup once verified
docker run --rm \
  -v "$(pwd)/config:/config" \
  -e PLEX_TOKEN="your-plex-token" \
  -e RADARR_API_KEY="your-radarr-api-key" \
  -e DRY_RUN=false \
  ghcr.io/connection-refused/holidarr:latest
```

### Scheduled Container (Docker Compose)

The included [`docker-compose.yml`](docker-compose.yml) runs in scheduled mode (`RUN_ONCE=false`), while `dry_run` defaults to `true` via `config.example.yml` and application defaults:

```bash
mkdir -p config
cp config.example.yml config/config.yml
docker compose up -d
docker compose logs -f
```

Once the dry-run output matches what you expect, set `settings.dry_run: false` in `config/config.yml` (or uncomment `DRY_RUN=false` in `docker-compose.yml`) and recreate the container.

To run on a cron schedule instead of `interval_hours`, set `settings.cron` in `config.yml` (for example `cron: "0 4 * * *"`) or pass `CRON="0 4 * * *"` as an environment variable with `RUN_ONCE=false`. Set `TZ` (for example `TZ=America/New_York`) to control the schedule's timezone.

### Webhook Mode (Kometa `run_end`)

Enable `webhook.enabled: true` (or set `WEBHOOK_ENABLED=true`) so Kometa triggers cleanup right after each run completes:

```yaml
# Kometa config.yml
webhooks:
  run_end: http://holidarr:9789/webhook
```

If you set `webhook.secret` (or `WEBHOOK_SECRET`), include `?token=<secret>` in the Kometa URL or send it in the `X-Webhook-Secret` header:

```yaml
# Kometa config.yml (with secret)
webhooks:
  run_end: http://holidarr:9789/webhook?token=your-secret
```

- `GET /health` returns `200 {"status": "ok"}` for container health checks.
- `POST /webhook` returns `202 {"status": "accepted"}` immediately and runs cleanup on a background thread (returning `202 {"status": "already_running"}` if a pass is already active).
- If a JSON body includes an `"event"` field other than `"run_end"` (for example `"run_start"` or `"error"`), it returns `200 {"status": "ignored"}` without triggering cleanup.

## Safety Behavior

- **Downloaded movies are never targeted**: only movies where Radarr reports `hasFile: false` are considered, and `deleteFiles=false` is sent by default.
- **Re-addable next season**: `addImportExclusion=false` is sent by default (`settings.add_exclusion: false`).
- **Multi-season overlap protection**: if an undownloaded movie has tags for both an inactive seasonal collection and a currently active Plex seasonal collection, it is kept.
- **Seerr request protection**: when `seerr.url` and `seerr.api_key` (or `SEERR_URL` / `SEERR_API_KEY`) are configured, any undownloaded movie whose TMDB ID has a non-declined request in Seerr is skipped. If Seerr cannot be queried, the cleanup cycle aborts safely without deleting anything.
- **Empty Plex guard**: if Plex returns `0` collections, cleanup aborts without touching Radarr (exit code `0` with a warning) unless `abort_on_empty_plex_collections: false`.
- **Credential redaction**: Plex tokens and Radarr API keys are sent only via HTTP headers (`X-Plex-Token`, `X-Api-Key`), masked from dataclass `repr`, and redacted from log output and error messages.
- **Error handling**: per-movie delete failures are logged without stopping the remaining candidates. In `run_once` mode, fatal config/API errors or any deletion failure exit with status code `1`.

## Local Development

```bash
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt -r requirements-dev.txt
pytest -v
```
