#!/usr/bin/env python3
"""
Browser-Assisted Job Application Helper.
Generates a one-click autofill packet and optional Playwright script for a given application
so you can pre-fill Greenhouse, Lever, Ashby, and general application portals and review before submitting.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from build_docs import get_candidate_file_prefix

ROOT_DIR = Path(__file__).resolve().parent.parent
PROFILE_PATH = ROOT_DIR / "master" / "profile.json"
APPS_DIR = ROOT_DIR / "applications"


def generate_autofill_snippet(slug: str) -> dict:
    profile = json.loads(PROFILE_PATH.read_text(encoding="utf-8")) if PROFILE_PATH.exists() else {}
    cand = profile.get("candidate", {})
    std_qa = profile.get("standard_application_answers", {})

    app_dir = APPS_DIR / slug
    if not app_dir.exists():
        raise FileNotFoundError(f"Application folder not found: {app_dir}")

    full_name = str(cand.get("name") or "Your Name").strip()
    parts = full_name.split(" ", 1)
    first_name = parts[0]
    last_name = parts[1] if len(parts) > 1 else ""

    prefix = get_candidate_file_prefix()
    resume_pdf = str((app_dir / "exports" / f"{prefix}_Resume.pdf").resolve())
    cover_pdf = str((app_dir / "exports" / f"{prefix}_Cover_Letter.pdf").resolve())
    cover_text = (app_dir / "cover-letter.md").read_text(encoding="utf-8") if (app_dir / "cover-letter.md").exists() else ""

    fields = {
        "first_name": first_name,
        "last_name": last_name,
        "full_name": full_name,
        "email": cand.get("email", ""),
        "phone": cand.get("phone", ""),
        "location": cand.get("location", ""),
        "linkedin": cand.get("linkedin", ""),
        "github": cand.get("github", ""),
        "portfolio": cand.get("portfolio", ""),
        "resume_pdf_path": resume_pdf,
        "cover_letter_pdf_path": cover_pdf,
        "work_authorization": std_qa.get("work_authorization", ""),
        "requires_sponsorship": std_qa.get("requires_sponsorship", "No"),
    }

    js_payload = json.dumps({**fields, "cover_letter_text": cover_text})
    browser_script = f"""// Paste into browser DevTools Console on Greenhouse / Lever / Ashby application page:
(() => {{
  const data = {js_payload};
  const setVal = (el, val) => {{
    if (!el || !val) return;
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set
      || Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value')?.set;
    if (setter) setter.call(el, val);
    else el.value = val;
    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
    el.dispatchEvent(new Event('change', {{ bubbles: true }}));
  }};
  const matchInput = (patterns, val) => {{
    if (!val) return;
    document.querySelectorAll('input, textarea').forEach(el => {{
      const meta = ((el.name || '') + ' ' + (el.id || '') + ' ' + (el.placeholder || '') + ' ' + (el.getAttribute('aria-label') || '')).toLowerCase();
      if (patterns.some(p => meta.includes(p))) setVal(el, val);
    }});
  }};
  matchInput(['first_name', 'firstname', 'first name', 'given-name'], data.first_name);
  matchInput(['last_name', 'lastname', 'last name', 'family-name'], data.last_name);
  matchInput(['full_name', 'fullname', 'your name'], data.full_name);
  matchInput(['email'], data.email);
  matchInput(['phone', 'tel', 'mobile'], data.phone);
  matchInput(['linkedin'], data.linkedin);
  matchInput(['github'], data.github);
  matchInput(['website', 'portfolio'], data.portfolio);
  console.log('Pre-filled standard candidate fields for:', data.full_name);
  console.log('Resume PDF to attach:', data.resume_pdf_path);
  console.log('Cover Letter PDF to attach:', data.cover_letter_pdf_path);
}})();"""

    return {
        "slug": slug,
        "fields": fields,
        "browser_console_script": browser_script,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate browser autofill helper for an application.")
    parser.add_argument("slug", help="Application slug inside applications/")
    args = parser.parse_args()

    packet = generate_autofill_snippet(args.slug)
    print("=== APPLICATION AUTOFILL PACKET ===")
    for k, v in packet["fields"].items():
        print(f"  {k}: {v}")
    print("\n=== BROWSER DEVTOOLS AUTOFILL SCRIPT ===")
    print(packet["browser_console_script"])


if __name__ == "__main__":
    main()
