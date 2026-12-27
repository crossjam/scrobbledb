# This Day in My Scrobbles

The FastAPI-powered single-page app is served by `scrobbledb serve` at `/this-day/` on the same host and port as Datasette and MCP. No second server or port is needed.

```bash
uv sync --extra serve
uv run scrobbledb serve
```

Open `http://127.0.0.1:8001/this-day/`, or append `/this-day/` to the URL of your existing Datasette instance. The page charts scrobble counts for today and the same calendar date one, five, and ten years ago. It also summarizes unique artists, albums, and tracks, top artists and tracks, and listening by hour.

The selected date defaults to today in the browser's timezone. Choose another calendar date to explore its anniversaries; leap days fall back to February 28 in non-leap years. Today's count is marked as in progress. The endpoint uses the browser's IANA timezone for local-day boundaries, including daylight-saving changes.

The app uses the same read-only database and listener as Datasette; the route does not start another service or change ports. It has no separate authentication, so keep `serve` local or behind an authenticated proxy.

See the [serve guide](commands/serve.md) for installation, the MCP endpoint, and server security.
