# Test Strategy & Quality Engineering Standard

This document defines the risk-based test strategy, negative testing standards, and release exit criteria for **Job Search Command Center**.

---

## 1. Risk-Based 5-Layer Test Pyramid

Every change is verified at the lowest, fastest layer that can catch the defect — reserving browser E2E for real cross-layer integration and security flows:

| Layer | Suite | Count | Runtime | Primary Risk Covered |
| :--- | :--- | :---: | :---: | :--- |
| **1. Static & Syntax** | `scripts/run_quality_gates.py` (`syntax`) | 25 Py + 2 JS + 1 Shell | <1s | Syntax regressions in Python, inline SPA JS, Playwright scripts, and shell tooling |
| **2. Security, Negative & Core Unit** | `tests/test_core.py` | **57 tests** | ~1.3s | SSRF, path traversal, CSRF, oversized/malformed HTTP payloads, corrupt binary uploads, ATS scrapers, fit scoring, state presets |
| **3. Offline AI Guardrail Evals** | `tests/test_ai_guardrails.py` | **35 evals** | ~0.5s | Employer hallucination, prompt-injection fencing, PII/secret redaction, false-positive rejection prevention, quota backoff, AI opt-out |
| **4. Secret & Hygiene Scan** | `scripts/run_quality_gates.py` (`hygiene`) | 35+ files | <0.2s | Accidental commit of OAuth secrets, Slack webhooks, Apps Script tokens, private keys, or personal identifiers |
| **5. Playwright Browser E2E + CI** | `tests/e2e/dashboard.spec.js` | **7 flows** | ~30s | Real Chromium UX, setup wizard, resume upload preview, app CRUD, live in-app gate runner, HTTP security headers & negative API routes |

---

## 2. Negative & Adversarial Testing Philosophy

Happy-path tests prove a feature works when users and upstream APIs behave; **negative tests prove the system stays safe when inputs are hostile, corrupt, or broken**.

Explicit negative coverage includes:
- **HTTP & Input Boundaries:** Malformed JSON (`400`), non-numeric `Content-Length` (`400`), oversized bodies exceeding `MAX_JSON_BODY_BYTES` (`413`), unknown routes (`404`), cross-origin `POST` (`403`), and path-traversal attempts (`../../etc/passwd`, `/files/../../tracker/applications.json` → `404`).
- **Corrupt Files & Broken State:** Corrupt non-ZIP `.docx` uploads, garbage binary `.pdf` files, disallowed `.exe` uploads, and truncated/corrupt quota JSON state files (must fail open to `0s` rather than bricking AI calls).
- **Hostile URLs & Upstream Failures:** Non-HTTP schemes (`file://`, `javascript:`, `ftp://`), loopback/link-local SSRF targets (`127.0.0.1`, `169.254.169.254`), HTML `502` pages returned from JSON ATS endpoints, and `TimeoutError`.
- **Pipeline-Poisoning Guards:** Confirmation emails containing conditional rejection boilerplate (*"If not, we will not be moving forward..."*), past-employer recruiter outreach, retail newsletters, and backward status downgrades (`Interviewing → Applied`).

---

## 3. Zero-Flake CI & Isolation Design

- **Zero External Network in Unit & Eval Suites:** All HTTP/ATS/AI calls are mocked at the boundary in `test_core.py` and `test_ai_guardrails.py`, keeping Layers 1–4 deterministic and under **3 seconds** total.
- **Isolated Ephemeral Server for E2E:** `tests/e2e/ephemeral_server.py` spins up a throwaway temp copy of the app on an ephemeral port with `JOBSEARCH_NO_BG=1`, so Playwright runs never touch local user data or depend on external services.
- **Multi-Version CI & Artifacts:** GitHub Actions (`.github/workflows/ci.yml`) runs Layers 1–4 across Python **3.11 and 3.12**, then executes all 7 Playwright Chromium E2E flows, publishing a live Markdown scorecard to `$GITHUB_STEP_SUMMARY` and uploading the Playwright HTML report artifact.

---

## 4. Release Exit Criteria

A commit or release tag is ready to ship when:
1. `python3 scripts/run_quality_gates.py --fast` passes with **0 failures** and **0 secret/hygiene hits** (enforced locally via `.githooks/pre-commit`).
2. Every bug fix or new ATS/AI integration includes a corresponding regression or negative test.
3. GitHub Actions `Quality Gates & E2E CI` is **100% green** across all Python matrix versions and Playwright E2E specs.
