# Python dependency audit — December 16, 2026

Audited `uv.lock` at `db06417` using the project's `uv run --locked poe audit`
(pip-audit 2.10.0, all extras and groups) and `uv audit --locked` (OSV), then
checked upstream advisories and release notes. This is an upgrade proposal;
the project manifest and lockfile are unchanged.

## Recommended upgrades

| Order | Package | Locked → target | Scope and rationale |
| --- | --- | --- | --- |
| 1 | `datasette` | `1.0a39` → `1.0a49` | `serve` and dev. Includes fixes for a [table permission bypass](https://github.com/simonw/datasette/security/advisories/GHSA-h547-rmjf-5m2m) in `1.0a40`, [private stored query disclosure](https://github.com/simonw/datasette/security/advisories/GHSA-mw6v-83vp-7c4c) in `1.0a43`, and [restricted table schema disclosure to users with write and create-table permissions](https://github.com/simonw/datasette/security/advisories/GHSA-422r-j4gc-jcrf) in `1.0a49`. The [changelog](https://docs.datasette.io/en/latest/changelog.html) documents more security fixes. Prioritize network-accessible deployments; applicability depends on the features and permissions in use. |
| 1 | `opentelemetry-api` | `1.44.0` → `1.45.2` or newer | `serve` and dev via `datasette-mcp → mcp`. Two trace-context parsing denial-of-service advisories: CVE-2026-114603 (fixed in `1.45.1`) and CVE-2026-126360 (fixed in [`1.45.2`](https://github.com/open-telemetry/opentelemetry-python/releases/tag/v1.45.2)). The locked version does not establish that the application parses untrusted trace headers. |
| 2 | `filelock` | `3.29.0` → `4.6.1` | Dev-only via `pip-audit → cachecontrol[filecache]`. OSV reported 36 advisories. `4.3.0` covers those scanner results, but it is also affected by two subsequently disclosed issues, fixed in [`4.3.3`](https://github.com/tox-dev/filelock/security/advisories/GHSA-fc9f-wpf7-548x) and [`4.4.2`](https://github.com/tox-dev/filelock/security/advisories/GHSA-wr33-425q-xc9r). Use [`4.6.1`](https://github.com/tox-dev/filelock/releases/tag/4.6.1) for the upgrade. |
| 2 | `msgpack` | `1.2.2` → `1.2.4` | Dev-only via `pip-audit → cachecontrol`. [CVE-2026-114613](https://github.com/msgpack/msgpack-python/security/advisories/GHSA-j586-36cw-2gc2) affects decoding malformed input in the C extension; the fix starts at `1.2.3`. Use [`1.2.4`](https://github.com/msgpack/msgpack-python/releases/tag/v1.2.4) for the upgrade. |
| 2 | `setuptools` | `84.0.0` → `84.1.0` | Locked via Datasette (`serve` and dev); separately used as the build backend. [GHSA-xmj3-9gf7-h52w](https://github.com/pypa/setuptools/security/advisories/GHSA-xmj3-9gf7-h52w) concerns legacy wheel installation on Windows, outside the supported runtime platforms. |

## Scanner coverage

- pip-audit found 17 advisories across four packages. OSV found 41 across five
  packages, including 36 for `filelock` and a **false positive**:
  `PYSEC-2023-154`. The [upstream advisory](https://github.com/simonw/datasette/security/advisories/GHSA-7ch3-7pp7-7cpq)
  says the issue was fixed in `1.0a4`; the
  [PyPA record](https://github.com/pypa/advisory-database/blob/main/vulns/datasette/PYSEC-2023-154.yaml)
  lacks an ecosystem fixed-version boundary. The actual Datasette findings
  above came from the maintainer, not the scanner output.
- pip-audit skips the Git-sourced `loguru-config` fork at
  `d9114e5a9ff0b4869a2041d0451d351203602137`. Audit the fork separately; a
  registry advisory for an unrelated project with the same name is not evidence.
- The lockfile scans do not audit separate isolated build environments or
  Python/SQLite binaries supplied by the host.
- A base CLI-only scan (`uv audit --locked --no-dev --no-extra dev
  --no-extra serve`) returned no advisories across 41 packages. This is not
  a guarantee that the base install is free of vulnerabilities.

## Implementation

Raise the Datasette minimum in both `serve` and the dev group. Publish the
OpenTelemetry and setuptools security floors in `serve` and enforce them for
the uv dev resolution too. Keep `filelock` and `msgpack` floors under
`[tool.uv].constraint-dependencies`, not in published runtime metadata.
Raise the setuptools floor separately in `[build-system].requires`; a lock
update alone will not enforce it for isolated builds.

After declaring those floors, regenerate the lock with targeted upgrades:

```sh
uv lock -P datasette==1.0a49 -P opentelemetry-api==1.45.2 \
  -P filelock==4.6.1 -P msgpack==1.2.4 -P setuptools==84.1.0
uv run --locked poe audit
uv audit --locked
uv build --no-sources
```

## Rollout blocker: stored-query listings

With all five proposed versions, pip-audit passed, OSV reported only the
false positive above, and `uv build --no-sources` built the wheel and sdist.
The focused serve, MCP, and CLI documentation suite passed in a temporary Git
clone (85 tests each on Python 3.13 and 3.14).

The full suite in an archive checkout had 1,263 passes, 2 skips, and 3 failures
on each Python version. One failure was the documentation test, which requires
Git metadata and passed in the clone. The other two tests in
`tests/test_datasette_queries.py` still expect HTML from `1.0a39`:

- `test_every_entry_is_discoverable_from_the_database_index` expects the old
  “View 22 queries” link text.
- `test_the_rendered_listing_paginates_rather_than_showing_everything` expects
  the old `_next` link markup.

Verify users can still discover every permitted query and navigate the
listing, then adapt those assertions to the new markup. Re-run the full
suite on Python 3.13 and 3.14 before shipping the Datasette upgrade. The
four transitive upgrades can be landed separately if that work takes longer.
