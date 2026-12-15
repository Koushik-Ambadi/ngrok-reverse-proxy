# Project Tree

Navigation map for material source, configuration, script, test, and documentation paths in `ngrok-reverse-proxy`.

| Path | Responsibility | Principal entry point / interface | Direct upstream inputs | Direct downstream consumers / outputs |
|---|---|---|---|---|
| `src/ngrok_reverse_proxy/config.py` | Environment-backed runtime settings (`ProxySettings`, `get_settings`) | `ProxySettings`, `get_settings()` | `.env`, process environment | `proxy.py`, `tunnel.py` |
| `src/ngrok_reverse_proxy/proxy.py` | Edge HTTP reverse proxy, host allowlist, 31-day `UsageBudget` SQLite guard, payload bounds, selective gzip, `/healthz` | Starlette ASGI app served on `127.0.0.1:8766` | `ngrok` HTTPS tunnel / local HTTP clients, `config.py`, `finance_proxy.py` | `PersonalAssistant` (`127.0.0.1:8767`), `FinanceProxy`, `.runtime/traffic.sqlite3` |
| `src/ngrok_reverse_proxy/finance_proxy.py` | `/finance/*` web & `/finance/mcp` proxy with `pa_dashboard` cookie / Bearer & OAuth SQLite verification, redirect & HTML prefix rewriting | `FinanceProxy` | `proxy.py`, `OAUTH_DB_PATH` (`oauth.sqlite3`) | `Structural Evaluation Engine` Web (`127.0.0.1:8785`) & MCP (`127.0.0.1:8765`) |
| `src/ngrok_reverse_proxy/tunnel.py` | Supervises edge proxy + `.runtime/ngrok/ngrok.exe` with singleton lock, bounded retries, and source-revision reload detection | `python -m ngrok_reverse_proxy.tunnel` | `config.py`, `proxy.py`, `.env`, `routes.json` | Local proxy process, `ngrok.exe` child tree, `.runtime/` logs & status JSON |
| `src/ngrok_reverse_proxy/recovery.py` | Windowless Windows recovery wrapper invoking startup script | `python -m ngrok_reverse_proxy.recovery` | Windows Scheduled Task / Startup shortcut | `scripts/start-proxy.ps1` |
| `scripts/start-proxy.ps1` | Starts/supervises downstream upstreams (`8785`, `8765`) and launches `ngrok_reverse_proxy.tunnel` under singleton lock | PowerShell script | `recovery.py`, `.env`, `D:\STRUCTURAL EVALUATION ENGINE` | Downstream apps & `tunnel.py` |
| `scripts/install-startup.ps1` | Installs non-admin (`RunLevel Limited`) Scheduled Task & Startup shortcut | PowerShell script | Operator invocation | Windows Task Scheduler (`Ngrok Reverse Proxy Recovery`), Startup `.lnk` |
| `routes.json` | Declarative route inventory for primary and sideline upstreams | JSON config | Operator / downstream alignment | `tunnel.py` revision fingerprint, documentation |
| `tests/` | Unit and ASGI integration tests for proxy routing, budget, and tunnel/startup contracts | `tests/test_proxy.py`, `tests/test_tunnel.py` | `pytest` | CI / pre-commit verification |
| `skills/` | Shared reusable agent skills git submodule (`Koushik-Ambadi/skills`) | `skills/README.md` | Upstream `Koushik-Ambadi/skills` | `AGENTS.md`, `.agents/skills.json` |
| `docs/` | Canonical project lifecycle documentation | [docs/README.md](README.md) | Engineering work & decisions | Maintainers & coding agents |
| `.runtime/` (gitignored) | Runtime logs, `traffic.sqlite3`, locks, status JSON, `ngrok.exe` | Local runtime state | `proxy.py`, `tunnel.py`, `start-proxy.ps1` | Local diagnostics only (never committed) |
