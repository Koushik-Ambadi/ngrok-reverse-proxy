"""Standalone edge reverse proxy with ngrok budget controls and multi-app routing."""

from __future__ import annotations

import hmac
import json
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route

from ngrok_reverse_proxy.config import ProxySettings, get_settings
from ngrok_reverse_proxy.finance_proxy import HOP_BY_HOP, FinanceProxy

MAX_BODY = 128 * 1024
MAX_RESPONSE = 1024 * 1024
OVERHEAD = 8192
WINDOW = 31 * 86400
DEFAULT_SECURITY_POLICY = (
    b"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    b"img-src 'self' data:; connect-src 'self'; form-action 'self'; frame-ancestors 'none'"
)


def public_url(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or not parsed.hostname.endswith((".ngrok-free.dev", ".ngrok-free.app", ".ngrok.app"))
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
    ):
        raise ValueError("NGROK_URL must be the assigned HTTPS ngrok origin, without a path")
    return "https://" + parsed.hostname


class UsageBudget:
    """Restart-safe conservative request and outbound byte budget over a 31-day window."""

    def __init__(self, path: Path, request_limit=16000, byte_limit=800_000_000, per_minute=60):
        self.path = path
        self.request_limit = request_limit
        self.byte_limit = byte_limit
        self.per_minute = per_minute
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS traffic "
                "(id INTEGER PRIMARY KEY, at REAL, bytes INTEGER)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS traffic_time ON traffic(at)")

    def db(self):
        return sqlite3.connect(self.path, timeout=15)

    def totals(self, now: float | None = None) -> dict[str, object]:
        now = now or time.time()
        with self.db() as db:
            count, size = db.execute(
                "SELECT count(*),coalesce(sum(bytes),0) FROM traffic WHERE at > ?",
                (now - WINDOW,),
            ).fetchone()
        return {
            "requests": count,
            "bytes": size,
            "request_limit": self.request_limit,
            "byte_limit": self.byte_limit,
            "window_days": 31,
            "paused": count >= self.request_limit
            or size + MAX_RESPONSE + OVERHEAD > self.byte_limit,
        }

    def reserve(self, now: float | None = None):
        now = now or time.time()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM traffic WHERE at <= ?", (now - WINDOW,))
            count, size = db.execute(
                "SELECT count(*),coalesce(sum(bytes),0) FROM traffic"
            ).fetchone()
            recent = db.execute(
                "SELECT count(*) FROM traffic WHERE at > ?", (now - 60,)
            ).fetchone()[0]
            if count >= self.request_limit or size + MAX_RESPONSE + OVERHEAD > self.byte_limit:
                return None, "budget"
            charged = MAX_RESPONSE + OVERHEAD if recent < self.per_minute else OVERHEAD
            cursor = db.execute("INSERT INTO traffic(at,bytes) VALUES (?,?)", (now, charged))
            return cursor.lastrowid, None if recent < self.per_minute else "rate"

    def finish(self, reservation: int, size: int) -> None:
        with self.db() as db:
            db.execute("UPDATE traffic SET bytes=? WHERE id=?", (size + OVERHEAD, reservation))


