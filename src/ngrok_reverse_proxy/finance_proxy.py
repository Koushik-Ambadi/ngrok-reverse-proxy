"""Mount sideline Finance web and MCP services under /finance with owner authentication."""

from __future__ import annotations

import hashlib
import hmac
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

COOKIE = "pa_dashboard"
TTL = 12 * 3600
HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "content-encoding",
}


class FinanceProxy:
    """Proxy requests to sideline applications under /finance:

    - /finance/mcp -> Structure Eval MCP Server on port 8765
    - /finance/*   -> Portfolio Analytics / Finance Web App on port 8785
    """

    def __init__(
        self,
        upstream: str = "http://127.0.0.1:8785",
        mcp_upstream: str = "http://127.0.0.1:8765",
        password: str = "",
        origin: str = "",
        client: httpx.AsyncClient | None = None,
        oauth_db_path: Path | None = None,
    ):
        self.upstream = upstream.rstrip("/")
        self.mcp_upstream = mcp_upstream.rstrip("/")
        self.password = password
        self.origin = origin
        self.client = client
        self.oauth_db_path = oauth_db_path
        self._internal_client: httpx.AsyncClient | None = None

    def signature(self, value: str) -> str:
        return hmac.new(self.password.encode(), value.encode(), hashlib.sha256).hexdigest()

    def valid(self, value: str) -> bool:
        try:
            issued, nonce, signature = value.split(".")
            age = time.time() - int(issued)
            return 0 <= age < TTL and hmac.compare_digest(
                signature, self.signature(issued + "." + nonce)
            )
        except (ValueError, TypeError):
            return False

    def is_valid_oauth_token(self, token: str) -> bool:
        if not self.oauth_db_path or not self.oauth_db_path.exists():
            return False
        try:
            with sqlite3.connect(self.oauth_db_path, timeout=5) as db:
                token_hash = hashlib.sha256(token.encode()).hexdigest()
                row = db.execute(
                    "SELECT expires FROM oauth_records WHERE kind='access' AND key=?",
                    (token_hash,),
                ).fetchone()
                return bool(row and row[0] > time.time())
        except (sqlite3.Error, OSError):
            return False

    def is_authenticated_mcp(self, request: Request) -> bool:
        auth = request.headers.get("authorization", "").strip()
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
            if self.password and hmac.compare_digest(token, self.password):
                return True
            if self.is_valid_oauth_token(token):
                return True

        owner_hdr = request.headers.get("x-owner-password") or request.headers.get("x-mcp-password")
        if owner_hdr and self.password and hmac.compare_digest(owner_hdr, self.password):
            return True

        if self.valid(request.cookies.get(COOKIE, "")):
            return True

        return False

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
        path = scope.get("path", "")

        if path in ("", "/finance"):
            redirect_target = "/finance/"
            if scope.get("query_string"):
                redirect_target += "?" + scope["query_string"].decode("latin-1")
            return await RedirectResponse(redirect_target, status_code=307)(scope, receive, send)

        subpath = path
        if subpath.startswith("/finance"):
            subpath = subpath[len("/finance") :]
        if not subpath.startswith("/"):
            subpath = "/" + subpath

        is_mcp = subpath == "/mcp" or subpath.startswith("/mcp/")

        if is_mcp:
            if not self.is_authenticated_mcp(request):
                realm = self.origin or "https://example.ngrok-free.dev"
                return await JSONResponse(
                    {
                        "error": "Authentication required",
                        "detail": (
                            "Provide Bearer token or Owner password to access Finance MCP tools"
                        ),
                    },
                    status_code=401,
                    headers={
                        "WWW-Authenticate": (
                            f'Bearer resource_metadata="{realm}'
                            '/.well-known/oauth-protected-resource/mcp"'
                        )
                    },
                )(scope, receive, send)

            mcp_extra = subpath[len("/mcp") :]
            if not mcp_extra.startswith("/"):
                mcp_extra = "/" + mcp_extra if mcp_extra else ""

            target_base = self.mcp_upstream
            if not target_base.endswith("/mcp"):
                target_base = f"{target_base}/mcp"
            target_url = target_base if mcp_extra in ("", "/") else f"{target_base}{mcp_extra}"
            upstream_host = urlsplit(self.mcp_upstream).netloc or "127.0.0.1:8765"
            active_upstream_port = urlsplit(self.mcp_upstream).port or 8765
            prefix = "/finance/mcp"
        else:
            if not self.valid(request.cookies.get(COOKIE, "")):
                is_api = subpath.startswith("/api/") or "application/json" in request.headers.get(
                    "accept", ""
                )
                if is_api:
                    return await JSONResponse(
                        {"error": "Dashboard sign-in required"}, status_code=401
                    )(scope, receive, send)
                return await RedirectResponse("/dashboard/login", status_code=303)(
                    scope, receive, send
                )

            if request.method not in ("GET", "HEAD", "OPTIONS"):
                req_origin = request.headers.get("origin")
                if req_origin and self.origin and req_origin != self.origin:
                    return await JSONResponse({"error": "Invalid origin"}, status_code=403)(
                        scope, receive, send
                    )

            target_url = f"{self.upstream}{subpath}"
            upstream_host = urlsplit(self.upstream).netloc or "127.0.0.1:8785"
            active_upstream_port = urlsplit(self.upstream).port or 8785
            prefix = "/finance"

        query = scope.get("query_string", b"").decode("latin-1")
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
            if k.lower() in HOP_BY_HOP or k.lower() in ("host", "accept-encoding"):
                continue
            forward_headers[k] = v
        forward_headers["host"] = upstream_host
        forward_headers["accept-encoding"] = "identity"
        forward_headers["x-forwarded-prefix"] = prefix
        forward_headers["x-forwarded-proto"] = "https"
        if scope.get("client"):
            forward_headers["x-forwarded-for"] = scope["client"][0]

        client = self._get_client()
        try:
            upstream_resp = await client.request(
                method=scope["method"],
                url=target_url,
                headers=forward_headers,
                content=bytes(body) if body else None,
            )
        except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError):
            service_name = "Structure MCP Service" if is_mcp else "Finance Service"
            if not is_mcp and "text/html" in request.headers.get("accept", ""):
                return await HTMLResponse(
                    "<!doctype html><html><meta name='viewport' content='width=device-width'>"
                    "<title>Finance Service</title>"
                    "<body style='font-family:system-ui,sans-serif;"
                    "padding:2rem;text-align:center;'>"
                    f"<h2>{service_name} is starting or offline</h2>"
                    f"<p>The upstream service on port {active_upstream_port} is not reachable.</p>"
                    "<p><small>The background watchdog will revive it automatically. "
                    "Please reload shortly.</small></p>"
                    "</body></html>",
                    status_code=502,
                )(scope, receive, send)
            return await JSONResponse(
                {
                    "error": f"{service_name} unavailable",
                    "status": "offline",
                    "upstream_port": active_upstream_port,
                },
                status_code=502,
            )(scope, receive, send)

        resp_headers: list[tuple[str, str]] = []
        location_rewritten = False
        for k, v in upstream_resp.headers.multi_items():
            if k.lower() in HOP_BY_HOP:
                continue
            if k.lower() == "location" and not is_mcp:
                if v.startswith(self.upstream):
                    v = "/finance" + v[len(self.upstream) :]
                elif v.startswith("/") and not v.startswith("/finance"):
                    v = "/finance" + v
                location_rewritten = True
            resp_headers.append((k, v))
        _ = location_rewritten

        content = upstream_resp.content
        content_type = upstream_resp.headers.get("content-type", "")

        if not is_mcp and "text/html" in content_type:
            html = content.decode("utf-8", errors="replace")
            html = html.replace('href="/static/', 'href="/finance/static/')
            html = html.replace('src="/static/', 'src="/finance/static/')
            html = html.replace('href="/methodology"', 'href="/finance/methodology"')
            html = html.replace('href="/docs"', 'href="/finance/docs"')
            content = html.encode("utf-8")

        response = Response(
            content=content,
            status_code=upstream_resp.status_code,
        )
        for k, v in resp_headers:
            response.headers.append(k, v)
        await response(scope, receive, send)
