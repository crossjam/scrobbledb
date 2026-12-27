# `scrobbledb this-day`

Open a local, read-only single-page app comparing scrobble counts for the selected calendar day and the same date one, five, and ten years ago. A count chart and four summaries show unique artists/albums/tracks, top artists and tracks, and listening by hour. Dates and day boundaries follow the browser's local timezone, including daylight-saving changes; today's count is marked as in progress.

## Installation

The app is an optional extra:

```bash
uv sync --extra this-day
# or
pip install 'scrobbledb[this-day]'
```

## Usage

<!-- [[[cog
from click.testing import CliRunner
from scrobbledb.cli import cli
runner = CliRunner()
result = runner.invoke(cli, ["this-day", "--help"], prog_name='scrobbledb')
cog.out("```\n" + result.output + "```")
]]] -->
```
Usage: scrobbledb this-day [OPTIONS]

  Compare this day with your scrobbles today and 1, 5, and 10 years ago.

Options:
  -d, --database FILE   Database path (default: XDG data directory).
  --host TEXT           Interface to listen on. Non-local hosts expose your
                        listening history.  [default: 127.0.0.1]
  --port INTEGER RANGE  [default: 8010; 1<=x<=65535]
  --help                Show this message and exit.
```
<!-- [[[end]]] -->

Open the printed address in a browser. The default database is in the XDG data directory; pass `--database` to use a different one.

## Security

The app is read-only and has no authentication. It listens on `127.0.0.1` by default. Use `--host` only when you intend to expose your listening history to devices that can reach that interface.
