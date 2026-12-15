# Documentation Index & Ownership

This repository implements `ngrok-reverse-proxy`, a shared local edge reverse proxy and `ngrok` tunnel supervisor providing ingress, quota protection, and authentication gating for multiple downstream loopback applications.

## Shared skills adoption

- **Shared skills repository**: `https://github.com/Koushik-Ambadi/skills.git` (submodule at `skills/`)
- **Approved baseline**: `main@a4ee956410b036f82fad4fdaf928a000b62a0241`
- **Project contribution branch**: `project/ngrok-reverse-proxy` (proposals only; ordinary work follows approved `main`)
- **Relevant skill areas**: `project-lifecycle-governance`, `mcp-engineering`
- **Exception / compatibility state**: None as of 2026-12-16
- **Shared adoption register**: `skills/governance/project-adoptions.md`

## Canonical record owners

| Responsibility | Owner | State | Notes |
|---|---|---|---|
| Repository entry point | [README.md](../README.md) | Active | Runtime overview and downstream routes |
| Material path map | [project-tree.md](project-tree.md) | Active | Directories, entry points, upstream/downstream edges |
| System architecture & boundaries | [architecture.md](architecture.md) | Active | Ingress, middleware, supervision, and downstream apps |
| Durable local rules | [project-rules.md](project-rules.md) | Active | Service boundary, secrets, startup, Git rules |
| Daily chronology | [2026-12-16.md](history/daily/2026-12-16.md) | Active | Daily work log |
| Binding decisions | `docs/decisions.md` | Not yet created | Create when first cross-cutting ADR is recorded |
| Verification strategy & runs | `docs/testing.md` | Parent-owned (`pyproject.toml`, `tests/`) | `pytest` (10 tests) + `ruff` |
| Known issues | `docs/known-issues.md` | None known as of 2026-12-16 | Create when first deferred defect is logged |
