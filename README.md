# scrobbledb

[![QA](https://github.com/crossjam/scrobbledb/actions/workflows/qa.yml/badge.svg)](https://github.com/crossjam/scrobbledb/actions/workflows/qa.yml)

**Keep a local, queryable copy of your Last.fm listening history.**

A scrobble is a record of a track you played. scrobbledb downloads those records into SQLite so you can search your library, see what you listened to over time, and export your data. Use the CLI, the terminal browser, or the optional read-only Datasette web UI and MCP endpoint.

Libre.fm support is entirely feasible, but it hasn’t been prioritized to date; the current setup guide focuses on Last.fm.

## Quick start

Requires Python 3.13 or later and [uv](https://github.com/astral-sh/uv). CI tests Python 3.13, 3.14, and 3.15.

```bash
git clone https://github.com/crossjam/scrobbledb.git
cd scrobbledb
uv sync
```

1. Get an API key and shared secret from your [Last.fm API account](https://www.last.fm/api/account/create), then run `uv run scrobbledb auth`. Keep the generated `auth.json` private.
2. Run `uv run scrobbledb config init` to initialize the local database and search index.
3. Run `uv run scrobbledb ingest` to download your history. The first fetch can take several minutes. Later runs start from the newest stored play unless you specify a start date.

```bash
uv run scrobbledb plays list --limit 20
uv run scrobbledb search "pink floyd"
uv run scrobbledb artists top --since "30 days ago"
uv run scrobbledb stats overview
uv run scrobbledb browse
```

## Keep your history in sync

Use `ingest` for routine updates. Pass `--no-cache` to bypass cached responses. If Last.fm receives late scrobbles or you edit your history there, use `reconcile` to compare a specific time window. Preview first: a normal reconciliation can remove local plays that aren’t in the Last.fm snapshot, including duplicate rows. Use `--add-only` if you want to fill gaps without removing anything.

```bash
uv run scrobbledb reconcile \
  --since-date '2026-11-01T00:00:00-04:00' \
  --until-date '2026-12-01T00:00:00-05:00' \
  --dry-run
```

Reconciliation includes the start and excludes the end. Explicit offsets let you match calendar dates across daylight-saving changes. Successful, complete syncs record their UTC start and completion times and play-row changes in `sync_runs`. A completed sync may have added or removed nothing.

See the [operations runbook](docs/operations.md) for scheduled syncs, logs, and recovering late scrobbles.

## Browse on the web or connect an MCP client

```bash
uv sync --extra serve
uv run scrobbledb serve
```

Open `http://127.0.0.1:8001/` for the read-only Datasette UI. The MCP endpoint is `http://127.0.0.1:8001/-/mcp`. The `latest_sync` tool reports the most recent recorded sync and whether it added or removed plays—not when the last track was played. See the [MCP guide](docs/mcp.md) for client setup and tool examples, and the [serve guide](docs/commands/serve.md) for server options. The server has no built-in authentication; keep it local unless you have secured access.

### This Day in My Scrobbles

Compare today's scrobble count with the same calendar date from one, five, and ten years ago. The FastAPI-powered SPA includes a four-date count chart and listening summaries:

```bash
uv sync --extra this-day
uv run scrobbledb this-day
```

Open the printed local address. The page uses your browser's timezone for calendar-day boundaries and listening-hour summaries. The server is read-only, has no authentication, and binds to localhost by default. See the [This Day command guide](docs/commands/this-day.md) for options.

## Export your data

```bash
uv run scrobbledb export plays --format csv --output plays.csv
uv run scrobbledb export plays --format jsonl --output plays.jsonl
```

Use `scrobbledb import` to bring in JSONL, CSV, or TSV. For custom analysis, `scrobbledb sql` lets you query the local database directly.

## Command reference

| Command | What it does |
| --- | --- |
| [`auth`](docs/commands/auth.md) | Save Last.fm credentials |
| [`config`](docs/commands/config.md) | Initialize the database, show paths, or reset local data |
| [`ingest`](docs/commands/ingest.md) | Fetch listening history |
| [`reconcile`](docs/commands/reconcile.md) | Compare a time window against Last.fm and apply differences |
| [`import`](docs/commands/import.md) / [`export`](docs/commands/export.md) | Move data between SQLite and files |
| [`index`](docs/commands/index.md) | Rebuild or verify search, or create analytics indexes |
| [`plays`](docs/commands/plays.md) | List and filter play history |
| [`artists`](docs/commands/artists.md), [`albums`](docs/commands/albums.md), [`tracks`](docs/commands/tracks.md) | Look up and rank library entries |
| [`stats`](docs/commands/stats.md) | Show totals and listening trends |
| [`search`](docs/commands/search.md) / [`browse`](docs/commands/browse.md) | Search the library or open the terminal UI |
| [`serve`](docs/commands/serve.md) | Start the read-only web UI and MCP server |
| [`this-day`](docs/commands/this-day.md) | Compare today's listening with the same date 1, 5, and 10 years ago |
| [`sql`](docs/commands/sql.md) | Inspect and query SQLite |
| [`about`](docs/commands/about.md) / [`version`](docs/commands/version.md) | Show project or version information |

See the [CLI overview](docs/cli.md) for the complete reference.

## Local files and schema

Run `uv run scrobbledb config location` to find `scrobbledb.db` and `auth.json`. On Linux the default data directory is `~/.local/share/dev.pirateninja.scrobbledb/`; macOS uses `~/Library/Application Support/dev.pirateninja.scrobbledb/`. Windows is not currently supported.

To ingest into a different database, pass its path to `ingest` as a positional argument:

```bash
uv run scrobbledb ingest /path/to/custom.db --auth /path/to/auth.json
```

SQLite stores `artists`, `albums`, `tracks`, and timestamped `plays`, with an FTS5 search index (`tracks_fts`) and the operational `sync_runs` table. To inspect the schema, run `uv run scrobbledb sql schema`.

## Development and contributing

```bash
uv run poe test
uv run poe qa
```

See [AGENTS.md](AGENTS.md) for development conventions. This project is primarily “auditionware”: a place to show my work and learn. Issues and pull requests are welcome, though responses may take time. For major changes, please open an issue first.

Significant portions were developed with agentic coding tools, including Claude Code, GitHub Copilot, OpenAI Codex, and Gemini CLI, as part of learning how to work with them.

## Credits and license

scrobbledb is maintained by Brian M. Dennis and licensed under [Apache 2.0](LICENSE). It builds on Jacob Kaplan-Moss’s [lastfm-to-sqlite](https://github.com/jacobian/lastfm-to-sqlite), originally under the [WTFPL](https://www.wtfpl.net).
