# Repository Guidance & Shared Skills Bridge

## Service Boundary

`ngrok-reverse-proxy` is a shared local edge reverse proxy and `ngrok` tunnel supervisor serving multiple downstream loopback applications (currently `PersonalAssistant` on `/` & `/mcp`, and `Structural Evaluation Engine` on `/finance/*` & `/finance/mcp`). Keep proxy routing, tunnel supervision, and quota/auth middleware decoupled from downstream application business logic.

## Skills Checkout & Repository Workflow

Before project work, refresh the `skills/` checkout safely and resume this project's persistent `project/ngrok-reverse-proxy` branch there for contributions. For ordinary work, apply only guidance present in the approved `main` revision recorded by this project (`main@a4ee956410b036f82fad4fdaf928a000b62a0241` in `docs/README.md`); treat branch-only changes as proposals. Use `skills/README.md` to select relevant guidance and load only the selected `SKILL.md` plus task-triggered references. Use `skills/project-lifecycle-governance/` for the canonical project records, incremental commits, and evidence standards. After material work, capture generalizable lessons on the same skills branch; keep project-only rules in this repository's own `docs/project-rules.md`. Record this project's approved skills baseline in `docs/README.md` and the shared adoption register (`skills/governance/project-adoptions.md`).