class BudgetMiddleware:
    """Enforce edge request limits, payload bounds, and local-only /healthz probe."""

    def __init__(self, app, budget: UsageBudget, base_url: str, health_secret: str, port: int):
        self.app = app
        self.budget = budget
        self.base_url = base_url
        self.health_secret = health_secret.encode()
        self.allowed_local_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        headers = dict(scope["headers"])
        host = headers.get(b"host", b"").decode()
        if (
            scope["path"] == "/healthz"
            and host in self.allowed_local_hosts
            and self.health_secret
            and hmac.compare_digest(headers.get(b"x-local-health", b""), self.health_secret)
        ):
            return await JSONResponse({"status": "ok", "service": "ngrok-reverse-proxy"})(
                scope, receive, send
            )

        reservation, error = self.budget.reserve()

        async def reply(message: str, status: int):
            response = JSONResponse(
                {"error": message},
                status_code=status,
                headers={"Retry-After": "60", "Cache-Control": "no-store"},
            )
            if status == 401:
                response.headers["WWW-Authenticate"] = (
                    'Bearer resource_metadata="'
                    + self.base_url
                    + '/.well-known/oauth-protected-resource/mcp"'
                )
            if reservation:
                self.budget.finish(reservation, len(response.body))
            await response(scope, receive, send)

        if error:
            return await reply(
                "Usage budget reached" if error == "budget" else "Rate limit reached", 429
            )

        body = bytearray()
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            body.extend(msg.get("body", b""))
            if len(body) > MAX_BODY:
                return await reply("Request too large; send structured data only", 413)
            if not msg.get("more_body"):
                break

        supplied = False

        async def input_body():
            nonlocal supplied
            if not supplied:
                supplied = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        messages, output = [], bytearray()

        async def capture(msg):
            if msg["type"] == "http.response.body":
                output.extend(msg.get("body", b""))
                if len(output) > MAX_RESPONSE:
                    raise ValueError("Response size limit reached")
            messages.append(msg)

        try:
            await self.app(scope, input_body, capture)
        except Exception:
            return await reply("Reverse proxy upstream failure", 502)

        self.budget.finish(reservation, len(output))
        for message in messages:
            if message["type"] == "http.response.start":
                existing = {name.lower() for name, _ in message.get("headers", [])}
                extra = []
                if b"cache-control" not in existing:
                    extra.append((b"cache-control", b"no-store"))
                if b"referrer-policy" not in existing:
                    extra.append((b"referrer-policy", b"same-origin"))
                if b"x-content-type-options" not in existing:
                    extra.append((b"x-content-type-options", b"nosniff"))
                if b"content-security-policy" not in existing:
                    extra.append((b"content-security-policy", DEFAULT_SECURITY_POLICY))
                if extra:
                    message["headers"].extend(extra)
            await send(message)


class UpstreamReverseProxy:
    """Transparently forward non-sideline traffic to the PersonalAssistant MCP/web upstream."""

    def __init__(
        self,
        upstream: str = "http://127.0.0.1:8767",
        origin: str = "",
        client: httpx.AsyncClient | None = None,
    ):
        self.upstream = upstream.rstrip("/")
        self.origin = origin
        self.client = client
        self._internal_client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self.client is not None:
            return self.client
        if self._internal_client is None:
            self._internal_client = httpx.AsyncClient(timeout=30.0, follow_redirects=False)
        return self._internal_client

    async def aclose(self) -> None:
        if self._internal_client is not None:
            await self._internal_client.aclose()
            self._internal_client = None

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return
        request = Request(scope, receive)
        path = scope.get("path", "/")
        if path == "/healthz":
            return await JSONResponse({"error": "Not found"}, status_code=404)(scope, receive, send)

        query = scope.get("query_string", b"").decode("latin-1")
        target_url = f"{self.upstream}{path}"
        if query:
            target_url = f"{target_url}?{query}"

        body = bytearray()
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            body.extend(msg.get("body", b""))
            if not msg.get("more_body"):
                break

        forward_headers: dict[str, str] = {}
        for k, v in request.headers.items():
            if k.lower() in HOP_BY_HOP or k.lower() == "accept-encoding":
                continue
            forward_headers[k] = v
        forward_headers["accept-encoding"] = "identity"
        forward_headers["x-forwarded-proto"] = "https"
        if scope.get("client"):
            forward_headers["x-forwarded-for"] = scope["client"][0]

        client = self._get_client()
        upstream_port = urlsplit(self.upstream).port or 8767
        try:
            upstream_resp = await client.request(
                method=scope["method"],
                url=target_url,
                headers=forward_headers,
                content=bytes(body) if body else None,
            )
        except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError):
            if "text/html" in request.headers.get("accept", ""):
                return await HTMLResponse(
                    "<!doctype html><html><meta name='viewport' content='width=device-width'>"
                    "<title>Personal Platform</title>"
                    "<body style='font-family:system-ui,sans-serif;"
                    "padding:2rem;text-align:center;'>"
                    "<h2>PersonalAssistant service is starting or offline</h2>"
                    f"<p>The upstream service on port {upstream_port} is not reachable.</p>"
                    "</body></html>",
                    status_code=502,
                )(scope, receive, send)
            return await JSONResponse(
                {
                    "error": "Primary upstream unavailable",
                    "status": "offline",
                    "upstream_port": upstream_port,
                },
                status_code=502,
            )(scope, receive, send)

        response = Response(
            content=upstream_resp.content,
            status_code=upstream_resp.status_code,
        )
        for k, v in upstream_resp.headers.multi_items():
            if k.lower() in HOP_BY_HOP:
                continue
            response.headers.append(k, v)
        await response(scope, receive, send)


