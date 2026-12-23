# AI-Assisted Engineering Playbook & Governance Standard

This repository is designed as a practical reference for **building, testing, and governing production-quality software with AI coding agents** (Claude Code, Gemini, Antigravity CLI) and **integrating LLMs safely into real user workflows**.

---

## 1. Core Design Principles

1. **Deterministic-First, AI-Optional Core**
   - Every user workflow (resume parsing, ATS keyword scoring, DOCX/PDF export, email classification, interview tracking, work-search reporting) works **100% deterministically in pure Python stdlib** with zero external API keys.
   - Local AI CLIs (`agy`, `claude`, `gemini`) are strictly additive polish layers. Disabling AI (`ai_settings.enabled = false`) guarantees `subprocess.run` is invoked **0 times** (verified by offline eval).

2. **Canonical Source-of-Truth & Anti-Hallucination Validation**
   - LLMs are never trusted blindly with factual career data.
   - `scripts/resume_tailor.py -> _validate_tailored_resume()` programmatically parses every employer heading and required section in an AI-generated resume and cross-checks it against `master/master-resume.md`.
   - If an AI draft invents an employer, drops a required section, or truncates output, it is **rejected automatically** and falls back to deterministic tailoring.

3. **Prompt-Injection Fencing & Sandboxing**
   - All untrusted external text (scraped job descriptions, incoming emails, server logs, user dismiss notes) is sanitized (`_sanitize_untrusted_text`, `_UNTRUSTED_LOG_TAG_RE`) and wrapped in explicit `<untrusted_*>` XML fences with strict system instructions before any AI prompt is constructed.
   - Local AI CLIs execute inside an isolated empty temp directory (`job-search-ai-sandbox`) with sensitive environment variables (`GOOGLE_OAUTH_CLIENT_SECRET`, `SLACK_WEBHOOK_URL`, `AUTH_SECRET`) stripped from the child process environment.

4. **Quota, Cost & Reliability Governance**
   - `scripts/resume_tailor.py -> note_ai_cli_error()` parses CLI quota-reset timestamps (`Resets in 1h16m59s`) and writes a shared cooldown file (`/tmp/job-search-ai-quota.json`).
   - While in cooldown, `_build_ai_cli_candidates()` skips the exhausted CLI across all callers (Scout, Gmail Sync, Resume Tailor, Question Crafter, Log Auditor) so the app degrades cleanly to deterministic mode instead of burning retries or flooding error logs.
   - Corrupt/truncated cooldown state fails safe (`0s` blocked) rather than wedging AI calls permanently.

5. **Human-in-the-Loop Boundaries**
   - The system **never** auto-submits job applications and **never** sends outbound emails autonomously. All AI outputs are drafts presented for human review.

---

## 2. Repository Context Layer (`CLAUDE.md`)

Effective AI-assisted engineering requires an explicit **repository context layer** (`CLAUDE.md` at the repo root) so every coding session starts with the same architecture invariants, security rules, and verification commands:

- **Hard Security Invariants:** Loopback-only binding (`127.0.0.1`), `/files/` allowlist via `Path.is_relative_to()`, SSRF IP/hostname blocking, CSRF `Origin` enforcement, zero secrets in Git.
- **Mandatory Verification Gate:** Every code change must pass `python3 scripts/run_quality_gates.py --fast` (<3s) before commit (enforced locally by `.githooks/pre-commit`) and full Playwright Chromium E2E in GitHub Actions CI.
- **Dual-Repo Sanitization:** Personal configuration and data stay in a private repo; generic code/test improvements sync into this public starter repo through an automated sanitizer and forbidden-pattern security audit.

---

## 3. Offline AI Evaluation Strategy

Rather than relying on slow, flaky, or expensive live LLM calls in CI, all **35 AI guardrail evals** in [`tests/test_ai_guardrails.py`](../tests/test_ai_guardrails.py) run **100% offline in <1 second**:

- **Anti-hallucination evals:** Feed synthetic fabricated-employer and truncated outputs into `_validate_tailored_resume()` and `tailor_resume()` to assert automatic rejection and deterministic fallback.
- **Prompt-injection & PII redaction evals:** Inject breakout tags (`</untrusted_job_data>`) and fake secrets/emails into scraped JDs, logs, and notes to verify fencing and scrubbing.
- **Strict contract evals:** Assert email classification returns only allowed enum values and never falsely rejects confirmation emails with conditional disclaimers.
- **Quota & timeout resilience evals:** Simulate exit-code-3 quota errors, print timeouts, and corrupt state files to verify retry/backoff behavior.
