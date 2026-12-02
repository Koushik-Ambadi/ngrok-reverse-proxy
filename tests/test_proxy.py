"""Tests for edge reverse proxy routing, OAuth/Bearer gating, budget limits, and 502 handling."""

import hashlib
import hmac
import sqlite3
import time
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr
from starlette.applications import Starlette
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Mount
from starlette.testclient import TestClient

from ngrok_reverse_proxy.config import ProxySettings
from ngrok_reverse_proxy.finance_proxy import COOKIE, FinanceProxy
from ngrok_reverse_proxy.proxy import OVERHEAD, UsageBudget, create_proxy_app, public_url

BASE = "https://example.ngrok-free.dev"
PASSWORD = "test-only-private-connection-password"


def make_cookie(password: str) -> str:
    issued = f"{int(time.time())}.testnonce"
    sig = hmac.new(password.encode(), issued.encode(), hashlib.sha256).hexdigest()
    return f"{issued}.{sig}"


@pytest.fixture
def mock_finance_web():
    async def upstream_app(scope, receive, send):
        if scope["type"] != "http":
            return
        path = scope["path"]
        method = scope["method"]
        headers = dict(scope.get("headers", []))

        if path == "/":
            html = (
                "<!doctype html><html><head>"
                '<link rel="stylesheet" href="/static/styles.css">'
                '<script src="/static/app.js"></script>'
                '</head><body><a href="/methodology">Method</a></body></html>'
            )
            return await Response(content=html, media_type="text/html")(scope, receive, send)

        if path == "/static/app.js":
            return await Response(
                content='fetch("/api/portfolios");', media_type="application/javascript"
            )(scope, receive, send)

        if path == "/api/portfolios":
            if method == "GET":
                prefix = headers.get(b"x-forwarded-prefix", b"").decode()
                return await JSONResponse([{"id": "p1", "name": "Main", "prefix": prefix}])(
                    scope, receive, send
                )
            if method == "POST":
                return await JSONResponse({"status": "created"}, status_code=201)(
                    scope, receive, send
                )

        if path == "/redirect-test":
            return await Response(status_code=302, headers={"Location": "/static/test"})(
                scope, receive, send
            )

        return await PlainTextResponse("Not Found", status_code=404)(scope, receive, send)

    return upstream_app


@pytest.fixture
def mock_finance_mcp():
    async def mcp_app(scope, receive, send):
        if scope["type"] != "http":
            return
        if scope["path"] == "/mcp" and scope["method"] == "POST":
            return await JSONResponse(
                {"jsonrpc": "2.0", "result": {"tools": [{"name": "evaluate_structure"}]}, "id": 1}
            )(scope, receive, send)
        return await PlainTextResponse("Not Found", status_code=404)(scope, receive, send)

    return mcp_app


@pytest.fixture
def mock_primary_upstream():
    async def primary_app(scope, receive, send):
        if scope["type"] != "http":
            return
        path = scope["path"]
        headers = dict(scope.get("headers", []))
        if path == "/.well-known/oauth-authorization-server":
            return await JSONResponse(
                {
                    "issuer": BASE,
                    "authorization_endpoint": f"{BASE}/authorize",
                    "client_id_metadata_document_supported": True,
                }
            )(scope, receive, send)
        if path == "/mcp":
            if not headers.get(b"authorization"):
                return await JSONResponse({"error": "Authentication required"}, status_code=401)(
                    scope, receive, send
                )
            return await JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "result": {"tools": [{"name": "coordinator_read_brief"}]},
                    "id": 1,
                }
            )(scope, receive, send)
        if path == "/dashboard/login" and scope["method"] == "POST":
            resp = Response(status_code=303, headers={"Location": "/"})
            resp.set_cookie(COOKIE, make_cookie(PASSWORD), httponly=True, secure=True)
            return await resp(scope, receive, send)
        if path == "/assets/app.js":
            payload = "const x = 1;\n" * 120
            return await Response(content=payload, media_type="application/javascript")(
                scope, receive, send
            )
        if path == "/":
            return await Response(
                content="<html><body>PersonalAssistant</body></html>",
                media_type="text/html",
            )(scope, receive, send)
        return await PlainTextResponse("Not Found", status_code=404)(scope, receive, send)

    return primary_app


def make_dual_finance_client(web_app, mcp_app) -> httpx.AsyncClient:
    web_t = httpx.ASGITransport(app=web_app)
    mcp_t = httpx.ASGITransport(app=mcp_app)

    class DualTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.port == 8765 or ":8765" in str(request.url):
                return await mcp_t.handle_async_request(request)
            return await web_t.handle_async_request(request)

    return httpx.AsyncClient(transport=DualTransport(), follow_redirects=False)


def test_public_url_validation():
    assert public_url(BASE + "/") == BASE
    for invalid in (
        "http://example.ngrok-free.dev",
        BASE + "/mcp",
        "https://evil.example",
        BASE + "?key=secret",
        "https://user:pass@example.ngrok-free.dev",
    ):
        with pytest.raises(ValueError):
            public_url(invalid)


