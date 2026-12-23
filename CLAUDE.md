# CLAUDE.md — Repository Context & AI Agent Guardrails

This file defines the engineering, security, and quality rules that AI coding agents (Claude Code, Gemini, Antigravity) must follow when working in this repository.

## Architecture Invariants
- **Zero-Dependency Python Core:** Keep `dashboard/server.py` and `scripts/*.py` on Python 3.10+ standard library only (no `pip install` required to run the app).
- **Deterministic-First, AI-Optional:** Every feature must work cleanly when local AI CLIs (`agy`, `claude`, `gemini`) are disabled or unavailable. Never introduce a hard dependency on paid API keys.
- **Human-in-the-Loop Only:** Never add autonomous job submission or autonomous outbound email sending.

## Security & AI Safety Guardrails
- **Loopback & CSRF:** Keep server bound to `127.0.0.1`, preserve security headers (`nosniff`, `DENY`, `no-referrer`), and enforce same-origin checks on all mutating `POST` routes.
- **Static File Allowlist:** `/files/` must only serve allowlisted export paths via `resolve_safe_export_file()` (`Path.is_relative_to()`). Never expose `tracker/*.json`, OAuth credentials, or signing keys.
- **SSRF Protection:** Validate outbound URLs against loopback, private, link-local (`169.254.169.254`), and `.local`/`.internal` targets.
- **Prompt-Injection Fencing & Validation:** Wrap all untrusted external text (job descriptions, emails, logs) in `<untrusted_*>` XML tags, strip secrets from AI subprocess environments, and validate AI-tailored resumes against canonical `master/master-resume.md`.
- **Quota Resilience:** Respect `resume_tailor.note_ai_cli_error()` / `ai_quota_blocked_seconds()` so quota-exhausted CLIs back off cleanly instead of looping.

## Mandatory Quality Gates Before Commit / PR
1. Run fast release gates (<3s):
   ```bash
   python3 scripts/run_quality_gates.py --fast
   ```
2. For UI, server route, or security changes, also run the isolated Playwright E2E suite:
   ```bash
   npm run test:e2e
   ```
3. Every bug fix or new parser/integration must add a unit, negative, or offline AI guardrail test in `tests/test_core.py`, `tests/test_ai_guardrails.py`, or `tests/e2e/dashboard.spec.js`.