def _should_gzip_path(path: str) -> bool:
    return not (
        path == "/mcp"
        or path.startswith(("/mcp/", "/finance/mcp", "/.well-known/", "/authorize", "/token"))
        or path in ("/register", "/revoke", "/owner/consent")
    )


class SelectiveGZipMiddleware:
    """Compress browser/dashboard assets while leaving MCP and OAuth JSON responses raw."""

    def __init__(self, app, minimum_size: int = 1000):
        self.plain_app = app
        self.gzip_app = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and _should_gzip_path(scope.get("path", "")):
            return await self.gzip_app(scope, receive, send)
        return await self.plain_app(scope, receive, send)


def load_routes(path: Path) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def create_proxy_app(
    settings: ProxySettings | None = None,
    *,
    primary_client: httpx.AsyncClient | None = None,
    finance_client: httpx.AsyncClient | None = None,
    root: Path | None = None,
):
    settings = settings or get_settings()
    base = public_url(settings.ngrok_url)
    runtime = settings.resolved_runtime(root)
    oauth_db = settings.resolved_oauth_db(root)

    finance_proxy = FinanceProxy(
        upstream=settings.finance_upstream_url,
        mcp_upstream=settings.finance_mcp_upstream_url,
        password=settings.mcp_owner_password.get_secret_value(),
        origin=base,
        client=finance_client,
        oauth_db_path=oauth_db,
    )
    primary_proxy = UpstreamReverseProxy(
        upstream=settings.primary_upstream_url,
        origin=base,
        client=primary_client,
    )

    async def finance_redirect(request: Request):
        target = "/finance/"
        if request.url.query:
            target += "?" + request.url.query
        return RedirectResponse(target, status_code=307)

    async def shutdown():
        await finance_proxy.aclose()
        await primary_proxy.aclose()

    app = Starlette(
        routes=[
            Route(
                "/finance",
                finance_redirect,
                methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"],
            ),
            Mount("/finance", app=finance_proxy),
            Mount("/", app=primary_proxy),
        ],
        on_shutdown=[shutdown],
    )
    budget = UsageBudget(
        runtime / "traffic.sqlite3",
        settings.ngrok_request_budget,
        settings.ngrok_transfer_budget,
        settings.ngrok_requests_per_minute,
    )
    wrapped = BudgetMiddleware(
        SelectiveGZipMiddleware(app, minimum_size=1000),
        budget=budget,
        base_url=base,
        health_secret=settings.mcp_owner_password.get_secret_value(),
        port=settings.proxy_port,
    )
    wrapped = TrustedHostMiddleware(
        wrapped,
        allowed_hosts=[urlsplit(base).hostname, "127.0.0.1", "localhost"],
    )
    return wrapped


def main():
    settings = get_settings()
    uvicorn.run(
        create_proxy_app(settings),
        host=settings.proxy_bind_host,
        port=settings.proxy_port,
        access_log=False,
        proxy_headers=False,
        timeout_keep_alive=5,
        limit_concurrency=20,
        timeout_graceful_shutdown=10,
    )


if __name__ == "__main__":
    main()
