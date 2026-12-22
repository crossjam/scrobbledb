# `scrobbledb reconcile`

Compare a bounded play-history window with an uncached Last.fm snapshot. By default, missing plays are added and local-only or duplicate play rows are removed. Use `--add-only` for a non-destructive catch-up scan.

The start is inclusive and the end is exclusive, including when bounds have fractional seconds. Bounds without an explicit offset use the machine's local time.

## Usage

<!-- [[[cog
from click.testing import CliRunner
from scrobbledb.cli import cli
runner = CliRunner()
result = runner.invoke(cli, ["reconcile", "--help"], prog_name='scrobbledb')
cog.out("```\n" + result.output + "```")
]]] -->
```
Usage: scrobbledb reconcile [OPTIONS]

  Reconcile a time window against an uncached Last.fm snapshot.

  By default, adds plays missing from Last.fm and removes local-only plays and
  duplicate representations in the selected window. Use --add-only for safe
  catch-up scans that must never delete local history.

Options:
  -d, --database FILE  Database path (default: XDG data directory)
  -a, --auth FILE      Path to Last.fm auth data (default: XDG data directory).
  --since-date DATE    Inclusive start of the window (ISO 8601; offset-aware
                       values recommended).  [required]
  --until-date DATE    Exclusive end of the window (ISO 8601; offset-aware
                       values recommended).  [required]
  --add-only           Add missing scrobbles without removing local-only or
                       duplicate rows.
  --allow-empty        Permit pruning a non-empty local window when Last.fm
                       returns zero plays.
  --dry-run            Report the reconciliation plan without changing the
                       database.
  --help               Show this message and exit.
```
<!-- [[[end]]] -->

## Examples

- Safely add late-arriving scrobbles from the last two weeks:
  ```bash
  uv run scrobbledb reconcile \
    --since-date '2026-11-22T00:00:00-05:00' \
    --until-date '2026-12-06T02:00:00-05:00' \
    --add-only
  ```
- Preview a full reconciliation for November (end is exclusive):
  ```bash
  uv run scrobbledb reconcile \
    --since-date '2026-11-01T00:00:00-04:00' \
    --until-date '2026-12-01T00:00:00-05:00' \
    --dry-run
  ```

The command verifies that the number of fetched rows agrees with Last.fm's
count response before changing the database. An empty Last.fm result will not
prune a non-empty local window unless `--allow-empty` is explicitly supplied.
Each successful reconciliation appends a `sync_runs` record. The record
includes expected and fetched counts plus added, removed, unchanged and (for
add-only runs) preserved play counts; `changed` is true when any play rows
were added or removed.
