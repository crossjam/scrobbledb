"""
The first-party Datasette plugin shipped with scrobbledb.

Registered programmatically from `scrobbledb serve` via `datasette.plugins.pm`
rather than through a `datasette.plugins` entry point, so it never loads into
unrelated Datasette processes that happen to share the environment (design D3).

Pluggy discovers hookimpls as attributes of the registered module, so every
hook the plugin implements has to be named here -- it lives in a submodule for
readability, but only what this module re-exports is actually wired up.

`prepare_connection` is the exception: it is *defined* here rather than
re-exported, because two submodules have something to put on every connection
and pluggy accepts only one implementation per module per hook.
"""

from datasette import hookimpl

from scrobbledb.datasette_plugin.functions import register_sql_functions
from scrobbledb.datasette_plugin.queries import startup
from scrobbledb.datasette_plugin.readonly import (
    add_read_only_database,
    apply_read_only,
)

THIS_DAY_PREFIX = "/this-day"


class ThisDayASGIRouter:
    """Dispatch the SPA prefix to FastAPI, leaving all other paths to Datasette."""

    def __init__(self, datasette_app, this_day_app):
        self.datasette_app = datasette_app
        self.this_day_app = this_day_app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope.get("type") != "http" or not (
            path == THIS_DAY_PREFIX or path.startswith(THIS_DAY_PREFIX + "/")
        ):
            await self.datasette_app(scope, receive, send)
            return

        subpath = path[len(THIS_DAY_PREFIX) :] or "/"
        mounted_scope = dict(scope)
        mounted_scope["path"] = subpath
        mounted_scope["root_path"] = (
            scope.get("root_path", "").rstrip("/") + THIS_DAY_PREFIX
        )
        raw_path = scope.get("raw_path")
        if raw_path is not None:
            mounted_scope["raw_path"] = raw_path[len(THIS_DAY_PREFIX.encode()) :] or b"/"
        await self.this_day_app(mounted_scope, receive, send)


@hookimpl
def asgi_wrapper(datasette):
    """Mount the FastAPI SPA at /this-day/ without changing the Datasette port."""
    database = next(
        (db for db in datasette.databases.values() if getattr(db, "path", None)),
        None,
    )

    def wrap(app):
        if database is None:
            return app
        from scrobbledb.this_day import create_app

        return ThisDayASGIRouter(app, create_app(database.path))

    return wrap


@hookimpl
def top_homepage(datasette, request):
    """Add a direct link to the mounted SPA on Datasette's homepage."""
    return '<p><a href="/this-day/">This Day in My Scrobbles →</a></p>'


@hookimpl
def prepare_connection(conn):
    """
    Everything a served connection needs, in the one order that works.

    The SQL functions are registered first: `apply_read_only` installs an
    authorizer, and while `create_function` itself never consults one, keeping
    the write-side setup last means nothing added later can be refused by a
    policy this plugin installed on itself.
    """
    register_sql_functions(conn)
    apply_read_only(conn)


__all__ = [
    "add_read_only_database",
    "apply_read_only",
    "asgi_wrapper",
    "prepare_connection",
    "register_sql_functions",
    "startup",
    "top_homepage",
]
