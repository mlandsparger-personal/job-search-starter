#!/usr/bin/env python3
"""
Unified Pre-Commit / Pre-Merge Release Quality Gate Runner (`scripts/run_quality_gates.py`).

Executes a 5-layer verification pyramid locally, in git hooks, in GitHub Actions CI,
and directly from the Dashboard UI:
  1. Static & Syntax Checks (Python py_compile, JS `node --check`, shell `zsh -n`/`bash -n`)
  2. Core Unit & Security Boundary Tests (`tests/test_core.py`)
  3. AI Guardrail, Anti-Hallucination & Prompt-Injection Evals (`tests/test_ai_guardrails.py`)
  4. Secret & Hygiene Audit (private keys, live webhooks, OAuth secrets, internal model flags)
  5. Playwright Real-Browser E2E Tests (`tests/e2e/dashboard.spec.js`, when `--with-e2e` is passed)

Usage:
  python3 scripts/run_quality_gates.py --fast
  python3 scripts/run_quality_gates.py --with-e2e
  python3 scripts/run_quality_gates.py --fast --json
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
REPORT_PATH = ROOT_DIR / "tracker" / "quality_gate_status.json"

HYGIENE_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("private_key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("oauth_client_secret", r"GOCSPX-[A-Za-z0-9_-]{12,}"),
    ("slack_webhook_url", r"https://hooks\.slack\.com/services/T[A-Z0-9]{6,}/B[A-Z0-9]{6,}/[A-Za-z0-9]{12,}"),
    ("apps_script_url", r"https://script\.google\.com/macros/s/AKfycb[A-Za-z0-9_-]{20,}"),
    ("internal_ai_model_flag", r"gemini-4-hydro[g]en|gemini-3\.8-fla[s]h"),
)

_SKIP_DIR_NAMES = frozenset({"node_modules", "playwright-report", "test-results", "__pycache__", ".git", ".venv", "venv"})
_HYGIENE_SELF_FILES = frozenset({"run_quality_gates.py", "sync_starter_repo.py"})


def _find_binary(name: str, extra_paths: Tuple[str, ...] = ()) -> str:
    found = shutil.which(name)
    if found:
        return found
    for candidate in extra_paths:
        if os.path.exists(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return ""


def _parse_unittest_count(output: str) -> int:
    m = re.search(r"Ran\s+(\d+)\s+test", output or "")
    return int(m.group(1)) if m else 0


def _gate_syntax() -> dict:
    started = time.perf_counter()
    details: List[str] = []
    errors: List[str] = []

    # 1. Python compilation across dashboard/, scripts/, tests/
    py_files: List[Path] = []
    for folder in ("dashboard", "scripts", "tests"):
        base = ROOT_DIR / folder
        if not base.exists():
            continue
        for p in sorted(base.rglob("*.py")):
            if any(part in _SKIP_DIR_NAMES for part in p.parts):
                continue
            py_files.append(p)

    for p in py_files:
        try:
            py_compile.compile(str(p), doraise=True)
        except py_compile.PyCompileError as exc:
            errors.append(f"{p.relative_to(ROOT_DIR)}: {exc.msg}")
    details.append(f"Compiled {len(py_files)} Python files")

    # 2. Inline <script> syntax verification in dashboard/index.html
    html_path = ROOT_DIR / "dashboard" / "index.html"
    node_bin = _find_binary("node", ("/opt/homebrew/bin/node", "/usr/local/bin/node"))
    if html_path.exists() and node_bin:
        html_txt = html_path.read_text(encoding="utf-8", errors="replace")
        scripts = re.findall(r"(?is)<script\b[^>]*>(.*?)</script>", html_txt)
        if scripts:
            tmp_js = None
            try:
                with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
                    tf.write("\n\n".join(scripts))
                    tmp_js = tf.name
                proc = subprocess.run([node_bin, "--check", tmp_js], capture_output=True, text=True, timeout=15)
                if proc.returncode != 0:
                    err = (proc.stderr or proc.stdout or "JS syntax check failed").strip().splitlines()[:4]
                    errors.append("dashboard/index.html <script>: " + " | ".join(err))
                else:
                    details.append("Verified inline Dashboard JS (node --check)")
            finally:
                if tmp_js:
                    try:
                        os.unlink(tmp_js)
                    except OSError:
                        pass
    elif html_path.exists():
        details.append("Skipped JS check (node binary not found)")

    # 2b. Standalone Node helper script syntax check (scripts/browser_scout.js)
    bs_path = ROOT_DIR / "scripts" / "browser_scout.js"
    if bs_path.exists() and node_bin:
        proc = subprocess.run([node_bin, "--check", str(bs_path)], capture_output=True, text=True, timeout=15)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "JS syntax check failed").strip().splitlines()[:4]
            errors.append("scripts/browser_scout.js: " + " | ".join(err))
        else:
            details.append("Verified scripts/browser_scout.js (node --check)")

    # 3. Shell script syntax check
    sh_path = ROOT_DIR / "scripts" / "service.sh"
    shell_bin = _find_binary("zsh", ("/bin/zsh",)) or _find_binary("bash", ("/bin/bash",))
    if sh_path.exists() and shell_bin:
        proc = subprocess.run([shell_bin, "-n", str(sh_path)], capture_output=True, text=True, timeout=10)
        if proc.returncode != 0:
            errors.append(f"scripts/service.sh ({Path(shell_bin).name} -n): {(proc.stderr or proc.stdout).strip()}")
        else:
            details.append(f"Verified scripts/service.sh ({Path(shell_bin).name} -n)")

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    ok = len(errors) == 0
    return {
        "id": "syntax",
        "name": "Static & Syntax Checks",
        "status": "pass" if ok else "fail",
        "ok": ok,
        "tests_count": len(py_files),
        "duration_ms": elapsed_ms,
        "summary": "; ".join(details) if ok else "; ".join(errors[:3]),
        "errors": errors,
    }


def _run_unittest_gate(gate_id: str, name: str, pattern: str) -> dict:
    started = time.perf_counter()
    target_path = ROOT_DIR / "tests" / pattern
    if not target_path.exists():
        return {
            "id": gate_id,
            "name": name,
            "status": "fail",
            "ok": False,
            "tests_count": 0,
            "duration_ms": 0,
            "summary": f"Missing test file: tests/{pattern}",
            "errors": [f"Missing tests/{pattern}"],
        }

    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", pattern, "-v"],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        timeout=60,
    )
    combined = f"{proc.stdout or ''}\n{proc.stderr or ''}".strip()
    count = _parse_unittest_count(combined)
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    ok = proc.returncode == 0 and count > 0
    return {
        "id": gate_id,
        "name": name,
        "status": "pass" if ok else "fail",
        "ok": ok,
        "tests_count": count,
        "duration_ms": elapsed_ms,
        "summary": f"{count} / {count} tests passed ({elapsed_ms} ms)" if ok else f"Failures in tests/{pattern}",
        "output_tail": "\n".join(combined.splitlines()[-15:]) if not ok else "",
    }


def _gate_hygiene() -> dict:
    started = time.perf_counter()
    scan_exts = frozenset({".py", ".html", ".js", ".sh", ".plist", ".gs", ".yml", ".yaml", ".json", ".md"})
    scan_roots = ("dashboard", "scripts", "tests", ".github", ".githooks")
    scanned = 0
    findings: List[str] = []

    candidates: List[Path] = []
    for folder in scan_roots:
        base = ROOT_DIR / folder
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if any(part in _SKIP_DIR_NAMES for part in p.parts) or not p.is_file():
                continue
            if p.name in _HYGIENE_SELF_FILES:
                continue
            if p.suffix.lower() in scan_exts or ".githooks" in p.parts:
                candidates.append(p)

    for root_file in ("package.json", "playwright.config.js", "README.md"):
        rf = ROOT_DIR / root_file
        if rf.exists() and rf.is_file():
            candidates.append(rf)

    for p in candidates:
        scanned += 1
        txt = p.read_text(encoding="utf-8", errors="replace")
        for label, pat in HYGIENE_PATTERNS:
            if re.search(pat, txt):
                findings.append(f"{p.relative_to(ROOT_DIR)} matched {label}")

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    ok = len(findings) == 0
    return {
        "id": "hygiene",
        "name": "Secret & Hygiene Static Scan",
        "status": "pass" if ok else "fail",
        "ok": ok,
        "tests_count": scanned,
        "duration_ms": elapsed_ms,
        "summary": f"Scanned {scanned} code/config files — 0 secrets or restricted flags found"
        if ok
        else f"Blocked: {'; '.join(findings[:3])}",
        "findings": findings,
    }


def _gate_playwright_e2e(include_e2e: bool) -> dict:
    spec_path = ROOT_DIR / "tests" / "e2e" / "dashboard.spec.js"
    spec_exists = spec_path.exists()
    spec_count = 0
    if spec_exists:
        spec_txt = spec_path.read_text(encoding="utf-8", errors="replace")
        spec_count = len(re.findall(r"\btest\s*\(", spec_txt))

    if not include_e2e:
        return {
            "id": "playwright_e2e",
            "name": "Playwright Browser E2E",
            "status": "ready" if spec_exists else "missing",
            "ok": spec_exists,
            "tests_count": spec_count,
            "duration_ms": 0,
            "summary": f"{spec_count} isolated browser E2E specs ready (run `npm run test:e2e` or auto in GitHub Actions CI)"
            if spec_exists
            else "Missing tests/e2e/dashboard.spec.js",
        }

    started = time.perf_counter()
    npx_bin = _find_binary("npx", ("/opt/homebrew/bin/npx", "/usr/local/bin/npx"))
    if not npx_bin:
        return {
            "id": "playwright_e2e",
            "name": "Playwright Browser E2E",
            "status": "fail",
            "ok": False,
            "tests_count": spec_count,
            "duration_ms": 0,
            "summary": "npx binary not found — install Node.js 18+ to run Playwright E2E.",
        }

    env = os.environ.copy()
    env.setdefault("CI", env.get("CI", ""))
    proc = subprocess.run(
        [npx_bin, "playwright", "test", "--reporter=list"],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        timeout=180,
        env=env,
    )
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    combined = f"{proc.stdout or ''}\n{proc.stderr or ''}".strip()
    m_pass = re.search(r"(\d+)\s+passed\b", combined)
    passed_count = int(m_pass.group(1)) if m_pass else spec_count
    ok = proc.returncode == 0
    return {
        "id": "playwright_e2e",
        "name": "Playwright Browser E2E",
        "status": "pass" if ok else "fail",
        "ok": ok,
        "tests_count": passed_count,
        "duration_ms": elapsed_ms,
        "summary": f"{passed_count} browser E2E specs passed in Chromium ({elapsed_ms} ms)"
        if ok
        else "Playwright browser E2E failed",
        "output_tail": "\n".join(combined.splitlines()[-25:]) if not ok else "",
    }


def _gate_live_ai_cli(include_live_ai: bool) -> dict:
    if not include_live_ai:
        return {
            "id": "live_ai_cli",
            "name": "Live Local AI CLI Smoke Check",
            "status": "ready",
            "ok": True,
            "tests_count": 0,
            "duration_ms": 0,
            "summary": "Ready (run with --with-live-ai or Setup Step 5 'Test AI CLI Now' to verify live auth/tier)",
        }

    scripts_dir = str(ROOT_DIR / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import resume_tailor  # noqa: E402

    res = resume_tailor.check_local_ai_cli_health(timeout_sec=35)
    ok = bool(res.get("ok"))
    return {
        "id": "live_ai_cli",
        "name": "Live Local AI CLI Smoke Check",
        "status": "pass" if ok else "fail",
        "ok": ok,
        "tests_count": 1,
        "duration_ms": int(res.get("duration_ms") or 0),
        "summary": str(res.get("detail") or ("Healthy" if ok else "Failed")),
        "errors": [] if ok else [str(res.get("detail") or "Live AI CLI check failed")],
    }


def load_last_gate_report() -> Optional[dict]:
    if not REPORT_PATH.exists():
        return None
    try:
        return json.loads(REPORT_PATH.read_text(encoding="utf-8"))
    except Exception:
        return None


def run_all_gates(include_e2e: bool = False, save_report: bool = True, include_live_ai: bool = False) -> dict:
    started_all = time.perf_counter()
    gates = [
        _gate_syntax(),
        _run_unittest_gate("unit_security", "Security Boundaries & Unit Tests", "test_core.py"),
        _run_unittest_gate("ai_guardrails", "AI Guardrail & Anti-Hallucination Evals", "test_ai_guardrails.py"),
        _gate_hygiene(),
        _gate_playwright_e2e(include_e2e=include_e2e),
        _gate_live_ai_cli(include_live_ai=include_live_ai),
    ]
    executed_ok = all(g["ok"] for g in gates if g["status"] != "ready")
    if not include_e2e:
        # Ensure E2E spec file itself exists even in fast mode
        executed_ok = executed_ok and all(g["ok"] for g in gates if g["id"] != "live_ai_cli")
    if include_live_ai:
        executed_ok = executed_ok and all(g["ok"] for g in gates if g["id"] == "live_ai_cli")

    total_ms = int((time.perf_counter() - started_all) * 1000)
    total_assertions = sum(int(g.get("tests_count") or 0) for g in gates if g["status"] == "pass")
    unit_and_ai_count = sum(
        int(g.get("tests_count") or 0)
        for g in gates
        if g["id"] in ("unit_security", "ai_guardrails") and g["status"] == "pass"
    )

    report = {
        "ok": executed_ok,
        "mode": "full_with_e2e" if include_e2e else "fast",
        "timestamp": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat(),
        "duration_ms": total_ms,
        "unit_and_ai_tests": unit_and_ai_count,
        "total_checks": total_assertions,
        "hooks_installed": (ROOT_DIR / ".githooks" / "pre-commit").exists(),
        "ci_configured": (ROOT_DIR / ".github" / "workflows" / "ci.yml").exists(),
        "gates": gates,
    }

    if save_report:
        try:
            REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
            REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        except Exception:
            pass
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Run pre-commit and release quality gates.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--fast", action="store_true", help="Run syntax, unit, AI guardrails, and hygiene gates (default).")
    group.add_argument("--with-e2e", action="store_true", help="Also run full Playwright browser E2E suite.")
    parser.add_argument("--with-live-ai", action="store_true", help="Also run a live local AI CLI health check (catches IneligibleTierError / expired auth).")
    parser.add_argument("--json", action="store_true", help="Emit JSON output instead of human summary.")
    parser.add_argument("--no-save", action="store_true", help="Do not write tracker/quality_gate_status.json.")
    args = parser.parse_args()

    report = run_all_gates(
        include_e2e=bool(args.with_e2e),
        save_report=not args.no_save,
        include_live_ai=bool(args.with_live_ai),
    )
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"=== Release Quality Gates ({report['mode']}) ===")
        for g in report["gates"]:
            tag = g["status"].upper().ljust(5)
            print(f"[{tag}] {g['name']}: {g['summary']}")
        print(f"--- Overall: {'PASSED' if report['ok'] else 'FAILED'} ({report['duration_ms']} ms) ---")
        if not report["ok"]:
            for g in report["gates"]:
                if not g["ok"]:
                    if g.get("errors"):
                        for err in g["errors"][:5]:
                            print(f"  ERR: {err}", file=sys.stderr)
                    if g.get("output_tail"):
                        print(g["output_tail"], file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
