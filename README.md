# Ngrok Reverse Proxy

Dedicated local edge reverse proxy and `ngrok` tunnel supervisor shared across multiple loopback applications:

- **Default `/` & `/mcp` (`http://127.0.0.1:8767`)**: Forwards `PersonalAssistant` MCP Streamable HTTP, OAuth 2.1 / CIMD metadata/consent routes, `/dashboard/login`, `/v1/*`, `/assets/*`, and web dashboard transparently.
- **Sideline `/finance/*` (`http://127.0.0.1:8785`)**: Proxies the `Modular Finance Analytics Workbench` Portfolio Analytics web dashboard with owner cookie (`pa_dashboard`) verification, same-origin enforcement, redirect rewriting, and HTML asset prefix rewriting.
- **Sideline `/finance/mcp` (`http://127.0.0.1:8765`)**: Proxies the `Modular Finance Analytics Workbench` Market Structure MCP Server gated by Bearer password or PersonalAssistant's SQLite OAuth access token database.

## Runtime Architecture

- Edge HTTP proxy binds `127.0.0.1:8766` and enforces host allowlisting (`TrustedHostMiddleware`), 31-day conservative ngrok quota & rate limits (`BudgetMiddleware` + `.runtime/traffic.sqlite3`), payload bounds (`128 KB` in / `1 MB` out), selective gzip compression (omitting MCP & OAuth JSON payloads), and local-only `/healthz` checks (`X-Local-Health`).
- `ngrok_reverse_proxy.tunnel` supervises the proxy server alongside `.runtime/ngrok/ngrok.exe` without leaking `NGROK_AUTHTOKEN` in process arguments or logs.
- `scripts/install-startup.ps1` installs user-scoped (`-LogonType Interactive -RunLevel Limited`, no admin prompt) recovery via Scheduled Task `Ngrok Reverse Proxy Recovery` and Startup shortcut `Ngrok Reverse Proxy.lnk`.
