# Job Search Command Center

![Python 3.10+ (Zero Dependencies)](https://img.shields.io/badge/Python-3.10%2B%20stdlib%20only-3776AB?logo=python&logoColor=white)
![Automated Checks](https://img.shields.io/badge/Checks-99%2B%20(57%20Unit%20%C2%B7%2035%20AI%20Evals%20%C2%B7%207%20E2E)-2EA043)
![Release v1.0.0](https://img.shields.io/badge/Release-v1.0.0-0969DA)
![License: MIT](https://img.shields.io/badge/License-MIT-blue)

A **local-first, zero-dependency job search workbench, resume tailoring engine, Passion Job Scout, Multi-Round Interview Hub, and configurable State Unemployment Work Search tracker** — built cleanly with Python 3 standard library and vanilla HTML/CSS/JS so it runs out of the box with no `pip install` or virtual environment required.

> ### How It's Guardrailed & Tested (AI-Assisted Engineering Standard)
> Built to demonstrate production-grade software quality when integrating AI into real workflows:
> - **Deterministic-First, AI-Optional Core:** Every feature runs 100% deterministically in pure Python stdlib. Optional local AI CLIs (`agy`, `claude`, `gemini`) are strictly additive, sandboxed in an empty temp directory, protected by **quota-aware cooldown backoff**, and fall back automatically on any error.
> - **Anti-Hallucination & Prompt-Injection Guardrails:** AI-tailored resumes are programmatically validated against canonical `master/master-resume.md` (`_validate_tailored_resume` rejects fabricated employers or dropped sections). Untrusted job descriptions and emails are XML-fenced and scrubbed for PII/secrets; the app **never** auto-submits applications or sends outbound emails autonomously.
> - **5-Layer Test Pyramid & Negative Testing (99+ automated checks):** **57** security, negative-path & core unit tests (`tests/test_core.py`) · **35** offline AI guardrail & pipeline-poisoning evals (`tests/test_ai_guardrails.py`) · **7** isolated Playwright Chromium E2E flows including negative API/upload/traversal specs (`tests/e2e/dashboard.spec.js`) · static syntax & secret-hygiene scans — enforced via `.githooks/pre-commit`, GitHub Actions CI, and a live in-app **Run Quality Gates Now** button.
> - **Leadership & Governance Docs:** Read [`CLAUDE.md`](CLAUDE.md) (AI agent context & guardrails), [`docs/AI_ENGINEERING_PLAYBOOK.md`](docs/AI_ENGINEERING_PLAYBOOK.md), and [`docs/TEST_STRATEGY.md`](docs/TEST_STRATEGY.md).

![Guided Setup Wizard & Resume Importer](docs/screenshots/setup-wizard.png)

---

## Features at a Glance

- **Built-In 5-Step Guided Setup Wizard**: Upload your existing **`.pdf` or `.docx` resume** to convert it locally into ATS-friendly Markdown with live side-by-side preview, auto-fill your profile, customize role tracks, pick your state work-search agency, and wire optional integrations.
- **Role-Specific Resume Tailoring & Pure-Python PDF/DOCX Exports**: Automatically selects the highest-matching track (`master/tracks/*.md`), calculates ATS keyword fit scores, scrapes structured job postings across **Ashby, Greenhouse, Lever, Workable, Workday, Paycor, and BambooHR**, and generates `.docx` + `.pdf` resumes and cover letters per application.
- **Passion Job Scout & Feedback Loop**: Scans public ATS boards (**Greenhouse**, **Ashby**, **Lever**, **Workable**, **Rippling**, **SmartRecruiters**, **BambooHR**) plus open remote job boards (**Remotive**, **Jobicy**, **Arbeitnow**, **We Work Remotely**), scores roles on both **Skill Fit** and **Domain Passion Fit**, and tunes future results from thumbs-up / thumbs-down feedback.
- **Full Pipeline, Multi-Round Interview Hub & STAR Story Bank**: Tracks every application stage (`Saved`, `Tailoring`, `Ready to Apply`, `Applied`, `Recruiter Screen`, `Interviewing`, `On Hold`, `Offer`, `Rejected`, `Archived`) with auto-completing past interview rounds, `interview-prep.md` packets, grounded Q&A drafting, company domain/logo resolution, and velocity analytics.
- **Automated Log Auditing & Self-Triage**: Incremental server log auditor (`scripts/log_auditor.py`) tracks recurring warnings/errors into Markdown bug reports with optional twice-daily root-cause reviews via `launchd`.
- **Configurable State Unemployment Work Search Reports**: Built-in presets for **Generic / Any State**, **Utah (DWS)**, **California (EDD)**, **Texas (TWC)**, **New York (DOL)**, **Colorado (CDLE)**, and **Washington (ESD)**, plus custom portal URL and weekly quota configuration.

![Pipeline & Velocity Analytics](docs/screenshots/pipeline.png)

---

## Quick Start (2 Minutes)

### Prerequisites
- **Python 3.10+** (standard library only — zero `pip` packages required)
- **Google Chrome** (optional, recommended for crisp print-to-PDF exports; automatically falls back to pure-Python PDF generation if not installed)
- **Git** (optional, for version control)

### 1. Clone & Start the Server
```bash
git clone https://github.com/YOUR_GITHUB_USER/job-search-starter.git
cd job-search-starter
python3 dashboard/server.py
```

Open **[http://localhost:8080](http://localhost:8080)** in your browser. On first launch with placeholder files, the **Welcome & First-Run Setup Modal** opens automatically with a 5-item checklist, a quick PDF/DOCX resume drop zone, and a full breakdown of built-in privacy & AI guardrails (you can also click the **Setup** tab anytime).

To run on a custom port or without background auto-polling threads:
```bash
PORT=8088 JOBSEARCH_NO_BG=1 python3 dashboard/server.py
```

---

## Step-by-Step Setup & Configuration Guide

You can configure everything **through the browser UI (Setup tab)** or directly by editing the JSON/Markdown files in your local repo.

### Step 1 — Configure Your Profile, Target Roles & Standard Answers (`master/profile.json`)
In **Setup -> Step 1** (or by editing `master/profile.json` directly):
1. Fill in `candidate`:
   - `name`, `email`, `phone`, `location` (used on resumes, cover letters, export filenames, and local metro job filtering), `linkedin`, `github`, `portfolio`.
2. Update `search_preferences`:
   - `target_roles` (e.g. `["Staff SRE / CloudOps Engineer", "Quality Engineering Lead", "Solutions Engineer"]`) — also powers the LinkedIn Profile Optimizer & Saved Search generators.
   - `locations`, `work_arrangements`, `min_base_salary`, and `industries_of_interest`.
3. Update `standard_application_answers`:
   - `work_authorization`, `requires_sponsorship`, `willing_to_relocate`, `earliest_start_date` (available for 1-click copy on application forms).

---

### Step 2 — Import or Edit Your Master Resume (`master/master-resume.md`)
In **Setup -> Step 2**:
1. **Upload an existing resume (`.pdf`, `.docx`, `.md`, `.txt`, or `.rtf`)**:
   - Drag and drop your file into the upload box. Everything is parsed **100% locally** in Python (`scripts/resume_importer.py` — no files are ever sent to external services).
   - Review the **live formatted Markdown preview** side by side with the raw Markdown editor.
   - Click **Auto-Fill Profile Details in Step 1** if your name, email, phone, location, LinkedIn, or GitHub were detected automatically.
2. **Or edit `master/master-resume.md` directly**:
   - Replace the placeholder template with your canonical Markdown resume, including metrics, tools, and verified employers.
   - Use two-line role headers inside `## Professional Experience` so ATS validation and dynamic tailoring detect every role and employer accurately:
     ```markdown
     ### Staff Reliability Engineer | Example Corp – Remote
     2023 – Present
     ```
3. Click **Save & Build PDF/DOCX** to write `master/master-resume.md` and generate `<Your_Name>_Master_Resume.pdf` and `.docx` under `master/exports/`.

---

### Step 3 — Customize Role Tracks (`master/tracks/*.md`) & Cover Letter Template
In **Setup -> Step 3** (or under `master/tracks/` and `master/cover-letter-template.md`):
1. Edit the starter role tracks or click **+ Create Track from Master** to create specialized resumes for each job family you target (for example:
   - `sre-cloudops-resume.md`
   - `qa-release-leadership-resume.md`
   - `edtech-integration-resume.md`
   - `director-of-tech-resume.md`
   or any custom slug like `solutions-architect-resume`).
2. Edit **`master/cover-letter-template.md`** for your baseline voice and structure.
3. **How Automatic Track Selection Works**: Whenever you add a new job (or run Passion Job Scout), `scripts/job_manager.py` compares the Job Description against `master/master-resume.md` and every file in `master/tracks/*.md`, automatically selects the closest track, and calculates your **ATS Keyword Fit Score (`0–100%`)**.

---

### Step 4 — Passion Job Scout, Interests & State Work Search Reporting

![Passion Job Scout & Watchlist](docs/screenshots/passion-scout.png)

#### Passion Job Scout (`Discover -> Interests & Watchlist`)
- Set your **Career North Star**, **Preferred Role Archetypes**, **Minimum Base Salary**, and **Excluded Industries**.
- Configure weighted **Interest Domains** (`weight: 1–5`) and add any company public ATS board (**Greenhouse**, **Ashby**, **Lever**, **Workable**, **Rippling**, **SmartRecruiters**, **BambooHR**) to your **Watchlist**.
- Use the thumbs-up / thumbs-down buttons on discovered jobs to tune future scoring.

#### State Unemployment Work Search Report (`Work Search -> Configure State Agency`)

![Configurable Work Search & Audit Report](docs/screenshots/work-search-report.png)

- In **Work Search -> Configure State Agency** (or **Setup -> Step 4**), choose a built-in preset (**Generic / Any State**, **Utah DWS**, **California EDD**, **Texas TWC**, **New York DOL**, **Colorado CDLE**, **Washington ESD**) or enter your own agency name, portal URL, and weekly contacts quota.
- Weekly Sunday–Saturday claim cards, 1-click copy fields, CSV exports, and printable audit packets update dynamically.

---

### Step 5 — Optional Integrations (Slack, Gmail/Drive, Local AI CLI)

Everything works completely locally with zero integrations. Enable any of the following in **Setup -> Step 5** whenever you are ready:

#### A. Slack Webhook URL & Automated Alerts
1. Visit [api.slack.com/apps](https://api.slack.com/apps) -> **Create New App** -> **From scratch** (e.g. "Job Search Alerts").
2. Open **Incoming Webhooks** -> toggle **Activate Incoming Webhooks** to **On**.
3. Click **Add New Webhook to Workspace**, pick a private channel (such as `#job-search`), and click **Allow**.
4. Copy the generated `https://hooks.slack.com/services/...` URL.
5. Paste it into **Setup -> Step 5A -> Slack Webhook URL**, choose your Gmail auto-poll interval (`5`, `10`, `15`, or `30` min), and click **Save & Test** to confirm delivery.
   - Enables instant notifications for new recruiter replies, interview invitations, confirmations, and rejections, plus optional daily morning Passion Scout digests.

#### B. Gmail Auto-Poller & Two-Way Google Drive Sync (`scripts/GoogleDriveBridge.gs`)
1. Open [script.google.com](https://script.google.com) -> **+ New project**.
2. In **Setup -> Step 5B**, click **Copy `scripts/GoogleDriveBridge.gs` Code** (or copy `scripts/GoogleDriveBridge.gs` from disk), paste it into `Code.gs`, and press **Cmd+S** / **Ctrl+S**.
3. Click **Deploy** -> **New deployment** -> click the gear icon next to *Select type* -> choose **Web app**.
4. Set **Execute as**: `Me` and **Who has access**: `Anyone` (strictly protected because the unique deployment token URL stays private on your machine).
5. Click **Deploy**, grant the requested Google Drive & Gmail permissions, and copy the Web App URL (`https://script.google.com/macros/s/.../exec`).
6. Paste the URL into **Setup -> Step 5B -> Apps Script Web App URL** (optionally add your Master Google Doc URL/ID and Drive Folder ID) and click **Save Gmail / Drive Bridge Settings**.

#### C. Local AI CLI (`agy`, `claude`, or `gemini`) & Safety Guardrails
- **Zero-API Default**: If no AI CLI is installed (or if you select **Deterministic Only** in **Setup -> Step 5C**), resume tailoring, cover letters, ATS scoring, company research, and Q&A crafting run 100% deterministically in pure Python.
- **Optional Local CLI Integration (`agy`, `claude`, or `gemini`)**:
  - Install Antigravity CLI (`agy`), [Claude Code](https://docs.anthropic.com/en/docs/claude-code) (`claude`), or [Gemini CLI](https://github.com/google-gemini/gemini-cli) (`gemini`) and authenticate locally.
  - Configure preference (`Auto`, `Claude CLI`, `Gemini CLI`, or `Deterministic Only`) in **Setup -> Step 5C** (stored in `master/profile.json -> ai_settings`).
  - **Quota-Aware Backoff**: If a local CLI reports quota exhaustion (`Resets in ...`), the runner records a cooldown and automatically routes callers to deterministic fallbacks until reset.
- **Privacy & Anti-Hallucination Guardrails**:
  - **No auto-submission or autonomous emails**: The system never submits forms or sends emails on your behalf unless you explicitly click Send/Draft.
  - **Canonical employer validation**: AI-tailored resumes are programmatically checked against `master/master-resume.md` (`_validate_tailored_resume`) — if an AI draft invents or drops employers/sections, it is rejected and falls back cleanly to deterministic tailoring.
  - **Untrusted job text sandboxing**: External job descriptions scraped from public boards are scrubbed and fenced before AI analysis so prompt injections cannot inspect local profile/resume files or trigger write actions.

#### D. Optional 24/7 macOS Service (`launchd`) & Remote Access (Tailscale + Google OAuth)
- Keep the dashboard, Gmail poller, and twice-daily log auditor running continuously on macOS login using the bundled `launchd` templates (`scripts/com.jobsearch.commandcenter.plist` and `scripts/com.jobsearch.commandcenter.bugreview.plist`):
  ```bash
  ./scripts/service.sh install
  ./scripts/service.sh status
  ```
- For secure remote access from mobile or another device, expose `http://localhost:8080` over a private Tailscale tailnet and drop your OAuth credentials + `ALLOWED_EMAIL` into `tracker/google_oauth_client.json` to enable signed session cookie login.

---

## Repository Layout

```text
job-search-starter/
├── CLAUDE.md                                 # AI coding agent context layer, security invariants & quality gates
├── docs/
│   ├── AI_ENGINEERING_PLAYBOOK.md            # AI governance, anti-hallucination, fencing & quota backoff playbook
│   ├── TEST_STRATEGY.md                      # Risk-based 5-layer test strategy, negative testing & release exit criteria
│   └── screenshots/                          # UI & quality-gate showcase screenshots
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
├── master/
│   ├── master-resume.md                      # Your canonical Markdown resume
│   ├── cover-letter-template.md              # Baseline cover letter template
│   ├── profile.json                          # Candidate profile, state UI settings, Passion Scout & AI config
│   └── tracks/                               # Specialized Markdown resume tracks per target role
├── applications/                             # Per-job workspaces (tailored docs, timelines, exports)
├── tests/
│   ├── test_core.py                          # 57 stdlib unit & negative tests (security boundaries, corrupt uploads, hostile URLs, ATS)
│   ├── test_ai_guardrails.py                 # 35 offline AI evals (anti-hallucination, injection, false-positive guards, quota backoff)
│   └── e2e/
│       ├── ephemeral_server.py               # Isolated temp-dir test server launcher for E2E
│       └── dashboard.spec.js                 # 7 Playwright headless Chromium E2E & negative-security specs
├── .githooks/
│   └── pre-commit                            # Fast pre-commit quality gate (<3s)
├── .github/workflows/
│   └── ci.yml                                # GitHub Actions CI (unit + AI evals + Playwright E2E)
├── package.json
├── playwright.config.js
└── tracker/                                  # Local applications.json & tracker.csv state
```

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

### Real Defects Caught & Prevented by Automated Gates

- **AI employer hallucination fallback:** Offline guardrail evals verify `_validate_tailored_resume()` rejects any AI draft that invents an employer or drops a required section and falls back cleanly to deterministic tailoring.
- **Corrupt `.docx` silent import (caught by Negative Test #2):** Feeding a corrupt non-ZIP `.docx` previously fell through macOS `textutil` and returned `ok: True` with garbage text; caught immediately and fixed with a `zipfile.is_zipfile()` gate in `scripts/resume_importer.py`.
- **Conditional `"If not, ..."` false-positive rejections (caught by Negative Test #4):** Confirmation emails containing *"If not, we will not be moving forward..."* were flagged as rejections deterministically; fixed in `_strip_conditional_disclaimers()` (`scripts/gmail_sync.py`).
- **AI CLI quota exhaustion storms:** When a local AI CLI hits individual quota limits (`Resets in ...`), `note_ai_cli_error()` records a shared cooldown so all callers degrade cleanly to deterministic mode instead of looping or flooding bug logs.

---

## Security, Privacy & Quality Engineering Gates

![Quality Engineering, Automated Testing & Release Gates](docs/screenshots/quality-gates.png)

- **Loopback & Same-Origin Enforcement**: Binds strictly to `127.0.0.1`, sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Permissions-Policy`, disables wildcard CORS (`*`), and blocks cross-origin `POST` requests (HTTP `403`).
- **Allowlisted Static Exports**: `/files/` only resolves inside `master/exports/`, `tracker/reports/`, and `applications/<slug>/exports/` via `Path.is_relative_to()` with strict file-extension filtering — `tracker/*.json`, OAuth credentials, and session signing keys are never exposed.
- **SSRF & Webhook Validation**: Outbound URL scrapers reject loopback, private, link-local (`169.254.169.254`), and `.local`/`.internal` targets; Slack webhook settings require `https://hooks.slack.com/...`.
- **AI Sandboxing & Canonical Anti-Hallucination**: External job text and emails are XML-fenced and scrubbed for prompt injections; optional local AI tailoring validates employers strictly against `master/master-resume.md`; zero autonomous applications or outbound emails ever happen without user action.

### 5-Layer Test Pyramid & Release Gates

This project treats a personal job-search tool with production quality discipline — practicing what we preach before every commit and merge:

| Layer | Suite / Script | What It Verifies | Command |
| :--- | :--- | :--- | :--- |
| **1. Static & Syntax** | `run_quality_gates.py` (`syntax`) | Python `py_compile` (25 files), inline Dashboard JS & `browser_scout.js` (`node --check`), shell `zsh -n`/`bash -n` | `python3 scripts/run_quality_gates.py --fast` |
| **2. Security, Negative & Core Unit** | `tests/test_core.py` (57 tests) | SSRF IP/hostname blocks, `/files/` traversal allowlist, CSRF origin checks, **negative tests** (malformed/oversized `413` payloads, corrupt binary `.docx`/`.pdf` uploads, broken quota state, hostile URL schemes & upstream 500/timeouts), ATS fit scoring, email & interview parsing | `python3 -m unittest tests/test_core.py -v` |
| **3. AI Guardrail & Adversarial Evals** | `tests/test_ai_guardrails.py` (35 offline evals) | Rejecting fabricated employers & falling back deterministically, XML prompt-injection fencing, PII/secret redaction, **negative pipeline-poisoning guards** (conditional rejection disclaimers, past-employer & newsletter isolation, backward status blocks), quota-aware AI backoff, and global AI CLI opt-out | `python3 -m unittest tests/test_ai_guardrails.py -v` |
| **4. Secret & Hygiene Scan** | `run_quality_gates.py` (`hygiene`) | Scans 35+ code/config files for private keys, Slack webhooks, Apps Script tokens, OAuth secrets, and restricted flags | `python3 scripts/run_quality_gates.py --fast` |
| **5. Browser E2E + Negative Security CI** | `tests/e2e/dashboard.spec.js` (7 Chromium flows) + `.github/workflows/ci.yml` | Launches an **isolated ephemeral temp server** (`ephemeral_server.py`) and drives real Chromium through: first-run setup modal, resume upload -> Markdown preview & profile auto-fill, app CRUD lifecycle, state work-search presets, live in-app gate runner, HTTP CSRF/security headers, and **negative E2E** (empty/malformed JSON `400`, disallowed `.exe` upload `400`, traversal & unknown route `404`) | `npm install && npm run test:e2e` |

### Running Gates Locally, Pre-Commit Hooks & In-App Runner

1. **Fast Pre-Commit / Pre-Merge Gate (<3 seconds, zero dependencies):**
   ```bash
   python3 scripts/run_quality_gates.py --fast
   ```
2. **Enable the Automatic Git Pre-Commit Hook (blocks broken or leaky commits locally):**
   ```bash
   git config core.hooksPath .githooks
   ```
3. **Full Gate + Real Playwright Browser E2E Suite (uses local Chrome on macOS or Chromium in CI):**
   ```bash
   npm install --no-audit --no-fund
   npx playwright install chromium   # skip if Google Chrome is already installed on macOS
   python3 scripts/run_quality_gates.py --with-e2e
   ```
4. **Live In-App Runner:** Open the **Guide** tab inside the running web app and click **Run Quality Gates Now** to execute Layers 1–4 on demand and inspect real-time pass/fail cards.

---

## License

MIT License — see [`LICENSE`](LICENSE) for details.
