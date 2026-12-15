# System Architecture

`ngrok-reverse-proxy` provides a single shared public ingress (`ngrok` HTTPS tunnel -> `127.0.0.1:8766`) for multiple independent loopback applications running on the host.

## System Boundaries & Traffic Flow

```text
Internet / MCP Clients
  |  HTTPS (assigned NGROK_URL)
  v
.runtime/ngrok/ngrok.exe  <-- supervised by ngrok_reverse_proxy.tunnel
  |  HTTP -> 127.0.0.1:8766
  v
Edge Reverse Proxy (ngrok_reverse_proxy.proxy)
  |-- TrustedHostMiddleware (allowlisted hostnames)
  |-- BudgetMiddleware (.runtime/traffic.sqlite3: 31-day request & byte caps, per-minute rate limit)
  |-- Payload bounds (128 KB request / 1 MB response) & selective GZipMiddleware
  |-- Local-only /healthz (requires X-Local-Health)
  |
  +--> / & /mcp (default) ---------> PersonalAssistant (127.0.0.1:8767)
  |
  +--> /finance/mcp (FinanceProxy) -> Bearer password or OAuth SQLite check -> Structural Evaluation Engine MCP (127.0.0.1:8765)
  +--> /finance/*   (FinanceProxy) -> pa_dashboard cookie + same-origin check -> Structural Evaluation Engine Web (127.0.0.1:8785)
```

## Key Architectural Properties

1. **Decoupled Service Role**: This repository owns ingress routing, quota protection, TLS/host normalization, and tunnel process supervision. Downstream applications (`PersonalAssistant`, `Structural Evaluation Engine`) remain independent repositories and processes.
2. **Crash-Isolated Supervision**: `scripts/start-proxy.ps1` and `ngrok_reverse_proxy.tunnel` isolate child processes and use a Windows singleton lock (`msvcrt.locking`) so startup/recovery is idempotent.
3. **Secret Hygiene**: `NGROK_AUTHTOKEN` is passed via process environment rather than CLI arguments or logs; `.env` and `.runtime/` are excluded from version control.
4. **Non-Admin Recovery**: `scripts/install-startup.ps1` registers user-scoped recovery (`-LogonType Interactive -RunLevel Limited`).
