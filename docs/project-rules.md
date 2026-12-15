# Project-Specific Rules

1. **Service Boundary**: Keep `ngrok-reverse-proxy` strictly responsible for edge routing, tunnel supervision, quota/payload enforcement, and ingress authentication gating. Do not embed downstream application domain logic here.
2. **Credential & Runtime Hygiene**: Never commit `.env`, `.runtime/`, SQLite databases, ngrok binaries, or tokens (`NGROK_AUTHTOKEN`, proxy passwords). Keep `.env.example` sanitized.
3. **Non-Admin Windows Contracts**: Preserve `-RunLevel Limited` (no admin elevation) in startup installation and windowless hidden execution in recovery scripts.
4. **Verification Gate**: Run `.venv\Scripts\python.exe -m pytest -q` and `.venv\Scripts\python.exe -m ruff check src tests` before committing code or config changes.
5. **Incremental Commits**: Commit verified, coherent increments (config alignment, skills/docs updates, routing changes, tests) rather than bundling unrelated changes.