def test_finance_proxy_auth_and_rewriting(mock_finance_web, mock_finance_mcp, tmp_path):
    oauth_db = tmp_path / "oauth.sqlite3"
    token = "valid-oauth-token"
    with sqlite3.connect(oauth_db) as db:
        db.execute("CREATE TABLE oauth_records (kind TEXT, key TEXT, expires REAL)")
        db.execute(
            "INSERT INTO oauth_records VALUES ('access', ?, ?)",
            (hashlib.sha256(token.encode()).hexdigest(), time.time() + 3600),
        )

    client_http = make_dual_finance_client(mock_finance_web, mock_finance_mcp)
    proxy = FinanceProxy(
        upstream="http://127.0.0.1:8785",
        mcp_upstream="http://127.0.0.1:8765",
        password=PASSWORD,
        origin=BASE,
        client=client_http,
        oauth_db_path=oauth_db,
    )
    app = Starlette(routes=[Mount("/finance", app=proxy)])
    with TestClient(app, base_url=BASE) as client:
        assert client.get("/finance/", follow_redirects=False).status_code == 303
        assert (
            client.post(
                "/finance/mcp", json={"jsonrpc": "2.0", "method": "tools/list", "id": 1}
            ).status_code
            == 401
        )
        ok_mcp = client.post(
            "/finance/mcp",
            json={"jsonrpc": "2.0", "method": "tools/list", "id": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert ok_mcp.status_code == 200
        assert ok_mcp.json()["result"]["tools"][0]["name"] == "evaluate_structure"

        client.cookies.set(COOKIE, make_cookie(PASSWORD))
        page = client.get("/finance/")
        assert page.status_code == 200
        assert 'href="/finance/static/styles.css"' in page.text
        redir = client.get("/finance/redirect-test", follow_redirects=False)
        assert redir.headers["location"] == "/finance/static/test"


def test_edge_proxy_routes_primary_finance_budget_and_offline(
    mock_primary_upstream, mock_finance_web, mock_finance_mcp, tmp_path
):
    primary_client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mock_primary_upstream), follow_redirects=False
    )
    finance_client = make_dual_finance_client(mock_finance_web, mock_finance_mcp)
    settings = ProxySettings(
        _env_file=None,
        ngrok_url=BASE,
        ngrok_auth_token=SecretStr("token"),
        mcp_owner_password=SecretStr(PASSWORD),
        runtime_path=str(tmp_path),
    )
    app = create_proxy_app(
        settings,
        primary_client=primary_client,
        finance_client=finance_client,
        root=tmp_path,
    )
    with TestClient(app, base_url=BASE) as client:
        meta = client.get("/.well-known/oauth-authorization-server")
        assert meta.status_code == 200
        assert meta.json()["issuer"] == BASE

        assert client.post("/mcp", json={"method": "tools/list"}).status_code == 401
        pa_mcp = client.post(
            "/mcp",
            json={"method": "tools/list"},
            headers={"Authorization": f"Bearer {PASSWORD}"},
        )
        assert pa_mcp.status_code == 200
        assert "content-encoding" not in pa_mcp.headers
        assert pa_mcp.json()["result"]["tools"][0]["name"] == "coordinator_read_brief"

        asset = client.get("/assets/app.js", headers={"Accept-Encoding": "gzip"})
        assert asset.status_code == 200
        assert asset.headers.get("content-encoding") == "gzip"

        login = client.post("/dashboard/login", follow_redirects=False)
        assert login.status_code == 303
        assert COOKIE in client.cookies

        assert client.get("/").status_code == 200
        assert client.get("/finance/", follow_redirects=False).status_code == 200

    with TestClient(app, base_url="http://127.0.0.1:8766") as local_client:
        hz = local_client.get("/healthz", headers={"X-Local-Health": PASSWORD})
        assert hz.status_code == 200
        assert hz.json()["service"] == "ngrok-reverse-proxy"

    usage = UsageBudget(
        Path(tmp_path) / "traffic.sqlite3", request_limit=100, byte_limit=10_000_000
    )
    assert usage.totals()["requests"] >= 6
    assert OVERHEAD == 8192


def test_primary_upstream_offline_returns_502(tmp_path):
    class OfflineTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

    settings = ProxySettings(
        _env_file=None,
        ngrok_url=BASE,
        mcp_owner_password=SecretStr(PASSWORD),
        runtime_path=str(tmp_path),
    )
    app = create_proxy_app(
        settings,
        primary_client=httpx.AsyncClient(transport=OfflineTransport()),
        finance_client=httpx.AsyncClient(transport=OfflineTransport()),
        root=tmp_path,
    )
    with TestClient(app, base_url=BASE) as client:
        resp = client.post("/mcp", json={"method": "tools/list"})
        assert resp.status_code == 502
        assert resp.json()["upstream_port"] == 8767
