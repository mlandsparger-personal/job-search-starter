# Job Search Command Center

[![Quality Gates & E2E CI](https://github.com/mlandsparger-personal/job-search-starter/actions/workflows/ci.yml/badge.svg)](https://github.com/mlandsparger-personal/job-search-starter/actions/workflows/ci.yml)
![Python 3.10+ (Zero Dependencies)](https://img.shields.io/badge/Python-3.10%2B%20stdlib%20only-3776AB?logo=python&logoColor=white)
![Automated Checks](https://img.shields.io/badge/Checks-99%2B%20(57%20Unit%20%C2%B7%2035%20AI%20Evals%20%C2%B7%207%20E2E)-2EA043)
![Release v1.0.0](https://img.shields.io/badge/Release-v1.0.0-0969DA)
![License: MIT](https://img.shields.io/badge/License-MIT-blue)

A **local-first, zero-dependency job search workbench, resume tailoring engine, Passion Job Scout, Multi-Round Interview Hub, and configurable State Unemployment Work Search tracker** — built with Python 3 standard library and vanilla HTML/CSS/JS to demonstrate **production QA discipline, negative testing, cost control** (deterministic-first fallback + quota-aware backoff), **human-in-the-loop review** (side-by-side preview + thumbs-up/down feedback), and **guardrailed AI-assisted engineering**.

> ### 2-Minute Reviewer Tour (For Hiring Managers & Engineers)
> Skimming without cloning? Start with these 5 artifacts:
> 1. **[`docs/TEST_STRATEGY.md`](docs/TEST_STRATEGY.md)** — Risk-based 5-layer test pyramid, negative/adversarial testing philosophy, zero-flake CI isolation, and release exit criteria.
> 2. **[`docs/AI_ENGINEERING_PLAYBOOK.md`](docs/AI_ENGINEERING_PLAYBOOK.md)** — Deterministic-first architecture, canonical anti-hallucination validation, XML prompt-injection fencing, and quota-aware AI backoff.
> 3. **[`tests/test_ai_guardrails.py`](tests/test_ai_guardrails.py)** — 35 offline adversarial AI evals (<1s runtime, zero live API dependency).
> 4. **[`CLAUDE.md`](CLAUDE.md)** — Reusable context layer & enablement pattern enforcing security invariants and engineering standards so AI-assisted workflows stay auditable across contributors.
> 5. **[`examples/greengrid-energy/`](examples/greengrid-energy/)** — Sanitized sample output (`analysis.md`, `resume.md`, `cover-letter.md`, and `quality-gate-output.txt`) so you can inspect generated artifacts directly on GitHub.

### 27-Second Walkthrough (Workspace Creation + Live Quality Gates)

https://github.com/user-attachments/assets/c68025df-2230-46de-8899-de9f8856d4e1

---

## Architecture, Trust Boundaries & Real Defects Caught

```mermaid
flowchart LR
    subgraph External["Untrusted External Inputs"]
        ATS["ATS URLs & Boards\n(Ashby, Greenhouse, Lever,\nWorkday, BambooHR, Paycor)"]
        MAIL["Gmail / Web Search\n(Recruiter & Status Mail)"]
        UP["User File Uploads\n(PDF, DOCX, MD, TXT)"]
    end

    subgraph Guardrails["Security & AI Guardrail Boundary"]
        SSRF["SSRF & Scheme Validator\n(Blocks loopback, 169.254.169.254,\nfile://, javascript://)"]
        FENCE["XML Prompt-Injection Fence\n+ PII / Secret Scrubber\n+ ZIP/DOCX Magic-Byte Check"]
    end

    subgraph Engine["Local-First Engine (127.0.0.1 · Zero Deps)"]
        DET["Deterministic Python Core\n(ATS Scoring, OOXML DOCX/PDF,\nEmail Classifier, Interview Hub)"]
        AI["Optional Sandboxed Local AI CLI\n(agy / claude / gemini)\n+ Quota-Aware Cooldown Backoff"]
        VAL["Canonical Employer Validator\n(vs. master/master-resume.md)"]
    end

    subgraph Gates["5-Layer Quality Gates (99+ Checks)"]
        CI["Pre-Commit Hook + GitHub Actions CI\n(57 Unit/Negative · 35 AI Evals · 7 Playwright E2E)"]
    end

    ATS --> SSRF --> FENCE
    MAIL --> FENCE
    UP --> FENCE
    FENCE --> DET
    FENCE --> AI --> VAL
    VAL -- "Valid Draft" --> DET
    VAL -- "Hallucination / Quota Error" --> DET
    DET --> CI
```

### Offline AI Eval Scorecard (35 Evals · <1s · Zero Live API Calls)
- **Hallucination & Integrity:** Blocks fabricated employers, dropped required sections, and truncated drafts against canonical `master/master-resume.md` (`_validate_tailored_resume`), falling back deterministically.
- **Prompt Injection & Data Leakage:** Verifies `<untrusted_*>` XML breakout stripping, secret/webhook/PII redaction, and strict enum enforcement across scraped JDs, emails, and logs.
- **Reliability & Pipeline Safety:** Verifies quota-exhaustion cooldown backoff (`Resets in ...`), corrupt quota state fail-open (`0s`), conditional `"If not, ..."` false-positive rejection guards, and global AI opt-out (`0` subprocess calls).

### Observability & AI Instrumentation (`scripts/log_auditor.py`)
- **Per-Invocation Telemetry:** AI runners emit structured log lines tracking elapsed latency, prompt character size, attempt count, `ai_ok` vs. deterministic `fallback` ratios (`[PassionScout Audit] boards=78 ... ai_ok=10/10 fallback=0 duration=68.5s`), guardrail rejections, and quota-cooldown events.
- **Automated Self-Triage:** Incremental watermarked log auditing deduplicates recurring warnings/errors into Markdown bug reports with severity classification (`P1–P3`), reopened counters, and optional twice-daily root-cause reviews.

### Real Defects Caught & Prevented by Automated Gates

- **Python 3.11 f-string compatibility bugs (caught by Multi-Version CI):** Adding Python `3.11` alongside `3.12` in `.github/workflows/ci.yml` immediately caught two PEP 701 f-string syntax errors in `scripts/passion_scout.py` and `scripts/resume_importer.py` — fixed so the repo truly runs cleanly on Python 3.10+.
- **Corrupt `.docx` silent import (caught by Negative Test #2):** Uploading a corrupt non-ZIP `.docx` previously fell through macOS `textutil` and returned `ok: True` with garbage text; fixed with a `zipfile.is_zipfile()` gate in `scripts/resume_importer.py`.
- **Conditional `"If not, ..."` false-positive rejections (caught by Negative Test #4):** Confirmation emails containing *"If not, we will not be moving forward..."* were flagged as rejections deterministically; fixed in `_strip_conditional_disclaimers()` (`scripts/gmail_sync.py`).
- **AI employer hallucination & quota-exhaustion storms:** Offline guardrail evals verify `_validate_tailored_resume()` rejects fabricated employers and falls back deterministically, while `note_ai_cli_error()` enforces a shared cooldown on quota exhaustion (`Resets in ...`) across all callers.

---

## Security, Privacy & 5-Layer Quality Engineering Gates

![Quality Engineering, Automated Testing & Release Gates](docs/screenshots/quality-gates.png)

- **Loopback & Same-Origin Enforcement**: Binds strictly to `127.0.0.1`, sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Permissions-Policy`, disables wildcard CORS (`*`), and blocks cross-origin `POST` requests (HTTP `403`).
- **Allowlisted Static Exports**: `/files/` only resolves inside `master/exports/`, `tracker/reports/`, and `applications/<slug>/exports/` via `Path.is_relative_to()` with strict file-extension filtering — `tracker/*.json`, OAuth credentials, and session signing keys are never exposed.
- **SSRF & Webhook Validation**: Outbound URL scrapers reject loopback, private, link-local (`169.254.169.254`), and `.local`/`.internal` targets; Slack webhook settings require `https://hooks.slack.com/...`.
- **AI Sandboxing & Canonical Anti-Hallucination**: External job text and emails are XML-fenced and scrubbed for prompt injections; optional local AI tailoring validates employers strictly against `master/master-resume.md`; zero autonomous applications or outbound emails ever happen without user action.

### 5-Layer Test Pyramid & Release Gates

| Layer | Suite / Script | What It Verifies | Command |
| :--- | :--- | :--- | :--- |
| **1. Static & Syntax** | `run_quality_gates.py` (`syntax`) | Python `py_compile` (25 files), inline Dashboard JS & `browser_scout.js` (`node --check`), shell `zsh -n`/`bash -n` | `python3 scripts/run_quality_gates.py --fast` |
| **2. Security, Negative & Core Unit** | `tests/test_core.py` (57 tests) | SSRF IP/hostname blocks, `/files/` traversal allowlist, CSRF origin checks, **negative tests** (malformed/oversized `413` payloads, corrupt binary `.docx`/`.pdf` uploads, broken quota state, hostile URL schemes & upstream 500/timeouts), ATS fit scoring, email & interview parsing | `python3 -m unittest tests/test_core.py -v` |
| **3. AI Guardrail & Adversarial Evals** | `tests/test_ai_guardrails.py` (35 offline evals) | Rejecting fabricated employers & falling back deterministically, XML prompt-injection fencing, PII/secret redaction, **negative pipeline-poisoning guards** (conditional rejection disclaimers, past-employer & newsletter isolation, backward status blocks), quota-aware AI backoff, and global AI CLI opt-out | `python3 -m unittest tests/test_ai_guardrails.py -v` |
| **4. Secret & Hygiene Scan** | `run_quality_gates.py` (`hygiene`) | Scans 35+ code/config files for private keys, Slack webhooks, Apps Script tokens, OAuth secrets, and restricted flags | `python3 scripts/run_quality_gates.py --fast` |
| **5. Browser E2E + Negative Security CI** | `tests/e2e/dashboard.spec.js` (7 Chromium flows) + `.github/workflows/ci.yml` | Launches an **isolated ephemeral temp server** (`ephemeral_server.py`) and drives real Chromium through: first-run setup modal, resume upload -> Markdown preview & profile auto-fill, app CRUD lifecycle, state work-search presets, live in-app gate runner, HTTP CSRF/security headers, and **negative E2E** (empty/malformed JSON `400`, disallowed `.exe` upload `400`, traversal & unknown route `404`) | `npm install && npm run test:e2e` |

---

## Features & Visual Preview

- **Built-In 5-Step Guided Setup Wizard**: Local `.pdf`/`.docx` resume converter with live side-by-side Markdown preview, profile auto-fill, role tracks, and state work-search presets.
- **Role-Specific Resume Tailoring & Pure-Python PDF/DOCX Exports**: Automatic track selection, ATS keyword fit scoring, and structured scraping across **Ashby, Greenhouse, Lever, Workable, Workday, Paycor, and BambooHR**.
- **Passion Job Scout & Feedback Loop**: Two-axis (**Skill Fit** + **Domain Passion Fit**) multi-board scanner with thumbs-up / thumbs-down learning rules.
- **Full Pipeline, Multi-Round Interview Hub & STAR Story Bank**: Auto-completing past rounds, `interview-prep.md` kits, grounded Q&A drafting, automatic company domain/logo resolution, and velocity analytics.
- **Automated Log Auditing & Self-Triage**: Incremental server log auditor (`scripts/log_auditor.py`) with Markdown bug tracking and twice-daily root-cause reviews.

![Guided Setup Wizard & Resume Importer](docs/screenshots/setup-wizard.png)
![Pipeline & Velocity Analytics](docs/screenshots/pipeline.png)

---

## Quick Start (2 Minutes)

### Prerequisites
- **Python 3.10+** (standard library only — zero `pip` packages required)
- **Google Chrome** (optional, recommended for crisp print-to-PDF exports; falls back to pure-Python PDF generation automatically)

### Run Locally
```bash
git clone https://github.com/YOUR_GITHUB_USER/job-search-starter.git
cd job-search-starter
python3 dashboard/server.py
```

Open **[http://localhost:8080](http://localhost:8080)**. To run on a custom port or without background auto-polling threads:
```bash
PORT=8088 JOBSEARCH_NO_BG=1 python3 dashboard/server.py
```

### Run Quality Gates & Pre-Commit Hook
```bash
# Fast pre-commit gate (<3s, zero dependencies)
python3 scripts/run_quality_gates.py --fast

# Enable local pre-commit hook
git config core.hooksPath .githooks

# Full Playwright Chromium E2E suite
npm install --no-audit --no-fund
npx playwright install chromium   # skip if Google Chrome is installed on macOS
npm run test:e2e
```

<details>
<summary><strong>Step-by-Step Setup & Optional Integrations Guide (Steps 1–5: Profile, Resume, Tracks, Passion Scout, Slack, Gmail/Drive, Local AI CLI, macOS launchd)</strong></summary>

### Step 1 — Configure Your Profile, Target Roles & Standard Answers (`master/profile.json`)
In **Setup -> Step 1** (or by editing `master/profile.json` directly):
1. Fill in `candidate`: `name`, `email`, `phone`, `location`, `linkedin`, `github`, `portfolio`.
2. Update `search_preferences`: `target_roles`, `locations`, `work_arrangements`, `min_base_salary`, and `industries_of_interest`.
3. Update `standard_application_answers`: `work_authorization`, `requires_sponsorship`, `willing_to_relocate`, `earliest_start_date`.

### Step 2 — Import or Edit Your Master Resume (`master/master-resume.md`)
In **Setup -> Step 2**:
1. Drag and drop `.pdf`, `.docx`, `.md`, `.txt`, or `.rtf` (parsed **100% locally** via `scripts/resume_importer.py`), inspect the live Markdown preview, and click **Auto-Fill Profile Details in Step 1**.
2. Or edit `master/master-resume.md` directly using two-line role headers (`### Role | Company – Remote` followed by dates) so canonical employer validation detects every role accurately.
3. Click **Save & Build PDF/DOCX** to generate exports under `master/exports/`.

### Step 3 — Customize Role Tracks (`master/tracks/*.md`) & Cover Letter Template
Create specialized role tracks in `master/tracks/` and customize `master/cover-letter-template.md`. `scripts/job_manager.py` compares each Job Description against every track and automatically selects the highest-scoring fit (`0–100%`).

### Step 4 — Passion Job Scout & State Work Search Reporting
![Passion Job Scout & Watchlist](docs/screenshots/passion-scout.png)
![Configurable Work Search & Audit Report](docs/screenshots/work-search-report.png)
- Configure weighted **Interest Domains** and public ATS watchlists (**Greenhouse, Ashby, Lever, Workable, Rippling, SmartRecruiters, BambooHR**).
- Choose a built-in State Work Search preset (**Generic / Any State, Utah DWS, California EDD, Texas TWC, New York DOL, Colorado CDLE, Washington ESD**) or custom agency URL and weekly quota.

### Step 5 — Optional Integrations (Slack, Gmail/Drive, Local AI CLI, macOS `launchd`)
- **Slack Webhook:** Paste an Incoming Webhook (`https://hooks.slack.com/services/...`) in **Setup -> Step 5A** for instant status alerts and morning digests.
- **Gmail & Google Drive (`scripts/GoogleDriveBridge.gs`):** Deploy as a personal Google Apps Script Web App (`Execute as: Me`) and paste the URL in **Setup -> Step 5B**.
- **Local AI CLI (`agy`, `claude`, or `gemini`):** Authenticate locally and choose preference (`Auto`, `Claude CLI`, `Gemini CLI`, or `Deterministic Only`) in **Setup -> Step 5C**. Quota exhaustion automatically triggers cooldown backoff to deterministic fallback.
- **24/7 macOS `launchd` Service & Tailscale:** Run `./scripts/service.sh install` to run the dashboard, Gmail poller, and twice-daily log auditor at login. Optionally expose over a private Tailscale tailnet with `tracker/google_oauth_client.json` enabled.

</details>

---

## Repository Layout

```text
job-search-starter/
├── CLAUDE.md                                 # AI coding agent context layer, security invariants & quality gates
├── docs/
│   ├── AI_ENGINEERING_PLAYBOOK.md            # AI governance, anti-hallucination, fencing & quota backoff playbook
│   ├── TEST_STRATEGY.md                      # Risk-based 5-layer test strategy, negative testing & release exit criteria
│   └── screenshots/                          # UI & quality-gate showcase screenshots
├── examples/
│   └── greengrid-energy/                     # Sanitized sample output (analysis, tailored resume, cover letter, gates)
├── dashboard/
│   ├── server.py                             # Stdlib ThreadingHTTPServer, API routes & background pollers
│   └── index.html                            # Command Center SPA (Dark/Light themes, 5-Step Setup Wizard)
├── scripts/                                  # 24 modular scripts & templates (Python stdlib + Node/Playwright helpers)
│   ├── apply_helper.py                       # Browser autofill script & application Q&A packet generator
│   ├── browser_scout.js                      # Headless Playwright scraper for JS-rendered ATS career boards
│   ├── build_docs.py                         # Pure-Python OOXML DOCX & Chrome/fallback PDF exporter
│   ├── company_identity.py                   # Multi-signal company domain & logo resolver (ATS slugs, tenants, web verify)
│   ├── company_researcher.py                 # Live web search & role-aligned talking points generator
│   ├── email_sender.py                       # Recruiter outreach drafter & verified company contact discovery
│   ├── gdrive_sync.py                        # Google Docs / Drive two-way sync helper
│   ├── gmail_sync.py                         # Gmail correspondence classifier (deterministic + AI) & timeline sync
│   ├── interview_engine.py                   # Scheduling link parser, auto-completing rounds, prep kit & reply drafter
│   ├── job_discovery.py                      # Multi-ATS & remote board aggregator (Greenhouse, Ashby, Lever, BambooHR, etc.)
│   ├── job_manager.py                        # Application CRUD, dynamic track loader, ATS fit scorer & timeline engine
│   ├── log_auditor.py                        # Incremental server log auditor, Markdown bug tracker & deep root-cause review
│   ├── passion_scout.py                      # Two-axis (Skill + Passion) job scout, morning digest & feedback loop
│   ├── question_crafter.py                   # Grounded application Q&A & company-specific response drafter
│   ├── resume_importer.py                    # Zero-dependency local PDF/DOCX/MD/TXT -> Markdown converter
│   ├── resume_tailor.py                      # Multi-ATS URL scraper, deterministic/AI tailoring, quota backoff & validator
│   ├── run_quality_gates.py                  # Unified pre-commit / release gate runner & CLI
│   ├── service.sh                            # macOS launchd service & bug-review timer controller
│   ├── slack_notify.py                       # Slack Block Kit alert & digest dispatcher
│   ├── story_bank.py                         # STAR interview story bank & behavioral prep matcher
│   ├── unemployment_report.py                # Configurable state UI work-search & BAM audit generator
│   ├── GoogleDriveBridge.gs                  # Personal Google Apps Script Web App bridge
│   ├── com.jobsearch.commandcenter.plist     # macOS launchd background service template
│   └── com.jobsearch.commandcenter.bugreview.plist  # Twice-daily launchd bug-review timer template
├── master/                                   # Canonical resume, tracks, cover letter template & profile.json
├── applications/                             # Local per-job workspaces (gitignored except .gitkeep)
├── tests/
│   ├── test_core.py                          # 57 stdlib unit & negative tests (security boundaries, corrupt uploads, hostile URLs, ATS)
│   ├── test_ai_guardrails.py                 # 35 offline AI evals (anti-hallucination, injection, false-positive guards, quota backoff)
│   └── e2e/
│       ├── ephemeral_server.py               # Isolated temp-dir test server launcher for E2E
│       └── dashboard.spec.js                 # 7 Playwright headless Chromium E2E & negative-security specs
├── .githooks/pre-commit                      # Fast pre-commit quality gate (<3s)
├── .github/workflows/ci.yml                  # GitHub Actions CI (Py 3.11 & 3.12 + Playwright E2E + job summaries)
├── package.json
├── playwright.config.js
└── tracker/                                  # Local applications.json & tracker.csv state
```

---

## License

MIT License — see [`LICENSE`](LICENSE) for details.
