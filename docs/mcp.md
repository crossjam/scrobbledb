# MCP guide

Use scrobbledb’s read-only MCP tools to explore the listening history in your
local SQLite database. Tools read the stored data; they don’t contact Last.fm
or run an ingest.

## Start the server and connect

From the scrobbledb checkout:

```bash
uv sync --extra serve
uv run scrobbledb serve
```

Use `http://127.0.0.1:8001/-/mcp` as the **Streamable HTTP** endpoint, not
the Datasette home page (`/`). If you started `serve` on a different host or
port, use that host or port. For a remote deployment, use the HTTPS address
provided by your proxy and keep the `/-/mcp` path.

For Claude Code:

```bash
claude mcp add --transport http scrobbledb http://127.0.0.1:8001/-/mcp
```

For a project-scoped Claude Code configuration, add this to `.mcp.json`
(merge the entry if the file already exists):

```json
{
  "mcpServers": {
    "scrobbledb": {
      "type": "http",
      "url": "http://127.0.0.1:8001/-/mcp"
    }
  }
}
```

Keep the listener on localhost unless you’ve secured remote access. The
default `scrobbledb serve` setup does not authenticate callers; anyone who
can reach it can read your listening history.

`serve` blocks Datasette’s regular SQL endpoint, but leaves MCP’s read-only
`execute_sql` tool available without application-level authentication. Limit
network access to the MCP endpoint to trusted clients.

## Tool reference

The examples in the last column show tool arguments as JSON objects. All
scrobbledb tools accept an optional `database` name; omit it for a normal
`scrobbledb serve` instance. The generic Datasette tools `get_database_schema`
and `execute_sql` require `database`; use `list_databases` to discover its name.

| Tool | What it returns | Example arguments |
| --- | --- | --- |
| `collection_overview` | Library totals and first and last scrobble times | `{}` |
| `latest_sync` | The most recent recorded ingest or reconciliation | `{}` |
| `recent_plays` | Newest plays first; filter by `artist`, `album`, `track`, or date range | `{"artist":"Radiohead","limit":5}` |
| `top_artists` | Artist rankings, optionally within a date range | `{"since":"30 days ago","limit":5}` |
| `top_albums` | Album rankings, optionally filtered by artist or date range | `{"since":"last month","limit":5}` |
| `top_tracks` | Track rankings, optionally filtered by artist or date range | `{"artist":"Radiohead","limit":5}` |
| `listening_rollup` | Play and distinct artist, album, and track counts by `day`, `month`, or `year`; defaults to `month` | `{"period":"day","since":"7 days ago"}` |
| `search_music` | Artist, album, and track matches with IDs for follow-up lookups | `{"query":"Radiohead","limit":5}` |
| `artist_details` | Play, album, and track counts for an artist | `{"name":"Radiohead"}` |
| `album_details` | Play and track counts for an album | `{"title":"Kid A","artist":"Radiohead"}` |
| `track_details` | Play count and first and last play times for a track | `{"title":"Everything in Its Right Place","album":"Kid A"}` |
| `list_databases` | Names of the databases available to the caller | `{}` |
| `get_database_schema` | SQL schema for the named database | `{"database":"scrobbledb"}` |
| `execute_sql` | Column names, rows, and truncation status for one read-only SQL statement | `{"database":"scrobbledb","sql":"SELECT COUNT(*) AS plays FROM plays"}` |

### Date ranges and list results

- Tools that offer `since` and `until` treat both bounds as **inclusive**.
  Omit a bound to leave that end unrestricted. A date-only `until` is
  midnight at the start of that date, not the end of the day.
- Relative expressions and timestamps without offsets use the **server’s**
  local time. Use explicit ISO 8601 offsets for calendar boundaries in your
  timezone. `listening_rollup` groups the results in **UTC**, even if you
  filter with offset-aware bounds.
- Lists return `items`, `count` (the number of items returned), and
  `truncated`. The server caps scrobbledb list results at 100 rows per list;
  this is not a pagination cursor. `search_music` returns a separate list
  result for each entity type. Narrow your filters if a result is truncated.
- Detail tools accept exact `artist_id`, `album_id`, or `track_id` values
  from search results. If a name is ambiguous, retry with an ID. An unknown
  entity returns `found: false`.

### Is the database up to date?

Call `latest_sync` with `{}` for UTC start and completion times, the operation
and requested window, and expected, fetched, added, removed, and unchanged
counts. `changed: false` means no play rows were added or removed, even if
metadata was refreshed. `found: false` means no complete sync has been
recorded yet; dry runs and incomplete ingests do not advance the timestamp.
For the last **listening event**, use `collection_overview.last_scrobble`
instead.

## Troubleshooting

- **Connection refused:** Start `scrobbledb serve` and confirm the host and
  port. For a remote server, `127.0.0.1` points to the client’s own machine.
- **404 or missing MCP endpoint:** Check the `/-/mcp` path and install the
  `serve` extra. Check startup output: it prints the MCP URL when available.
- **Missing session ID in a browser or bare HTTP request:** Use an MCP client
  configured for Streamable HTTP. A browser navigation is not an MCP session.
- **SQL time limit:** Narrow the date range or use a more specific filter.
- **New plays are missing:** Check `latest_sync` and run
  [`ingest`](commands/ingest.md) or preview a
  [`reconcile`](commands/reconcile.md) if the local copy needs updating.
