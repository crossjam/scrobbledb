# This Day in Scrobbles

The FastAPI-powered single-page app is served by `scrobbledb serve` at `/this-day/` on the same host and port as Datasette and MCP. No second server or port is needed.

```bash
uv sync --extra serve
uv run scrobbledb serve
```

Open `http://127.0.0.1:8001/this-day/`, or append `/this-day/` to the URL of your existing Datasette instance. The page charts scrobble counts for today and the same calendar date one, five, and ten years ago. It also summarizes unique artists, albums, and tracks, top artists and tracks, and listening by hour.

The selected date defaults to today in the browser's timezone. Choose another calendar date to explore its anniversaries; leap days fall back to February 28 in non-leap years. Today's count is marked as in progress. The endpoint uses the browser's IANA timezone for local-day boundaries, including daylight-saving changes.

Choose **Explore scrobbles** on any comparison card to see that date's plays in chronological order. The detail view groups them into listening sessions; change the inactivity gap to split or combine sessions.

Consecutive plays with the same mix/set album wording are grouped and named. Sessions are also marked as possible candidates when a long run has many different artists and albums with short gaps. These are review hints, not definitive identification: scrobbledb does not store track duration, source/device, or a mix identifier.

The app uses the same read-only database and listener as Datasette; the route does not start another service or change ports. It has no separate authentication, so keep `serve` local or behind an authenticated proxy.

See the [serve guide](commands/serve.md) for installation, the MCP endpoint, and server security.
