# This Day in Scrobbles

The FastAPI-powered single-page app is served by `scrobbledb serve` at `/this-day/` on the same host and port as Datasette and MCP. No second server or port is needed.

```bash
uv sync --extra serve
uv run scrobbledb serve
```

Open `http://127.0.0.1:8001/this-day/`, or append `/this-day/` to the URL of your existing Datasette instance. The page charts scrobble counts for today and the same calendar date one, five, and ten years ago. It also summarizes unique artists, albums, and tracks, top artists and tracks, and listening by hour.

The selected date defaults to today in the browser's timezone, and that day's detail panel opens automatically. Use the previous/next day, month, and year buttons to move the selected date; month and year changes clamp to the last valid day when needed, and navigation cannot go beyond today. Leap-day comparisons fall back to February 28 in non-leap years. Today's count is marked as in progress. The endpoint uses the browser's IANA timezone for local-day boundaries, including daylight-saving changes.

Choose **Explore scrobbles** on any comparison card to see that date's plays in chronological order. The detail view groups them into listening sessions; change the inactivity gap to split or combine sessions. Long scrobble lists paginate inline, with at most 20 plays per page in each session.

Consecutive plays with the same album title are grouped into album runs. A run with at least three locally known tracks is marked as a possible complete album play when it includes every distinct track currently stored under that title. That local catalog may be incomplete and album titles can be ambiguous, so this is not a verified release tracklist. DJ/set wording is grouped and named separately. Multiple `ID`-style tracks, or one `ID` in a long, varied, fast album run, raise the cluster to a high-confidence DJ-mix/set clue; an isolated `ID` remains a clue, not a classification. These are still heuristics: scrobbledb does not store track duration, source/device, track order, or a mix identifier.

The app uses the same read-only database and listener as Datasette; the route does not start another service or change ports. It has no separate authentication, so keep `serve` local or behind an authenticated proxy.

When served through exe.dev, `GET /this-day/api/whoami` reports the caller's
proxy-provided `X-ExeDev-UserID` and optional `X-ExeDev-Email`. It returns
`401` when no exe.dev user ID is present; a direct localhost request normally
has no such header. The page displays the returned email and user ID in its
header. This reports identity only and does not configure permissions for
other Datasette routes. Trust these headers only when traffic reaches the app
through the exe.dev proxy.

For owner-only Datasette access behind exe.dev, set
`SCROBBLEDB_EXEDEV_USER_ID` to the exact user ID shown by whoami. The server
then maps the proxy identity to a Datasette actor and restricts instance,
database, table, stored-query, database-download, and SQL access to that ID.
Keep the value in the service environment rather than committing a personal
ID to the repository. If unset, the packaged Datasette defaults apply, so
keep the proxy private. The existing read-only safeguards still disable raw
`.db` downloads for this serving path; this setting does not enable them.

See the [serve guide](commands/serve.md) for installation, the MCP endpoint, and server security.
