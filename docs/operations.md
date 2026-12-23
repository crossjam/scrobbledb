# Scheduled syncs and recovery

scrobbledb does **not** install cron jobs. Run the [initial setup](../README.md#quick-start)
as the account that will run the jobs. Use `uv run scrobbledb config location`
to check its database and credentials. Keep `auth.json` and logs private.

## Schedule routine updates

Use [ingest](commands/ingest.md) for daily updates. It starts from the newest
stored play by default, so it can miss plays submitted later with older
timestamps. `--no-cache` requests fresh responses but does not widen the window.

Example user crontab entry (05:15 in the scheduler's time zone). Replace the
paths, create the writable log directory first, and use the same `HOME` and
`XDG_DATA_HOME` as during setup. Avoid overlapping database writers.

```cron
15 5 * * * /usr/local/bin/uv run --directory /srv/scrobbledb scrobbledb ingest --no-cache >> /var/log/scrobbledb/ingest.log 2>&1
```

The repository also includes two **deployment-specific** wrappers:

| Script | When it runs (`America/New_York`) | What it does |
| --- | --- | --- |
| [Weekly](../scripts/cron/scrobbledb-weekly-reconcile.sh) | Sunday, 03:00 hour | Adds missing plays from midnight 14 calendar days ago up to invocation time. |
| [Monthly](../scripts/cron/scrobbledb-monthly-reconcile.sh) | First day, 04:00 hour | Fully reconciles the previous calendar month. **Can delete local plays.** |

Both exit successfully without logging outside their time guards. For a UTC
scheduler, invoke weekly at 07:00 and 08:00 UTC on Sundays, or monthly at
08:00 and 09:00 UTC on the first, to cover both DST offsets. Before use,
review the hard-coded paths, GNU `date` dependency and deletion policy.
Both pass `--log-config`, so `loguru_config.toml` must exist in the data
directory even though `reconcile` doesn't load it.

## Check a run

Check the scheduler and captured stdout/stderr first. Both wrappers append
to `scrobbledb-cron.log` in `${XDG_DATA_HOME:-/home/exedev/.local/share}/dev.pirateninja.scrobbledb`.
The daily example above logs separately. Compare the logs with the last
completed syncs in the same database:

```sh
uv run scrobbledb sql query "SELECT completed_at, operation, fetched_count,
  added_count, removed_count, preserved_count, changed
  FROM sync_runs ORDER BY completed_at DESC, id DESC LIMIT 5"
```

`completed_at` is UTC, not the time of the latest play. `changed = 0` means
the sync completed without adding or removing plays. Dry runs and incomplete
fetches leave no record. If ingest prints `Sync history not recorded`, it
may have written some plays even if it also reports success.

## Recover a gap without deleting plays

Pause scheduled writers and confirm the account and database. Choose a
[reconciliation](commands/reconcile.md) window covering the gap. The start is
inclusive and the end exclusive. Without offsets the host's local time applies;
use each boundary's actual offset, as in this New York example across DST.

```sh
since='2026-11-01T00:00:00-04:00'
until='2026-12-01T00:00:00-05:00'
uv run scrobbledb reconcile --since-date "$since" --until-date "$until" --add-only --dry-run
```

Check the reported UTC bounds, snapshot size and missing count. If the
snapshot looks wrong or the counts disagree, stop and check Last.fm and
the credentials. Otherwise, apply only additions:

```sh
uv run scrobbledb reconcile --since-date "$since" --until-date "$until" --add-only
```

Repeat the preview. Expect `missing to add: 0` for an unchanged snapshot;
local-only and duplicate rows are preserved. Check `sync_runs` and resume
scheduled jobs.

**Before any full reconciliation**, back up the database and preview the
same window with `--dry-run` alone. For example, using SQLite's online backup
command with a destination that does not already exist:

```sh
sqlite3 /path/to/scrobbledb.db ".backup '/path/to/scrobbledb-backup.db'"
```

Check the backup opens successfully. Review the proposed removals. Without
`--add-only`, a live run can delete local-only and duplicate plays. Do not
use `--allow-empty` to work around an unexpected empty result: it permits
pruning a non-empty local window when Last.fm reports no plays.
