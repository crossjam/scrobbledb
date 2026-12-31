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

import json
from html import escape as escape_html

from datasette import hookimpl
from datasette.plugins import pm
from datasette.resources import DatabaseResource, TableResource
from datasette.tokens import TokenInvalid
from datasette.utils import await_me_maybe
from datasette.utils.asgi import Request, asgi_send, asgi_send_redirect

from scrobbledb.datasette_plugin.config import MCP_PUBLIC_ACTOR_ID
from scrobbledb.datasette_plugin.functions import register_sql_functions
from scrobbledb.datasette_plugin.queries import startup
from scrobbledb.datasette_plugin.readonly import (
    add_read_only_database,
    apply_read_only,
)

THIS_DAY_PREFIX = "/this-day"


class ThisDayASGIRouter:
    """Route the server root to the SPA and dispatch its prefix to FastAPI."""

    def __init__(
        self, datasette_app, this_day_app, datasette, database, required_tables
    ):
        self.datasette_app = datasette_app
        self.this_day_app = this_day_app
        self.datasette = datasette
        self.database = database
        self.required_tables = required_tables

    async def _send_private(self, send, message):
        if message["type"] == "http.response.start":
            headers = [
                (key, value)
                for key, value in message.get("headers", [])
                if key.lower() not in {b"cache-control", b"vary"}
            ]
            vary = {
                part.strip().lower(): part.strip()
                for key, value in message.get("headers", [])
                if key.lower() == b"vary"
                for part in value.split(b",")
                if part.strip()
            }
            for name in (b"Cookie", b"Authorization", b"Origin"):
                vary.setdefault(name.lower(), name)
            headers.extend(
                [
                    (b"cache-control", b"private, no-store"),
                    (b"vary", b", ".join(sorted(vary.values(), key=bytes.lower))),
                ]
            )
            message = dict(message, headers=headers)
        await send(message)

    async def _authorize(self, scope, receive, send):
        request_scope = scope
        if (
            self.datasette.setting("force_https_urls")
            and scope.get("type") == "http"
            and scope.get("scheme") != "https"
        ):
            request_scope = dict(scope, scheme="https")
        request = Request(
            request_scope,
            receive,
            max_post_body_bytes=self.datasette.setting("max_post_body_bytes"),
        )
        actor = None
        token_invalid = False
        try:
            actor_results = pm.hook.actor_from_request(
                datasette=self.datasette, request=request
            )
        except TokenInvalid:
            actor_results = []
            token_invalid = True
        for result in actor_results:
            try:
                result = await await_me_maybe(result)
            except TokenInvalid:
                token_invalid = True
                continue
            if result and actor is None:
                actor = result

        if token_invalid:
            await asgi_send(
                send,
                json.dumps({"detail": "Invalid authentication token."}),
                status=401,
                headers={"WWW-Authenticate": "Bearer"},
                content_type="application/json",
            )
            return False, None, request_scope

        actor = actor or scope.get("actor") or None
        request_scope = dict(request_scope, actor=actor)
        request.scope = request_scope
        checks = [
            ("view-instance", None),
            (
                "view-database",
                DatabaseResource(database=self.database.name),
            ),
        ]
        checks.extend(
            (
                "view-table",
                TableResource(database=self.database.name, table=table),
            )
            for table in sorted(self.required_tables)
        )
        for action, resource in checks:
            if not await self.datasette.allowed(
                action=action, resource=resource, actor=actor
            ):
                await asgi_send(
                    send,
                    json.dumps({"detail": "Forbidden"}),
                    status=403,
                    content_type="application/json",
                )
                return False, actor, request_scope
        return True, actor, request_scope

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if (
            scope.get("type") == "http"
            and path == "/"
            and scope.get("method") in {"GET", "HEAD"}
        ):
            await asgi_send_redirect(
                send,
                self.datasette.urls.path(f"{THIS_DAY_PREFIX}/"),
                status=307,
            )
            return

        if scope.get("type") != "http" or not (
            path == THIS_DAY_PREFIX or path.startswith(THIS_DAY_PREFIX + "/")
        ):
            await self.datasette_app(scope, receive, send)
            return

        async def send_private(message):
            await self._send_private(send, message)

        authorized, actor, request_scope = await self._authorize(
            scope, receive, send_private
        )
        if not authorized:
            return

        subpath = path[len(THIS_DAY_PREFIX) :] or "/"
        mounted_scope = dict(request_scope)
        mounted_scope["path"] = subpath
        mounted_scope["actor"] = actor
        mounted_scope["root_path"] = (
            scope.get("root_path", "").rstrip("/") + THIS_DAY_PREFIX
        )
        raw_path = scope.get("raw_path")
        if raw_path is not None:
            mounted_scope["raw_path"] = raw_path[len(THIS_DAY_PREFIX.encode()) :] or b"/"
        await self.this_day_app(mounted_scope, receive, send_private)


@hookimpl
def actor_from_request(datasette, request):
    """Scope arbitrary SQL permission to MCP; otherwise use proxy identity."""
    mcp_path = datasette.urls.path("/-/mcp").rstrip("/")
    if request.path.rstrip("/") == mcp_path:
        return {"id": MCP_PUBLIC_ACTOR_ID}

    user_id = request.headers.get("X-ExeDev-UserID")
    if not user_id or user_id == MCP_PUBLIC_ACTOR_ID:
        return None
    actor = {"id": user_id}
    email = request.headers.get("X-ExeDev-Email")
    if email:
        actor["email"] = email
    return actor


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
        from scrobbledb.this_day import REQUIRED_TABLES, create_app

        return ThisDayASGIRouter(
            app,
            create_app(database.path, datasette_database=database),
            datasette,
            database,
            REQUIRED_TABLES,
        )

    return wrap


@hookimpl
def top_homepage(datasette, request):
    """Add a direct link to the mounted SPA on Datasette's homepage."""
    return '<p><a href="/this-day/">This Day in Scrobbles →</a></p>'


@hookimpl
def top_database(datasette, request, database):
    """Promote the listening-history SPA on each served database page."""
    href = escape_html(str(datasette.urls.path(f"{THIS_DAY_PREFIX}/")), quote=True)
    return (
        '<aside class="message-info" role="note">'
        "<p><strong>Explore your listening history.</strong> "
        "Compare this date with past years and browse monthly activity.</p>"
        f'<p><a href="{href}"><strong>Open This Day in Scrobbles →</strong></a></p>'
        "</aside>"
    )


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
    "actor_from_request",
    "apply_read_only",
    "asgi_wrapper",
    "prepare_connection",
    "register_sql_functions",
    "startup",
    "top_database",
    "top_homepage",
]
