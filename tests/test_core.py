#!/usr/bin/env python3
"""
Automated stdlib unit tests for Job Search Command Center security boundaries,
local resume parsing, ATS fit scoring, and state work-search configuration.

Run:
  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import datetime
import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "scripts"))
import os as _os, tempfile as _tf  # noqa: E402
_os.environ.setdefault("JOB_SEARCH_AI_QUOTA_FILE", str(Path(_tf.gettempdir()) / "job-search-ai-quota-test.json"))
sys.path.insert(0, str(ROOT_DIR / "dashboard"))

import interview_engine  # noqa: E402
from build_docs import build_single_markdown  # noqa: E402
from gmail_sync import (  # noqa: E402
    _extract_custom_job_domain_alias,
    classify_email,
    extract_company_and_role,
    match_email_to_existing_app,
    sync_gmail_inbox,
)
from job_discovery import (  # noqa: E402
    _candidate_ats_slugs,
    _extract_ladders_company_from_url,
    _fetch_browser_scout_jobs,
    _fetch_gmail_job_alerts,
    _fetch_himalayas_jobs,
    _fetch_hn_whoishiring_jobs,
    _fetch_linkedin_guest_jobs,
    _fetch_workingnomads_jobs,
    _fetch_wwr_direct_ats_leads,
    _parse_indeed_alert_email,
    _parse_ladders_alert_email,
    _parse_linkedin_alert_email,
    _parse_ziprecruiter_alert_email,
    _probe_company_ats_jobs,
    get_curated_board_launchers,
    resolve_direct_ats_job,
)
import job_discovery  # noqa: E402
from job_manager import analyze_fit  # noqa: E402
import log_auditor  # noqa: E402
import passion_scout  # noqa: E402
from passion_scout import (  # noqa: E402
    _fetch_board_bamboohr,
    _fetch_board_smartrecruiters,
    _fetch_board_workday,
    _is_valid_ats_token,
    _normalize_ats_token,
    _scrub_pii,
)
import question_crafter  # noqa: E402
from question_crafter import (  # noqa: E402
    _detect_product_audit_target,
    _extract_resume_context,
    _split_inline_context,
    _synthesize_structured_answer,
)
from resume_importer import MAX_UPLOAD_BYTES, import_resume_file  # noqa: E402
import resume_tailor  # noqa: E402
from resume_tailor import tailor_resume_and_cover_letter, validate_public_http_url  # noqa: E402
from server import _is_loopback_origin, resolve_safe_export_file  # noqa: E402
import slack_notify  # noqa: E402
from slack_notify import save_slack_config  # noqa: E402
import story_bank  # noqa: E402
from unemployment_report import STATE_WORK_SEARCH_PRESETS, _sanitize_portal_url  # noqa: E402


class TestSecurityBoundaries(unittest.TestCase):
    def test_resolve_safe_export_file_allowlist_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "master" / "exports").mkdir(parents=True)
            (root / "tracker" / "reports").mkdir(parents=True)
            (root / "applications" / "sample-co" / "exports").mkdir(parents=True)
            (root / "applications" / "sample-co" / "timeline.json").write_text("{}", encoding="utf-8")
            (root / "master" / "profile.json").write_text("{}", encoding="utf-8")
            (root / "tracker" / "auth_secret.key").write_text("secret", encoding="utf-8")

            ok_master = root / "master" / "exports" / "resume.pdf"
            ok_master.write_bytes(b"%PDF-1.4")
            ok_report = root / "tracker" / "reports" / "work_search.csv"
            ok_report.write_text("a,b\n", encoding="utf-8")
            ok_app = root / "applications" / "sample-co" / "exports" / "resume.docx"
            ok_app.write_bytes(b"PK")

            self.assertEqual(resolve_safe_export_file(root, "master/exports/resume.pdf"), ok_master.resolve())
            self.assertEqual(resolve_safe_export_file(root, "tracker/reports/work_search.csv"), ok_report.resolve())
            self.assertEqual(resolve_safe_export_file(root, "applications/sample-co/exports/resume.docx"), ok_app.resolve())

            for blocked in (
                "master/profile.json",
                "tracker/auth_secret.key",
                "applications/sample-co/timeline.json",
                "../etc/passwd",
                "master/exports/../../master/profile.json",
                "/etc/passwd",
                "",
            ):
                self.assertIsNone(resolve_safe_export_file(root, blocked), f"Should block: {blocked}")

    def test_loopback_origin_helper(self) -> None:
        self.assertTrue(_is_loopback_origin("http://localhost:8080"))
        self.assertTrue(_is_loopback_origin("http://127.0.0.1:8088"))
        self.assertFalse(_is_loopback_origin("https://evil.example"))
        self.assertFalse(_is_loopback_origin("javascript:alert(1)"))

    def test_ssrf_url_validator_blocks_internal_targets(self) -> None:
        for bad_url in (
            "file:///etc/passwd",
            "javascript:alert(1)",
            "http://127.0.0.1:8080/api/state",
            "http://localhost/admin",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/internal",
            "http://192.168.1.50/router",
            "https://service.local/secret",
        ):
            with self.assertRaises(ValueError, msg=f"Should block SSRF URL: {bad_url}"):
                validate_public_http_url(bad_url)

        fake_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        with mock.patch("resume_tailor.socket.getaddrinfo", return_value=fake_dns):
            self.assertEqual(
                validate_public_http_url("https://careers.example.org/jobs/123"),
                "https://careers.example.org/jobs/123",
            )

    def test_portal_url_and_slack_webhook_validation(self) -> None:
        self.assertEqual(_sanitize_portal_url("javascript:alert(1)"), "")
        self.assertEqual(_sanitize_portal_url("https://edd.ca.gov/path"), "https://edd.ca.gov/path")
        with self.assertRaises(ValueError):
            save_slack_config(webhook_url="http://evil.example/hook")
        with self.assertRaises(ValueError):
            save_slack_config(webhook_url="https://not-slack.example/services/123")

    def test_ats_token_and_pii_scrubber(self) -> None:
        self.assertTrue(_is_valid_ats_token("grafanalabs"))
        self.assertTrue(_is_valid_ats_token("onxmaps"))
        self.assertFalse(_is_valid_ats_token("../etc/passwd"))
        self.assertFalse(_is_valid_ats_token("bad/token"))
        self.assertFalse(_is_valid_ats_token(""))

        scrubbed = _scrub_pii("Reach Jordan at jordan.taylor@example.org or 555-234-5678.")
        self.assertNotIn("jordan.taylor@example.org", scrubbed)
        self.assertNotIn("555-234-5678", scrubbed)


class TestResumeImporter(unittest.TestCase):
    def test_docx_import_extracts_markdown_and_candidate_metadata(self) -> None:
        sample_md = (
            "# Jordan Taylor\n\n"
            "**Staff Site Reliability Engineer**\n"
            "Austin, TX | 555-321-7890 | jordan.taylor@example.org | https://www.linkedin.com/in/jordantaylor\n\n"
            "## Professional Summary\n\n"
            "Experienced reliability engineer focused on Kubernetes, OpenTelemetry, and CI/CD automation.\n\n"
            "## Professional Experience\n\n"
            "### Staff SRE | Example Cloud – Remote\n"
            "2022 – Present\n\n"
            "- Migrated multi-region observability pipelines to Prometheus and OpenTelemetry.\n"
            "- Automated deployment quality gates, cutting incident recovery time by 45%.\n"
        )
        with tempfile.TemporaryDirectory() as td:
            md_path = Path(td) / "sample.md"
            md_path.write_text(sample_md, encoding="utf-8")
            exports = build_single_markdown(md_path, Path(td) / "out", base_name="Sample")
            docx_bytes = Path(exports["docx"]).read_bytes()

        res = import_resume_file("Sample.docx", docx_bytes, use_ai_polish=False)
        self.assertTrue(res.get("ok"), res)
        self.assertIn("## Professional Experience", res["markdown"])
        self.assertIn("- Migrated multi-region observability", res["markdown"])
        meta = res["detected_candidate"]
        self.assertEqual(meta["name"], "Jordan Taylor")
        self.assertEqual(meta["email"], "jordan.taylor@example.org")
        self.assertEqual(meta["phone"], "555-321-7890")
        self.assertIn("linkedin.com/in/jordantaylor", meta["linkedin"])

    def test_rejects_bad_extension_and_oversized_upload(self) -> None:
        bad_ext = import_resume_file("malware.exe", b"MZ...")
        self.assertFalse(bad_ext["ok"])
        too_big = import_resume_file("huge.txt", b"a" * (MAX_UPLOAD_BYTES + 1))
        self.assertFalse(too_big["ok"])


class TestJobManagerAndWorkSearch(unittest.TestCase):
    def test_analyze_fit_synonym_matching(self) -> None:
        resume = "# Alex\n## Core Competencies\n- Kubernetes (K8s), Terraform, Continuous Integration, Grafana\n"
        jd = "Looking for Senior SRE experienced in Kubernetes, CI/CD pipelines, and Grafana monitoring."
        res = analyze_fit(jd, resume)
        self.assertGreater(res["fit_score"], 50)
        self.assertTrue(any("kubernetes" in k or "ci/cd" in k for k in res["matched_keywords"]))

    def test_state_work_search_presets_complete(self) -> None:
        for code in ("generic", "UT", "CA", "TX", "NY", "CO", "WA"):
            self.assertIn(code, STATE_WORK_SEARCH_PRESETS)
            self.assertGreaterEqual(int(STATE_WORK_SEARCH_PRESETS[code]["weekly_quota"]), 1)

    def test_security_hardening_invariants_present(self) -> None:
        html_txt = (ROOT_DIR / "dashboard" / "index.html").read_text(encoding="utf-8")
        srv_txt = (ROOT_DIR / "dashboard" / "server.py").read_text(encoding="utf-8")
        self.assertIn('rel="noopener noreferrer"', html_txt)
        self.assertNotIn('("Access-Control-Allow-Origin", "*")', srv_txt)
        self.assertNotIn('send_header("Access-Control-Allow-Origin", "*")', srv_txt)

    def test_gmail_workday_and_suffix_matching(self) -> None:
        apps = [
            {
                "slug": "acme-cloud-sre",
                "company": "Acme Cloud",
                "role": "Staff SRE",
                "job_url": "https://boards.greenhouse.io/acmecloud/jobs/12345",
            },
            {
                "slug": "horizon-learning-group-qa-lead",
                "company": "Horizon Learning Group",
                "role": "Quality Integration Lead",
                "job_url": "https://horizonlearning.wd1.myworkdayjobs.com/ext/job/Remote/Quality-Integration-Lead_REQ-100",
            },
        ]
        wd_msg = {
            "id": "wd-msg-1",
            "from": "Horizon Learning Workday <horizonlearning@myworkday.com>",
            "to": "candidate@example.org",
            "subject": "Thank You for Applying!",
            "body": (
                "Thank you for applying for a position with our company.\n"
                "https://horizonlearning.wd1.myworkdayjobs.com/ext\n"
                "Horizon Learning Group · 123 Main St"
            ),
        }
        matched = match_email_to_existing_app(wd_msg, apps)
        self.assertIsNotNone(matched)
        assert matched is not None
        self.assertEqual(matched["slug"], "horizon-learning-group-qa-lead")
        self.assertEqual(classify_email(wd_msg["subject"], wd_msg["from"], wd_msg["body"]), "confirmation")

        unrelated_msg = {
            "id": "wd-msg-2",
            "from": "OtherCo Workday <otherco@myworkday.com>",
            "to": "candidate@example.org",
            "subject": "Thank You for Applying!",
            "body": "Thank you for applying for a position with our company.\nhttps://otherco.wd1.myworkdayjobs.com/careers",
        }
        self.assertIsNone(match_email_to_existing_app(unrelated_msg, apps))

    def test_tailor_uses_passion_profile_and_reorders_personal_projects(self) -> None:
        synthetic_profile = {
            "name": "Jordan Taylor",
            "email": "jordan.taylor@example.org",
            "phone": "555-234-5678",
            "location": "Denver, CO (Remote)",
            "passion_profile": {
                "career_north_star": "Build reliable integrations and quality gates at mission-driven product companies.",
                "domains": [
                    {
                        "id": "dogs-pet-tech",
                        "name": "Dogs & Pet Tech",
                        "weight": 5,
                        "enabled": True,
                        "keywords": ["pet", "veterinary", "animal", "dog", "canine"],
                    },
                    {
                        "id": "rv-camping-outdoor",
                        "name": "RV / Camping / Outdoor",
                        "weight": 5,
                        "enabled": True,
                        "keywords": ["rv", "camping", "campground", "outdoor", "trails"],
                    },
                ],
                "watchlist": [],
            },
        }
        synthetic_resume = (
            "# Jordan Taylor\n\n"
            "**Quality Engineering & Systems Integration Leader**\n"
            "Denver, CO (Remote) | 555-234-5678 | jordan.taylor@example.org\n\n"
            "## Professional Summary\n\n"
            "Quality and integration leader with 12+ years delivering Playwright automation, CI/CD release gates, and customer onboarding.\n\n"
            "## Core Competencies\n\n"
            "- **QA Automation:** Playwright E2E, CI/CD release gates, regression suites\n"
            "- **Integrations:** SaaS customer onboarding, schema mapping, API troubleshooting\n\n"
            "## Professional Experience\n\n"
            "### Lead QA Engineer | Apex Cloud – Remote\n"
            "2021 – Present\n\n"
            "- Led automated release gates and customer integration verification.\n\n"
            "## Key Personal Projects\n\n"
            "### Open Workbench (github.com/example/open-workbench)\n"
            "- Open-source Python career workbench featuring Playwright E2E tests, offline AI guardrail evals, pre-commit gates, and multi-ATS integrations.\n\n"
            "### PawsTransit (pawstransit.example)\n"
            "- Designed and shipped a PWA coordinating volunteer animal shelter rescues and veterinary transport relays.\n\n"
            "## Education & Certifications\n\n"
            "- B.S. Computer Information Systems — State University\n"
        )

        with mock.patch("resume_tailor._load_profile_safe", return_value=synthetic_profile):
            # Case A: QA role at a veterinary/pet company -> prioritizes PawsTransit in resume & cover letter
            pet_res = tailor_resume_and_cover_letter(
                company="VetCare Platform",
                role="QA Lead",
                jd_text="Seeking a QA Lead to protect veterinary practice workflows and pet pharmacy integrations.",
                selected_track="qa-release-leadership-resume",
                base_resume_md=synthetic_resume,
                master_resume_md=synthetic_resume,
                use_ai=False,
            )
            self.assertIn("PawsTransit (pawstransit.example)", pet_res["cover_letter_md"])
            self.assertIn("Dogs & Pet Tech", pet_res["cover_letter_md"])
            self.assertLess(
                pet_res["resume_md"].index("### PawsTransit"),
                pet_res["resume_md"].index("### Open Workbench"),
            )

            # Case B: QA & Agentic AI role -> prioritizes Open Workbench in resume & cover letter
            qa_res = tailor_resume_and_cover_letter(
                company="MetricFlow SaaS",
                role="Lead Quality Engineer",
                jd_text="Own Playwright E2E automation, AI guardrail evals, and CI/CD release gates across our SaaS platform.",
                selected_track="qa-release-leadership-resume",
                base_resume_md=synthetic_resume,
                master_resume_md=synthetic_resume,
                use_ai=False,
            )
            self.assertIn("Open Workbench (github.com/example/open-workbench)", qa_res["cover_letter_md"])
            self.assertLess(
                qa_res["resume_md"].index("### Open Workbench"),
                qa_res["resume_md"].index("### PawsTransit"),
            )

            # Case C: Implementation role in RV/Outdoor domain -> connects RV / Camping / Outdoor passion
            rv_res = tailor_resume_and_cover_letter(
                company="CampTrail Outdoor",
                role="Implementation Manager",
                jd_text="Lead customer onboarding and migrations for RV park and campground reservation operators.",
                selected_track="edtech-integration-resume",
                base_resume_md=synthetic_resume,
                master_resume_md=synthetic_resume,
                use_ai=False,
            )
            self.assertIn("RV / Camping / Outdoor", rv_res["cover_letter_md"])

    def test_question_crafter_extracts_experience_bullets_and_product_audit(self) -> None:
        sample_resume = (
            "# Jordan Taylor\n\n"
            "## Core Competencies\n\n"
            "- **Skill Category Placeholder:** Selenium, Gauge, Jira, Confluence, Postman, Swagger\n\n"
            "## Professional Experience\n\n"
            "### Lead QA Engineer | Apex Cloud – Remote\n"
            "2022 – Present\n\n"
            "- Automated end-to-end API and mobile release gates cutting escaped production defects by 45%.\n\n"
            "## Key Personal Projects\n\n"
            "### PawsTransit (pawstransit.example)\n"
            "- Built GPS route-mapping and offline-first sync PWA for volunteer animal rescues.\n"
        )
        ctx = _extract_resume_context(sample_resume)
        self.assertEqual(len(ctx["bullets"]), 1)
        self.assertNotIn("Skill Category Placeholder", ctx["bullets"][0])
        self.assertIn("Automated end-to-end API", ctx["bullets"][0])
        self.assertEqual(
            _detect_product_audit_target("What are the biggest quality issues with TrailRunner right now?", "Outdoor Co", ""),
            "TrailRunner",
        )
        rec, concise = _synthesize_structured_answer(
            company="Outdoor Co",
            role="QA Automation Engineer",
            question="What are the biggest quality issues with TrailRunner right now?",
            style="both",
            jd_text="Seeking QA Automation Engineer for GPS simulation and CI/CD test automation.",
            matched_keywords=["gps", "ci/cd"],
            resume_text=sample_resume,
            candidate_context="I have no experience with TrailRunner yet — research current issues",
            research_data={
                "mode": "product_audit",
                "product": "TrailRunner",
                "findings": [
                    {"source": "reddit.com", "snippet": "Users report lost runs and broken watch sync after background battery optimization."}
                ],
                "notes": ["[reddit.com] Users report lost runs and broken watch sync."],
            },
            ranked_projects=[
                {"title": "PawsTransit (pawstransit.example)", "relevance_score": 5, "summary": "GPS route-mapping & offline sync"}
            ],
        )
        self.assertIn("Full transparency:", rec)
        self.assertIn("TrailRunner", rec)
        self.assertIn("lost runs and broken watch sync", rec)
        self.assertIn("PawsTransit (pawstransit.example)", rec)
        self.assertIn("TrailRunner", concise)

    def test_gmail_multi_brand_slash_and_domain_matching(self) -> None:
        apps = [
            {
                "slug": "acme-cloud-sre",
                "company": "Acme Cloud",
                "role": "Staff SRE",
                "job_url": "https://boards.greenhouse.io/acmecloud/jobs/12345",
            },
            {
                "slug": "trailmap-summit-qa",
                "company": "TrailMap / Summit",
                "role": "QA Automation Engineer",
                "job_url": "https://www.summitinc.example/openings?gh_jid=999",
            },
        ]
        msg = {
            "id": "gh-multi-1",
            "from": "no-reply@us.greenhouse-mail.io",
            "to": "candidate@example.org",
            "subject": "Thank you for applying to Summit",
            "body": "Thank you for your application for QA Automation Engineer at Summit!",
        }
        matched = match_email_to_existing_app(msg, apps)
        self.assertIsNotNone(matched)
        assert matched is not None
        self.assertEqual(matched["slug"], "trailmap-summit-qa")

    def test_gmail_corporate_descriptor_suffix_and_shared_board_guard(self) -> None:
        apps = [
            {
                "slug": "solaris-innovations-inc-tis",
                "company": "Solaris Innovations Inc.",
                "role": "Technical Integration Specialist",
                "job_url": "https://jobicy.com/jobs/999-technical-integration-specialist",
            },
            {
                "slug": "global-technologies-inc-sre",
                "company": "Global Technologies Inc.",
                "role": "Staff SRE",
                "job_url": "https://boards.greenhouse.io/globaltechnologies/jobs/42",
            },
        ]
        ashby_msg = {
            "id": "ashby-solaris-1",
            "from": "Solaris <no-reply@ashbyhq.com>",
            "to": "candidate@example.org",
            "subject": "Thank you for your application to Solaris",
            "body": (
                "Hi Candidate,\n\n"
                "Thank you for your interest in Solaris! We wanted to let you know we "
                "received your application for Technical Integration Specialist, and we are "
                "delighted that you would consider joining our team."
            ),
        }
        matched = match_email_to_existing_app(ashby_msg, apps)
        self.assertIsNotNone(matched)
        assert matched is not None
        self.assertEqual(matched["slug"], "solaris-innovations-inc-tis")
        self.assertEqual(
            classify_email(ashby_msg["subject"], ashby_msg["from"], ashby_msg["body"]),
            "confirmation",
        )
        self.assertEqual(
            extract_company_and_role(ashby_msg["subject"], ashby_msg["from"], ashby_msg["body"]),
            ("Solaris", "Technical Integration Specialist"),
        )

        over_stripped_msg = {
            "id": "ashby-global-1",
            "from": "Global <no-reply@ashbyhq.com>",
            "to": "candidate@example.org",
            "subject": "Thank you for your application to Global",
            "body": "Thank you for your interest in Global!",
        }
        self.assertIsNone(match_email_to_existing_app(over_stripped_msg, apps))

        for shared_url in (
            "https://jobicy.com/jobs/999-technical-integration-specialist",
            "https://recruiting.paylocity.com/recruiting/jobs/Details/123/Example-Inc/Role",
            "https://acme.applytojob.com/apply/xyz/Role",
        ):
            self.assertEqual(_extract_custom_job_domain_alias(shared_url), [])

    def test_expanded_ats_tokens_and_mocked_fetchers(self) -> None:
        self.assertEqual(
            _normalize_ats_token("workday", "https://acme.wd5.myworkdayjobs.com/en-US/External_Site"),
            "acme:wd5:External_Site",
        )
        self.assertEqual(_normalize_ats_token("smartrecruiters", "AcmeTech"), "AcmeTech")
        self.assertTrue(_is_valid_ats_token("acme:wd1:External", "workday"))
        self.assertTrue(_is_valid_ats_token("AcmeTech", "smartrecruiters"))
        self.assertTrue(_is_valid_ats_token("acmecorp", "bamboohr"))
        for bad_tok, ats in (
            ("../etc/passwd", ""),
            ("bad/token", ""),
            ("acme:wd1:../evil", "workday"),
            ("acme:wd0:site", "workday"),
            ("", "smartrecruiters"),
        ):
            self.assertFalse(_is_valid_ats_token(bad_tok, ats), f"Expected invalid: {bad_tok} ({ats})")

        # Mock SmartRecruiters
        sr_list = {
            "content": [
                {
                    "id": "9001",
                    "name": "Staff Solutions Engineer",
                    "releasedDate": "2026-12-01T10:00:00Z",
                    "location": {"city": "Denver", "region": "CO", "country": "us", "remote": True, "fullLocation": "Remote, US"},
                }
            ]
        }
        sr_detail = {
            "postingUrl": "https://jobs.smartrecruiters.com/AcmeTech/9001-staff-solutions-engineer",
            "jobAd": {
                "sections": {
                    "jobDescription": {"text": "<p>Lead customer integrations and Playwright quality gates. Salary $140,000 - $165,000.</p>"},
                }
            },
        }
        with mock.patch("passion_scout._fetch_json", side_effect=[sr_list, sr_detail]):
            sr_jobs = _fetch_board_smartrecruiters(
                {"company": "AcmeTech", "ats": "smartrecruiters", "token": "AcmeTech", "domain_id": "cloud-devtools"},
                "Cloud & DevTools",
            )
        self.assertEqual(len(sr_jobs), 1)
        self.assertEqual(sr_jobs[0]["role"], "Staff Solutions Engineer")
        self.assertEqual(sr_jobs[0]["salary_range"], "$140,000 - $165,000")
        self.assertIn("Playwright quality gates", sr_jobs[0]["jd_text"])
        self.assertEqual(sr_jobs[0]["job_url"], sr_detail["postingUrl"])

        # Mock BambooHR
        bb_list = {
            "result": [
                {
                    "id": "42",
                    "jobOpeningName": "Implementation Specialist",
                    "isRemote": True,
                    "locationType": "1",
                    "location": {"city": "Remote", "state": "CO", "country": "United States"},
                }
            ]
        }
        bb_detail = {
            "result": {
                "jobOpening": {
                    "description": "<p>Own partner onboarding and API troubleshooting for customers.</p>",
                    "compensation": "$125,000 - $145,000",
                    "datePosted": "2026-12-02",
                    "jobOpeningShareUrl": "https://acmecorp.bamboohr.com/careers/42",
                }
            }
        }
        with mock.patch("passion_scout._fetch_bamboohr_json", side_effect=[bb_list, bb_detail]):
            bb_jobs = _fetch_board_bamboohr(
                {"company": "Acme Corp", "ats": "bamboohr", "token": "acmecorp", "domain_id": "edtech-learning"},
                "EdTech",
            )
        self.assertEqual(len(bb_jobs), 1)
        self.assertEqual(bb_jobs[0]["salary_range"], "$125,000 - $145,000")
        self.assertIn("partner onboarding", bb_jobs[0]["jd_text"])

        # Mock Workday
        wd_list = {
            "total": 1,
            "jobPostings": [
                {
                    "title": "Quality Integration Lead",
                    "externalPath": "/job/Remote/Quality-Integration-Lead_REQ-100",
                    "locationsText": "Remote",
                    "bulletFields": ["REQ-100"],
                }
            ],
        }
        wd_detail = {
            "jobPostingInfo": {
                "title": "Quality Integration Lead",
                "jobDescription": "<p>Build Playwright E2E regression suites. Base pay $135,000 - $155,000.</p>",
                "location": "Remote, US",
                "remoteType": "Remote",
                "startDate": "2026-12-01",
                "jobReqId": "REQ-100",
                "externalUrl": "https://acme.wd1.myworkdayjobs.com/External/job/Remote/Quality-Integration-Lead_REQ-100",
            }
        }
        with (
            mock.patch("passion_scout._post_workday_json", return_value=wd_list),
            mock.patch("passion_scout._fetch_json", return_value=wd_detail),
        ):
            wd_jobs = _fetch_board_workday(
                {"company": "Acme Learning", "ats": "workday", "token": "acme:wd1:External", "domain_id": "edtech-learning"},
                "EdTech",
            )
        self.assertEqual(len(wd_jobs), 1)
        self.assertEqual(wd_jobs[0]["salary_range"], "$135,000 - $155,000")
        self.assertEqual(wd_jobs[0]["location"], "Remote, US")
        self.assertIn("Playwright E2E", wd_jobs[0]["jd_text"])

    def test_himalayas_workingnomads_launchers_and_linkedin_diversity(self) -> None:
        h_payload = {
            "jobs": [
                {
                    "title": "Solutions Engineer",
                    "companyName": "Northstar Cloud",
                    "locationRestrictions": ["United States"],
                    "minSalary": 130000,
                    "maxSalary": 160000,
                    "currency": "USD",
                    "pubDate": 1796256000,
                    "description": "<p>Customer onboarding and observability implementation.</p>",
                    "applicationLink": "https://example.org/jobs/sol-eng",
                },
                {
                    "title": "QA Lead",
                    "companyName": "Global Remote Co",
                    "locationRestrictions": [],
                    "minSalary": None,
                    "maxSalary": None,
                    "currency": None,
                    "pubDate": 1796256000,
                    "description": "<p>Worldwide remote quality assurance leadership.</p>",
                    "applicationLink": "https://example.org/jobs/qa-global",
                },
                {
                    "title": "Site Reliability Engineer",
                    "companyName": "Brazil Only Corp",
                    "locationRestrictions": ["Brazil"],
                    "minSalary": 90000,
                    "maxSalary": 110000,
                    "currency": "USD",
                    "pubDate": 1796256000,
                    "description": "<p>SRE role in Brazil.</p>",
                    "applicationLink": "https://example.org/jobs/br-sre",
                },
            ]
        }
        wn_payload = [
            {
                "url": "https://example.org/wn/1",
                "title": "Staff Implementation Engineer",
                "description": "<p>Lead integrations and remote onboarding.</p>",
                "company_name": "Summit Systems",
                "location": "Europe, the U.S., Canada",
                "pub_date": "2026-12-03T10:00:00Z",
            },
            {
                "url": "https://example.org/wn/2",
                "title": "QA Lead",
                "description": "<p>Europe only testing role.</p>",
                "company_name": "Euro Co",
                "location": "Europe only",
                "pub_date": "2026-12-03T10:00:00Z",
            },
        ]
        with mock.patch("job_discovery._fetch_json", side_effect=[h_payload, h_payload, h_payload]):
            h_jobs = _fetch_himalayas_jobs("")
        self.assertEqual(len(h_jobs), 2)
        self.assertEqual(h_jobs[0]["salary_range"], "$130,000 - $160,000")
        self.assertTrue(all(j["company"] != "Brazil Only Corp" for j in h_jobs))

        with mock.patch("job_discovery._fetch_json", return_value=wn_payload):
            wn_jobs = _fetch_workingnomads_jobs("")
        self.assertEqual(len(wn_jobs), 1)
        self.assertEqual(wn_jobs[0]["company"], "Summit Systems")

        launchers = get_curated_board_launchers()
        cats = {item.get("category") for item in launchers}
        self.assertTrue({"linkedin", "indeed", "ziprecruiter", "niche"}.issubset(cats))
        self.assertTrue(all(str(item.get("url") or "").startswith("https://") for item in launchers))
        self.assertGreaterEqual(sum(1 for item in launchers if item.get("category") == "linkedin"), 5)

        def _make_li_search_html(start_id: int, count: int) -> str:
            cards = []
            for idx in range(count):
                jid = start_id + idx
                cards.append(
                    f'<li><div class="base-card" data-entity-urn="urn:li:jobPosting:{jid}">'
                    f'<h3 class="base-search-card__title">Solutions Engineer {jid}</h3>'
                    f'<h4 class="base-search-card__subtitle">Company {jid}</h4>'
                    f'<span class="job-search-card__location">Remote, United States</span>'
                    f'<a href="https://www.linkedin.com/jobs/view/{jid}">View</a>'
                    f'<time datetime="2026-12-03">Today</time></div></li>'
                )
            return "<ul>" + "".join(cards) + "</ul>"

        class _FakeResp:
            def __init__(self, html_body: str) -> None:
                self._body = html_body.encode("utf-8")

            def read(self) -> bytes:
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        def _fake_urlopen(req, timeout=10):
            url = req.full_url
            if "seeMoreJobPostings" in url:
                if "CloudOps" in url:
                    return _FakeResp(_make_li_search_html(1000, 12))
                return _FakeResp(_make_li_search_html(2000, 12))
            return _FakeResp(
                '<div class="show-more-less-html__markup">Remote US Solutions Engineer leading customer onboarding.</div>'
            )

        with (
            mock.patch("job_discovery.urllib.request.urlopen", side_effect=_fake_urlopen),
            mock.patch("job_discovery.time.sleep", return_value=None),
        ):
            li_jobs = _fetch_linkedin_guest_jobs("", "sre-cloudops-resume")
        li_ids = {j["li_id"] for j in li_jobs}
        self.assertTrue(any(i.startswith("10") for i in li_ids))
        self.assertTrue(any(i.startswith("20") for i in li_ids))
        self.assertGreaterEqual(len(li_ids), 16)

    def test_gmail_classify_role_closed_finalist_rejection_vs_confirmation(self) -> None:
        rej_subj = "Thank you for your interest in Northstar Health!"
        rej_sender = '"Northstar Health" <no-reply@ashbyhq.com>'
        rej_body = (
            "Hi Candidate,\n\n"
            "Thank you for your interest in opportunities with Northstar Health. "
            "We wanted to let you know as soon as possible that the Sr. Reliability Engineer "
            "role is unfortunately no longer available. This position received a significant "
            "amount of interest and the hiring team has recently extended an offer to a finalist.\n\n"
            "Thank you again for your time, and we wish you the absolute best in finding the right opportunity."
        )
        self.assertEqual(classify_email(rej_subj, rej_sender, rej_body), "rejection")

        receipt_subj = "Thank you for your interest in Northstar Health!"
        receipt_sender = '"Northstar Health" <no-reply@ashbyhq.com>'
        receipt_body = (
            "Hi Candidate,\n\n"
            "Thank you for taking the time to apply to Northstar Health! "
            "We received your application and our recruiting team will review your experience. "
            "If you are not selected for this role, keep an eye on our careers page."
        )
        self.assertEqual(classify_email(receipt_subj, receipt_sender, receipt_body), "confirmation")

        followup_subj = "Thank you from Northstar Systems"
        followup_sender = "Recruiter <mail@ats.rippling.com>"
        followup_body = (
            "Hi Candidate,\n\n"
            "Thank you so much for your interest. Unfortunately, the team decided to "
            "move forward with another candidate who was already in final interviews. "
            "We wish you the best of luck with your job search."
        )
        self.assertEqual(classify_email(followup_subj, followup_sender, followup_body), "rejection")

    def test_direct_ats_resolver_hn_harvester_and_xray_launchers(self) -> None:
        slugs = _candidate_ats_slugs("Northstar Labs Inc.", "Learn more at https://northstar.example/careers")
        self.assertIn("northstarlabs", slugs)
        self.assertIn("northstar", slugs)
        self.assertTrue(all(".." not in s and "/" not in s for s in slugs))

        with tempfile.TemporaryDirectory() as td:
            cache_path = Path(td) / "ats_cache.json"
            with mock.patch.object(job_discovery, "ATS_COMPANY_CACHE_PATH", cache_path):
                gh_list_us = {
                    "jobs": [
                        {
                            "id": 777,
                            "title": "Forward Deployed Engineer",
                            "location": {"name": "Remote - US"},
                            "absolute_url": "https://job-boards.greenhouse.io/northstar/jobs/777",
                            "updated_at": "2026-12-06T12:00:00Z",
                        }
                    ]
                }
                gh_detail_us = {
                    "id": 777,
                    "title": "Forward Deployed Engineer",
                    "location": {"name": "Remote - US"},
                    "offices": [{"name": "US"}],
                    "absolute_url": "https://job-boards.greenhouse.io/northstar/jobs/777",
                    "updated_at": "2026-12-06T12:00:00Z",
                    "pay_input_ranges": [{"min_cents": 15000000, "max_cents": 19000000}],
                    "content": "<p>Build integrations and AI workflows for enterprise customers.</p>",
                }

                def _fake_json_us(url: str, timeout: int = 5):
                    if "boards/northstar/jobs/777" in url:
                        return gh_detail_us
                    if "boards/northstar/jobs" in url:
                        return gh_list_us
                    return None

                with mock.patch("job_discovery._fetch_json", side_effect=_fake_json_us):
                    resolved = resolve_direct_ats_job("Northstar", "Forward Deployed Engineer")
                self.assertIsNotNone(resolved)
                assert resolved is not None
                self.assertEqual(resolved["url"], "https://job-boards.greenhouse.io/northstar/jobs/777")
                self.assertEqual(resolved["salary_range"], "$150,000 - $190,000")
                self.assertIn("enterprise customers", resolved["jd_text"])

                # Verify fake-remote listing is rejected when real ATS location is Berlin, Germany
                gh_list_de = {
                    "jobs": [
                        {
                            "id": 888,
                            "title": "QA Lead",
                            "location": {"name": "Berlin, Germany"},
                            "absolute_url": "https://job-boards.greenhouse.io/euroco/jobs/888",
                        }
                    ]
                }

                def _fake_json_de(url: str, timeout: int = 5):
                    if "boards/euroco/jobs/888" in url:
                        return gh_list_de["jobs"][0]
                    if "boards/euroco/jobs" in url:
                        return gh_list_de
                    return None

                with mock.patch("job_discovery._fetch_json", side_effect=_fake_json_de):
                    rejected = resolve_direct_ats_job("Euro Co", "QA Lead")
                self.assertEqual(rejected, {"rejected_location": True})

                # Verify WWR RSS lead radar emits ONLY free direct ATS URLs (never weworkremotely.com)
                rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <item>
    <title>Northstar: Forward Deployed Engineer</title>
    <link>https://weworkremotely.com/remote-jobs/northstar-fde</link>
    <region>Anywhere in the World</region>
    <description>Build customer AI integrations at Northstar.</description>
    <pubDate>2026-12-06</pubDate>
  </item>
  <item>
    <title>UnresolvedCo: Integration Engineer</title>
    <link>https://weworkremotely.com/remote-jobs/unresolvedco-ie</link>
    <region>Anywhere in the World</region>
    <description>Work on APIs.</description>
    <pubDate>2026-12-06</pubDate>
  </item>
</channel></rss>"""

                class _RssResp:
                    def read(self) -> bytes:
                        return rss_xml.encode("utf-8")

                    def __enter__(self):
                        return self

                    def __exit__(self, *_a):
                        return False

                with (
                    mock.patch("job_discovery.urllib.request.urlopen", return_value=_RssResp()),
                    mock.patch("job_discovery._fetch_json", side_effect=_fake_json_us),
                ):
                    radar_jobs = _fetch_wwr_direct_ats_leads("")
                self.assertEqual(len(radar_jobs), 1)
                self.assertTrue(radar_jobs[0]["direct_ats_resolved"])
                self.assertEqual(radar_jobs[0]["url"], "https://job-boards.greenhouse.io/northstar/jobs/777")
                self.assertTrue(all("weworkremotely.com" not in (j.get("url") or "").lower() for j in radar_jobs))

        # Verify HN Who's Hiring parser filters non-US and replies, prefers direct ATS URL
        hn_stories = {"hits": [{"objectID": "99999", "title": "Ask HN: Who is hiring? (December 2026)"}]}
        hn_comments = {
            "hits": [
                {
                    "objectID": "101",
                    "parent_id": 99999,
                    "created_at": "2026-12-01T15:00:00Z",
                    "comment_text": (
                        "Boreal Cloud | Staff Solutions Engineer | REMOTE (US only) | $170k-$200k<p>"
                        "Apply directly at https://jobs.ashbyhq.com/boreal/123"
                    ),
                },
                {
                    "objectID": "102",
                    "parent_id": 101,
                    "created_at": "2026-12-01T16:00:00Z",
                    "comment_text": "Reply comment mentioning Solutions Engineer REMOTE",
                },
                {
                    "objectID": "103",
                    "parent_id": 99999,
                    "created_at": "2026-12-01T17:00:00Z",
                    "comment_text": "EuroTech | Staff SRE | REMOTE (Germany only) | 100k EUR",
                },
            ]
        }
        with mock.patch("job_discovery._fetch_json", side_effect=[hn_stories, hn_comments]):
            hn_jobs = _fetch_hn_whoishiring_jobs("")
        self.assertEqual(len(hn_jobs), 1)
        self.assertEqual(hn_jobs[0]["company"], "Boreal Cloud")
        self.assertEqual(hn_jobs[0]["job_url"], "https://jobs.ashbyhq.com/boreal/123")

        # Verify Direct ATS X-Ray & Hiring.cafe launchers exist
        launchers = get_curated_board_launchers()
        xray_launchers = [item for item in launchers if item.get("category") == "xray"]
        self.assertGreaterEqual(len(xray_launchers), 4)
        self.assertTrue(any("greenhouse.io" in (x.get("url") or "") for x in xray_launchers))
        self.assertTrue(any("hiring.cafe" in (x.get("url") or "") for x in xray_launchers))

    def test_ladders_slug_ats_platforms_and_browser_scout(self) -> None:
        # 1. Verify Ladders company slug extraction & glued suffix candidate generation
        self.assertEqual(
            _extract_ladders_company_from_url(
                "https://www.theladders.com/job/sr-site-reliability-engineer-serve-robotics-virtual-travel_90195960",
                "Sr. Site Reliability Engineer",
                "Remote",
            ),
            "Serve Robotics",
        )
        self.assertEqual(
            _extract_ladders_company_from_url(
                "https://www.theladders.com/job/site-reliability-engineer-ii-akamaitechnologies-virtual-travel_90094407",
                "Site Reliability Engineer II",
                "Remote in Cambridge, MA",
            ),
            "Akamaitechnologies",
        )
        glued_slugs = _candidate_ats_slugs("Akamaitechnologies")
        self.assertIn("akamai", glued_slugs)

        # 2. Verify SmartRecruiters & BambooHR Direct-ATS probing (mocked _fetch_json)
        sr_payload = {
            "content": [
                {
                    "id": "sr-901",
                    "name": "Staff Site Reliability Engineer",
                    "releasedDate": "2026-12-05T10:00:00Z",
                    "location": {"fullLocation": "Remote - US", "remote": True},
                }
            ]
        }
        bamboo_payload = {
            "result": [
                {
                    "id": "88",
                    "jobOpeningName": "Quality Engineering Lead",
                    "isRemote": True,
                    "location": {"city": "", "state": "", "country": "United States"},
                }
            ]
        }
        with mock.patch("job_discovery._fetch_json", return_value=sr_payload):
            sr_jobs = _probe_company_ats_jobs("smartrecruiters", "VertexCloud")
        self.assertIsNotNone(sr_jobs)
        assert sr_jobs is not None
        self.assertEqual(sr_jobs[0]["url"], "https://jobs.smartrecruiters.com/VertexCloud/sr-901")
        self.assertTrue(sr_jobs[0]["is_remote"])

        with mock.patch("job_discovery._fetch_json", return_value=bamboo_payload):
            bamboo_jobs = _probe_company_ats_jobs("bamboohr", "alpineed")
        self.assertIsNotNone(bamboo_jobs)
        assert bamboo_jobs is not None
        self.assertEqual(bamboo_jobs[0]["url"], "https://alpineed.bamboohr.com/careers/88")
        self.assertTrue(bamboo_jobs[0]["is_remote"])

        # 3. Verify kill switch env var short-circuits cleanly
        with mock.patch.dict(os.environ, {"JOBSEARCH_DISABLE_BROWSER_SCOUT": "1"}):
            disabled_jobs, disabled_stats = _fetch_browser_scout_jobs()
        self.assertEqual(disabled_jobs, [])
        self.assertFalse(disabled_stats["enabled"])

        # 4. Verify end-to-end Browser Scout direct-ATS enforcement, location rejection & fallbacks
        fake_stdout = json.dumps(
            {
                "ok": True,
                "duration_sec": 4.2,
                "queries": ["Site Reliability Engineer"],
                "boards": {
                    "ladders": {"status": "ok", "count": 2},
                    "hiringcafe": {"status": "ok", "count": 1},
                    "builtin": {"status": "ok", "count": 2},
                    "simplyhired": {"status": "ok", "count": 1},
                },
                "jobs": [
                    {
                        "board": "ladders",
                        "board_label": "Ladders ($100K+)",
                        "require_direct_ats": True,
                        "company": "Summit Robotics",
                        "company_domain": "",
                        "title": "Sr. Site Reliability Engineer",
                        "location": "Remote (United States)",
                        "salary": "$160,000 - $195,000",
                        "posted_at": "Yesterday",
                        "snippet": "Own Kubernetes, observability, and incident response.",
                        "url": "https://www.theladders.com/job/sr-site-reliability-engineer-summit-robotics-virtual-travel_1",
                    },
                    {
                        "board": "ladders",
                        "board_label": "Ladders ($100K+)",
                        "require_direct_ats": True,
                        "company": "Paywalled Corp",
                        "company_domain": "",
                        "title": "Staff SRE",
                        "location": "Remote (United States)",
                        "salary": "$175,000",
                        "posted_at": "Today",
                        "snippet": "Should drop cleanly if no direct ATS matches.",
                        "url": "https://www.theladders.com/job/staff-sre-paywalled-corp-virtual-travel_2",
                    },
                    {
                        "board": "hiringcafe",
                        "board_label": "Hiring.cafe",
                        "require_direct_ats": True,
                        "company": "Pinecone Cloud",
                        "company_domain": "pineconecloud.io",
                        "title": "Senior Site Reliability Engineer",
                        "location": "Remote (United States)",
                        "salary": "$155,000 - $185,000",
                        "posted_at": "2d",
                        "snippet": "Grafana, Prometheus, and Terraform platform automation.",
                        "url": "",
                    },
                    {
                        "board": "builtin",
                        "board_label": "BuiltIn",
                        "require_direct_ats": False,
                        "company": "Redwood Data",
                        "company_domain": "",
                        "title": "Quality Engineering Lead",
                        "location": "Remote (United States)",
                        "salary": "$140,000 - $175,000",
                        "posted_at": "2 Days Ago",
                        "snippet": "Playwright automation and release quality leadership.",
                        "url": "https://builtin.com/job/quality-engineering-lead/555",
                    },
                    {
                        "board": "simplyhired",
                        "board_label": "SimplyHired",
                        "require_direct_ats": False,
                        "company": "BerlinOnly GmbH",
                        "company_domain": "",
                        "title": "Staff Site Reliability Engineer",
                        "location": "Remote (United States)",
                        "salary": "",
                        "posted_at": "1d",
                        "snippet": "Distributed systems infrastructure.",
                        "url": "https://www.simplyhired.com/job/abc123",
                    },
                ],
            }
        )

        class _FakeProc:
            def __init__(self, stdout: str) -> None:
                self.returncode = 0
                self.stdout = stdout
                self.stderr = ""

        def _fake_resolver(company: str, role: str, jd_hint: str = ""):
            c_low = company.lower()
            if c_low == "summit robotics":
                return {
                    "ats": "ashby",
                    "token": "summitrobotics",
                    "company": "Summit Robotics",
                    "role": role,
                    "location": "Remote (United States)",
                    "url": "https://jobs.ashbyhq.com/summitrobotics/abc-123",
                    "jd_text": "Direct ATS JD for Summit Robotics.",
                    "salary_range": "$165,000 - $195,000",
                    "posted_at": "2026-12-05",
                }
            if c_low == "pinecone cloud":
                self.assertIn("pineconecloud.io", jd_hint)
                return {
                    "ats": "smartrecruiters",
                    "token": "pineconecloud",
                    "company": "Pinecone Cloud",
                    "role": role,
                    "location": "Remote (United States)",
                    "url": "https://jobs.smartrecruiters.com/pineconecloud/99",
                    "jd_text": "Direct SmartRecruiters JD for Pinecone Cloud.",
                    "salary_range": "$155,000 - $185,000",
                    "posted_at": "2026-12-04",
                }
            if c_low == "berlinonly gmbh":
                return {"rejected_location": True}
            return None

        env_clean = {k: v for k, v in os.environ.items() if k != "JOBSEARCH_DISABLE_BROWSER_SCOUT"}
        with (
            mock.patch.dict(os.environ, env_clean, clear=True),
            mock.patch("job_discovery.shutil.which", return_value="/usr/local/bin/node"),
            mock.patch("job_discovery.subprocess.run", return_value=_FakeProc(fake_stdout)),
            mock.patch("job_discovery.resolve_direct_ats_job", side_effect=_fake_resolver),
        ):
            bs_jobs, bs_stats = _fetch_browser_scout_jobs("")

        self.assertTrue(bs_stats["enabled"])
        self.assertEqual(bs_stats["direct_ats_resolved"], 2)
        urls = [j["url"] for j in bs_jobs]
        # Never emits paywalled Ladders or Hiring.cafe URLs; rejects location-failed SimplyHired lead
        self.assertFalse(any("theladders.com" in u for u in urls))
        self.assertFalse(any("hiringcafe.com" in u for u in urls))
        self.assertFalse(any(j["company"] == "Paywalled Corp" for j in bs_jobs))
        self.assertFalse(any(j["company"] == "BerlinOnly GmbH" for j in bs_jobs))
        self.assertIn("https://jobs.ashbyhq.com/summitrobotics/abc-123", urls)
        self.assertIn("https://jobs.smartrecruiters.com/pineconecloud/99", urls)
        self.assertIn("https://builtin.com/job/quality-engineering-lead/555", urls)
        self.assertEqual(len(bs_jobs), 3)

    def test_unified_gmail_job_alerts_and_subdomain_guard(self) -> None:
        # 1. Verify LinkedIn Alert email parser strips boilerplate and strips tracking tokens
        li_msg = {
            "from": "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>",
            "subject": "You may be a fit for Northstar Cloud's Quality Engineering Lead role",
            "date": "2026-12-07T15:38:24.000Z",
            "body": (
                "Hi Jordan,\n"
                "Northstar Cloud is hiring for a QA Engineering Lead role. This is based on your alert.\n"
                "QA Engineering Lead\n"
                "Northstar Cloud\n"
                "United States\n"
                "Apply with resume & profile\n"
                "View job: https://www.linkedin.com/comm/jobs/view/4498403276/?trackingId=abc&midToken=xyz\n"
                "---------------------------------------------------------\n"
                "Lead Site Reliability Engineer\n"
                "BrightPeak Systems\n"
                "United States\n"
                "This company is actively hiring\n"
                "View job: https://www.linkedin.com/comm/jobs/view/4464568728/?trackingId=def\n"
            ),
        }
        li_leads = _parse_linkedin_alert_email(li_msg)
        self.assertEqual(len(li_leads), 2)
        self.assertEqual(li_leads[0]["role"], "QA Engineering Lead")
        self.assertEqual(li_leads[0]["company"], "Northstar Cloud")
        self.assertEqual(li_leads[0]["url"], "https://www.linkedin.com/jobs/view/4498403276/")
        self.assertEqual(li_leads[1]["company"], "BrightPeak Systems")
        self.assertEqual(li_leads[1]["url"], "https://www.linkedin.com/jobs/view/4464568728/")

        # 2. Verify ZipRecruiter Alert parser handles '•' metadata & strips personal auth_token URLs
        zip_msg = {
            "from": '"Phil @ ZipRecruiter" <phil@ziprecruiter.com>',
            "subject": 'Your "Solutions Engineer" application is complete',
            "date": "2026-12-07T16:31:36.000Z",
            "body": (
                "Hi Jordan,\n"
                "Your application is complete for Solutions Engineer at Example Co!\n\n"
                "AI Product Engineer / Forward Deployed Engineer  <https://www.ziprecruiter.com/km/AAA?auth_token=SECRET_TOK>\n\n"
                "Pinecrest Labs • San Francisco, CA • Remote\n\n"
                "$140K - $180K/yr\n\n"
                "1-Click Apply <https://www.ziprecruiter.com/km/BBB?auth_token=SECRET_TOK>\n"
            ),
        }
        zip_leads = _parse_ziprecruiter_alert_email(zip_msg)
        self.assertEqual(len(zip_leads), 1)
        self.assertEqual(zip_leads[0]["company"], "Pinecrest Labs")
        self.assertEqual(zip_leads[0]["location"], "Remote (San Francisco, CA)")
        self.assertEqual(zip_leads[0]["salary_range"], "$140,000 - $180,000")
        self.assertNotIn("SECRET_TOK", zip_leads[0]["url"])
        self.assertEqual(_parse_ziprecruiter_alert_email({"from": "support@ziprecruiter.com", "subject": "Privacy Policy", "body": "Policy"}), [])

        # 3. Verify Indeed Alert parser skips active confirmation & extracts viewjob digest cards
        indeed_confirm = {
            "from": "Indeed <donotreply@jobalert.indeed.com>",
            "subject": "Your job alert for QA Lead jobs in Remote is now active",
            "body": "Your job alert is active\nhttps://engage.indeed.com/f/a/123",
        }
        self.assertEqual(_parse_indeed_alert_email(indeed_confirm), [])

        indeed_digest = {
            "from": "Indeed <donotreply@jobalert.indeed.com>",
            "subject": "2 new Forward Deployed Engineer jobs in Remote",
            "date": "2026-12-07T16:00:00Z",
            "body": (
                "Forward Deployed Engineer\n"
                "Apex Telemetry - Remote\n"
                "$150,000 - $190,000 a year\n"
                "https://www.indeed.com/viewjob?jk=abcd1234ef&from=ja\n"
            ),
        }
        ind_leads = _parse_indeed_alert_email(indeed_digest)
        self.assertEqual(len(ind_leads), 1)
        self.assertEqual(ind_leads[0]["company"], "Apex Telemetry")
        self.assertEqual(ind_leads[0]["url"], "https://www.indeed.com/viewjob?jk=abcd1234ef")

        # 4. Verify Ladders parser skips password resets & flags job leads require_direct_ats=True
        self.assertEqual(
            _parse_ladders_alert_email({
                "from": "Ladders <account@inform.theladders.com>",
                "subject": "Your Password Issue - Solved Here",
                "body": "Reset Ladders Password https://www.theladders.com/job/foo-bar_123",
            }),
            [],
        )
        lad_leads = _parse_ladders_alert_email({
            "from": "Ladders <alerts@theladders.com>",
            "subject": "Daily $100K+ Alert",
            "date": "2026-12-07",
            "body": "Sr. Site Reliability Engineer\n$160K - $190K\nhttps://www.theladders.com/job/sr-site-reliability-engineer-summit-robotics-virtual-travel_901?src=em",
        })
        self.assertEqual(len(lad_leads), 1)
        self.assertEqual(lad_leads[0]["company"], "Summit Robotics")
        self.assertTrue(lad_leads[0]["require_direct_ats"])

        # 5. End-to-end _fetch_gmail_job_alerts uses GET bridge & upgrades leads to Direct ATS
        with tempfile.TemporaryDirectory() as td:
            fake_profile_dir = Path(td) / "master"
            fake_profile_dir.mkdir(parents=True)
            (fake_profile_dir / "profile.json").write_text(
                '{"google_drive":{"apps_script_webhook_url":"https://script.google.com/macros/s/MOCK/exec"}}',
                encoding="utf-8",
            )

            def _fake_get(params: dict, webhook_url: str = ""):
                self.assertEqual(params.get("action"), "gmail_search")
                return {"ok": True, "messages": [li_msg, zip_msg, indeed_confirm, indeed_digest, lad_leads and {
                    "from": "Ladders <alerts@theladders.com>",
                    "subject": "Daily $100K+ Alert",
                    "date": "2026-12-07",
                    "body": "Staff Site Reliability Engineer\n$170K - $200K\nhttps://www.theladders.com/job/staff-site-reliability-engineer-paywalled-corp-virtual-travel_902",
                }]}

            def _fake_resolve(company: str, role: str, hint: str = ""):
                if "brightpeak" in company.lower():
                    return {
                        "ats": "greenhouse",
                        "token": "brightpeak",
                        "company": "BrightPeak Systems",
                        "role": role,
                        "location": "Remote - US",
                        "url": "https://job-boards.greenhouse.io/brightpeak/jobs/42",
                        "jd_text": "Remote Site Reliability role.",
                        "salary_range": "$165,000 - $195,000",
                        "posted_at": "2026-12-07",
                    }
                if "apex" in company.lower():
                    return {
                        "ats": "ashby",
                        "token": "apextelemetry",
                        "company": "Apex Telemetry",
                        "role": role,
                        "location": "Remote (US)",
                        "url": "https://jobs.ashbyhq.com/apextelemetry/999",
                        "jd_text": "Remote FDE role.",
                        "salary_range": "$150,000 - $190,000",
                        "posted_at": "2026-12-07",
                    }
                return None

            env_clean = {k: v for k, v in os.environ.items() if k != "JOBSEARCH_DISABLE_GMAIL_ALERTS"}
            with (
                mock.patch.dict(os.environ, env_clean, clear=True),
                mock.patch.object(job_discovery, "ROOT_DIR", Path(td)),
                mock.patch("job_discovery.call_webhook_get", side_effect=_fake_get),
                mock.patch("job_discovery._fetch_linkedin_job_detail", return_value="Remote US engineering position. $155,000."),
                mock.patch("job_discovery.resolve_direct_ats_job", side_effect=_fake_resolve),
            ):
                alert_jobs = _fetch_gmail_job_alerts("", days=14)

            alert_urls = [j["url"] for j in alert_jobs]
            self.assertIn("https://job-boards.greenhouse.io/brightpeak/jobs/42", alert_urls)
            self.assertIn("https://jobs.ashbyhq.com/apextelemetry/999", alert_urls)
            self.assertIn("https://www.linkedin.com/jobs/view/4498403276/", alert_urls)
            self.assertFalse(any("theladders.com" in u for u in alert_urls))
            self.assertFalse(any("SECRET_TOK" in u for u in alert_urls))

        # 6. Verify gmail_sync skips subdomain job alert senders like @jobalert.indeed.com
        fake_tracker = {"applications": []}
        indeed_trap = {
            "id": "m-ind-trap",
            "from": "Indeed <donotreply@jobalert.indeed.com>",
            "subject": "Your application to Apex Telemetry",
            "body": "Thank you for applying to Forward Deployed Engineer at Apex Telemetry",
            "date": "2026-12-07T16:00:00Z",
        }
        ladders_trap = {
            "id": "m-lad-trap",
            "from": "Ladders <account@inform.theladders.com>",
            "subject": "Reset",
            "body": "Thank you for applying",
            "date": "2026-12-07T16:05:00Z",
        }
        with (
            mock.patch("gmail_sync.load_tracker", return_value=fake_tracker),
            mock.patch("gmail_sync.save_tracker"),
            mock.patch("gmail_sync.load_sync_state", return_value={"processed_message_ids": []}),
            mock.patch("gmail_sync.save_sync_state"),
            mock.patch("gmail_sync.call_webhook_get", return_value={"ok": True, "messages": [indeed_trap, ladders_trap]}),
        ):
            sync_res = sync_gmail_inbox(days=7, auto_discover=True)
        self.assertEqual(sync_res.get("new_apps_discovered", 0), 0)
        self.assertEqual(sync_res.get("matched_existing", 0), 0)

    def test_question_crafter_regulated_compliance_and_context_routing(self) -> None:
        synthetic_resume = (
            "# Jordan Taylor\n\n"
            "## Professional Experience\n\n"
            "### Staff CloudOps Engineer | Apex Cloud – Remote\n"
            "2024 – Present\n\n"
            "- Managed Datadog-to-Grafana metric dashboards and Kubernetes cluster autoscaling across regions.\n"
            "- Built GitOps alert diff verification workflows reducing configuration regressions across monitoring teams.\n\n"
            "### Lead QA & Release Engineer | Northstar EdTech – Remote\n"
            "2020 – 2024\n\n"
            "- Built Playwright and Selenium regression suites cutting manual QA effort by 80% for a K-12 OneRoster student data sync platform serving millions of users.\n"
            "- Translated legacy test plans into structured JIRA user stories tied directly to CI/CD release approvals and GitFlow hotfix gates.\n"
            "- Partnered with product managers on feature design, requirements testability, and backwards compatibility across school district integrations.\n"
            "- Enforced SOC-II and GDPR security controls, TLS certificate hygiene, and multi-stage deployment risk gates across student PII pipelines.\n\n"
            "### Earlier Career: Systems & Integration QA\n"
            "2014 – 2020\n\n"
            "- **QA Analyst | BrightPath K12 – Denver, CO (2014 – 2020):** Executed test matrices and SIS integration validation for PowerSchool school district rollouts.\n"
        )

        # 1. Verify inline `context - ...` extraction and Earlier Career sub-bullet parsing
        raw_pasted = (
            "What experience do you have testing software in an FDA-regulated medical device, SaMD, "
            "or similarly safety-critical environment? Please include your experience with software "
            "verification, design controls, risk management, and traceability.\n\n"
            "context - education/student data privacy. Explain PII, student data integrity, and security compared to FDA/SaMD."
        )
        clean_q, merged_ctx = _split_inline_context(raw_pasted, "")
        self.assertNotIn("context -", clean_q.lower())
        self.assertIn("student data privacy", merged_ctx.lower())

        parsed_ctx = _extract_resume_context(synthetic_resume)
        self.assertIn("Northstar EdTech", parsed_ctx["all_companies"])
        self.assertIn("BrightPath K12", parsed_ctx["all_companies"])
        self.assertTrue(any(e.get("company") == "BrightPath K12" for e in parsed_ctx["entries"]))

        # 2. Verify regulated/FDA compliance synthesis with EdTech privacy bridge & dynamic bullet selection
        rec, concise = _synthesize_structured_answer(
            company="MedCheck AI",
            role="Software Quality Engineering Lead",
            question=raw_pasted,
            style="both",
            jd_text="Lead SaMD quality engineering, IEC 62304 verification, design controls, risk management, traceability, and AI evaluation.",
            matched_keywords=["ai", "ci/cd", "lead", "requirements", "selenium"],
            resume_text=synthetic_resume,
        )
        self.assertIn("Full transparency:", rec)
        self.assertIn("Educational Data Integrity & Privacy Parallel to FDA/SaMD", rec)
        self.assertIn("FERPA", rec)
        self.assertIn("SOC-II", rec)
        self.assertIn("Software Verification:", rec)
        self.assertIn("Design Controls:", rec)
        self.assertIn("Risk Management:", rec)
        self.assertIn("Traceability:", rec)
        self.assertIn("Northstar EdTech", rec)
        # Ensure unrelated CloudOps employer was NOT falsely cited inside the EdTech bridge header
        bridge_hdr = next(ln for ln in rec.splitlines() if "Educational Data Integrity" in ln).split(":", 1)[0]
        self.assertNotIn("Apex Cloud", bridge_hdr)
        # Ensure no raw filler keyword dump or awkward double punctuation artifacts
        for bad_fragment in ("lead, requirements", "ai, ci/cd", ".).", ".."):
            self.assertNotIn(bad_fragment, rec)
            self.assertNotIn(bad_fragment, concise)
        self.assertIn("Software Verification", concise)
        self.assertIn("Design Controls", concise)
        self.assertIn("Risk Management", concise)
        self.assertIn("Traceability", concise)

        # 3. Verify `qa_function_build` selects QA leadership/automation bullets over unrelated recent telemetry bullets
        q_build = "Have you built or significantly scaled a software quality engineering or test function? Describe what you built."
        rec_b, con_b = _synthesize_structured_answer(
            company="MedCheck AI",
            role="Software Quality Engineering Lead",
            question=q_build,
            style="both",
            jd_text="Build QA automation frameworks and release gates.",
            matched_keywords=["playwright", "ci/cd", "lead"],
            resume_text=synthetic_resume,
        )
        self.assertIn("Northstar EdTech", rec_b)
        self.assertIn("80%", rec_b)
        self.assertNotIn("Datadog-to-Grafana metric dashboards", con_b)

    def test_log_auditor_dedup_watermark_severity_and_slack(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_path = root / "server.log"
            bugs_dir = root / "bugs"
            manifest_path = bugs_dir / "bugs.json"
            index_path = bugs_dir / "README.md"
            state_path = root / "log_audit_state.json"

            now_str = (
                datetime.datetime.now(datetime.timezone.utc)
                .astimezone()
                .replace(microsecond=0)
                .isoformat()
            )
            slack_hook = "https://hooks.slack.com/" + "services/T999999/B999999/FakeTestSecret99"
            log_lines = [
                f"[{now_str}] [Auto-Poller] Checked=12 failed=0 — inbox clean",
                f"[{now_str}] Traceback (most recent call last):",
                '  File "/Users/tester/Code/app/run.py", line 42, in sync',
                f"RuntimeError: Failed posting alert for tester@example.org via {slack_hook}",
                f"[{now_str}] Traceback (most recent call last):",
                '  File "/Users/tester/Code/app/run.py", line 42, in sync',
                f"RuntimeError: Failed posting alert for tester@example.org via {slack_hook}",
                f"[{now_str}] [Auto-Poller Warning] HTTP Error 502: Bad Gateway",
            ]
            log_path.write_text("\n".join(log_lines) + "\n", encoding="utf-8")

            slack_payloads = []

            def _fake_post(payload):
                slack_payloads.append(payload)
                return {"ok": True}

            with (
                mock.patch.object(log_auditor, "LOG_PATH", log_path),
                mock.patch.object(log_auditor, "BUGS_DIR", bugs_dir),
                mock.patch.object(log_auditor, "BUGS_MANIFEST_PATH", manifest_path),
                mock.patch.object(log_auditor, "BUGS_INDEX_PATH", index_path),
                mock.patch.object(log_auditor, "STATE_PATH", state_path),
                mock.patch.object(
                    slack_notify,
                    "get_slack_config",
                    return_value={"slack_enabled": True, "webhook_url": slack_hook},
                ),
                mock.patch.object(slack_notify, "post_to_slack_webhook", side_effect=_fake_post),
            ):
                res1 = log_auditor.scan_server_logs(run_ai_triage=False, send_slack=True)
                self.assertTrue(res1["ok"])
                self.assertEqual(len(res1["new_bugs"]), 2)
                self.assertEqual(res1["summary"]["p1_count"], 1)
                self.assertEqual(res1["summary"]["p3_count"], 1)
                self.assertEqual(len(slack_payloads), 1)
                self.assertTrue(index_path.exists())
                self.assertTrue(manifest_path.exists())

                md_files = list(bugs_dir.glob("BUG-*.md"))
                self.assertEqual(len(md_files), 2)
                combined_md = "\n".join(p.read_text(encoding="utf-8") for p in md_files)
                self.assertNotIn("tester@example.org", combined_md)
                self.assertNotIn("/Users/tester", combined_md)
                self.assertNotIn("FakeTestSecret99", combined_md)
                self.assertIn("[REDACTED_EMAIL]", combined_md)
                self.assertIn("[REDACTED_SLACK_WEBHOOK]", combined_md)

                # Incremental scan with no new log bytes finds 0 events
                res2 = log_auditor.scan_server_logs(run_ai_triage=False, send_slack=False)
                self.assertEqual(res2["events_detected"], 0)
                self.assertEqual(res2["new_bugs"], [])

                # Mark all bugs Fixed and confirm Slack stays silent when healthy
                for b in res1["summary"]["bugs"]:
                    log_auditor.update_bug_status(b["id"], "Fixed", resolution_note="Patched")
                slack_payloads.clear()
                res_clean = log_auditor.scan_server_logs(run_ai_triage=False, send_slack=True)
                self.assertTrue(res_clean["slack_result"].get("skipped"))
                self.assertEqual(len(slack_payloads), 0)

                # Appending recurring error reopens the Fixed bug and alerts Slack
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(
                        f"[{now_str}] Traceback (most recent call last):\n"
                        '  File "/Users/tester/Code/app/run.py", line 42, in sync\n'
                        f"RuntimeError: Failed posting alert for tester@example.org via {slack_hook}\n"
                    )
                res_reopen = log_auditor.scan_server_logs(run_ai_triage=False, send_slack=True)
                self.assertEqual(len(res_reopen["reopened_bugs"]), 1)
                self.assertEqual(res_reopen["reopened_bugs"][0]["status"], "Open")
                self.assertGreaterEqual(res_reopen["reopened_bugs"][0]["reopened_count"], 1)
                self.assertEqual(len(slack_payloads), 1)

    def test_story_bank_and_clarify_first_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sb_path = root / "story-bank.md"
            apps_dir = root / "applications"
            app_dir = apps_dir / "medcheck-ai-qa-lead"
            app_dir.mkdir(parents=True)
            master_md = root / "master-resume.md"

            synthetic_resume = (
                "# Jordan Taylor\n"
                "**Staff QA Lead**\n"
                "Denver, CO\n\n"
                "## Experience\n"
                "### Northstar EdTech — QA Lead (2019 – 2023)\n"
                "- Protected FERPA student PII rosters across SOC-II Type II audited SIS sync pipelines.\n"
                "- Reduced manual regression cycle time by 80% via Playwright release gates.\n"
            )
            master_md.write_text(synthetic_resume, encoding="utf-8")
            (app_dir / "resume.md").write_text(synthetic_resume, encoding="utf-8")
            (app_dir / "meta.json").write_text(
                '{"company": "MedCheck AI", "role": "Software Quality Engineering Lead", "status": "Applied"}',
                encoding="utf-8",
            )
            (app_dir / "job-description.md").write_text(
                "SaMD FDA regulated quality engineering role requiring verification, traceability, and risk management.",
                encoding="utf-8",
            )

            add_res = story_bank.append_story_to_bank(
                title="Protecting Regulated Student PII & Traceability",
                story_text="Led SOC-II and FERPA verification controls across automated EdTech sync gates at Northstar EdTech.",
                tags=["ferpa", "pii", "verification", "traceability"],
                employers="Northstar EdTech",
                best_for="Compliance and regulated verification questions",
                path=sb_path,
            )
            self.assertTrue(add_res["ok"])
            self.assertEqual(add_res["count"], 1)

            matched = story_bank.match_relevant_stories(
                "FDA verification traceability student PII privacy",
                md_text=sb_path.read_text(encoding="utf-8"),
                limit=3,
            )
            self.assertEqual(len(matched), 1)
            self.assertEqual(matched[0]["title"], "Protecting Regulated Student PII & Traceability")

            with (
                mock.patch.object(question_crafter, "APPS_DIR", apps_dir),
                mock.patch.object(question_crafter, "MASTER_MD_PATH", master_md),
                mock.patch.object(question_crafter, "load_tracker", return_value={"applications": []}),
                mock.patch.object(resume_tailor, "_get_ai_preferences", return_value=(False, "auto")),
            ):
                clar = question_crafter.clarify_application_question(
                    slug="medcheck-ai-qa-lead",
                    question="What experience do you have testing FDA SaMD software verification and risk management?",
                    story_bank_path=sb_path,
                )
                self.assertTrue(clar["ok"])
                self.assertGreaterEqual(len(clar["matched_stories"]), 1)
                self.assertGreaterEqual(len(clar["questions"]), 1)

                crafted = question_crafter.craft_application_answer(
                    slug="medcheck-ai-qa-lead",
                    question="What experience do you have testing FDA SaMD software verification and risk management?",
                    style="both",
                    save_to_qa_file=True,
                    use_web_research=False,
                    clarification_answers=[
                        {
                            "id": "regulated_bridge",
                            "label": "Compliance & Audit Controls",
                            "question": "Which verification artifacts did you maintain?",
                            "answer": "Maintained requirement-to-test traceability matrices and change-control rollback runbooks.",
                        }
                    ],
                    save_to_story_bank=True,
                    story_title="Jordan Traceability & Change Controls",
                    story_tags=["traceability", "risk-management"],
                    story_bank_path=sb_path,
                )
                self.assertTrue(crafted["ok"])
                self.assertEqual(crafted["saved_story_title"], "Jordan Traceability & Change Controls")
                self.assertTrue((app_dir / "qa-responses.md").exists())
                sb_after = sb_path.read_text(encoding="utf-8")
                self.assertIn("Jordan Traceability & Change Controls", sb_after)
                self.assertIn("rollback runbooks", sb_after)

    def test_deep_bug_review_clean_and_open_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_path = root / "server.log"
            bugs_dir = root / "bugs"
            manifest_path = bugs_dir / "bugs.json"
            index_path = bugs_dir / "README.md"
            review_path = bugs_dir / "LATEST-REVIEW.md"
            state_path = root / "log_audit_state.json"

            now_str = (
                datetime.datetime.now(datetime.timezone.utc)
                .astimezone()
                .replace(microsecond=0)
                .isoformat()
            )
            log_path.write_text(
                f"[{now_str}] [Auto-Poller] Checked Gmail: 4 matched, 0 new\n",
                encoding="utf-8",
            )

            with (
                mock.patch.object(log_auditor, "LOG_PATH", log_path),
                mock.patch.object(log_auditor, "BUGS_DIR", bugs_dir),
                mock.patch.object(log_auditor, "BUGS_MANIFEST_PATH", manifest_path),
                mock.patch.object(log_auditor, "BUGS_INDEX_PATH", index_path),
                mock.patch.object(log_auditor, "BUGS_REVIEW_PATH", review_path),
                mock.patch.object(log_auditor, "STATE_PATH", state_path),
            ):
                clean_res = log_auditor.run_deep_bug_review(run_ai=False, send_slack=False)
                self.assertTrue(clean_res["ok"])
                self.assertEqual(clean_res["open_count"], 0)
                self.assertFalse(clean_res["used_ai"])
                self.assertTrue(review_path.exists())
                self.assertIn("`0`", review_path.read_text(encoding="utf-8"))

                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(
                        f"[{now_str}] Traceback (most recent call last):\n"
                        '  File "/Users/tester/app/sync.py", line 18, in sync\n'
                        "RuntimeError: Synthetic deep review error\n"
                    )

                open_res = log_auditor.run_deep_bug_review(run_ai=False, send_slack=False)
                self.assertTrue(open_res["ok"])
                self.assertEqual(open_res["open_count"], 1)
                review_txt = review_path.read_text(encoding="utf-8")
                self.assertIn("`1`", review_txt)
                self.assertIn("BUG-", review_txt)
                self.assertIn("dashboard/server.py", review_txt)

    def test_custom_dismiss_note_creates_scoped_downrank_rule_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fb_path = root / "scout_feedback.json"
            cache_path = root / "discovered_jobs.json"

            with (
                mock.patch.object(passion_scout, "SCOUT_FEEDBACK_PATH", fb_path),
                mock.patch.object(passion_scout, "DISCOVERED_CACHE_PATH", cache_path),
                mock.patch.object(
                    passion_scout,
                    "load_passion_profile",
                    return_value=passion_scout.DEFAULT_PASSION_PROFILE,
                ),
            ):
                res = passion_scout.record_job_feedback(
                    job_id="ns-mgr-1",
                    company="Northstar EdTech",
                    role="Senior Manager, Solutions Engineering",
                    domain_id="k12-edtech",
                    action="dismiss",
                    reason="Company / Culture Fit",
                    note="Having worked at Northstar EdTech in the past, avoid manager roles there because of management culture",
                    scope="auto",
                    hard_hide=False,
                    use_ai=False,
                )
                self.assertTrue(res["ok"])
                rule = res["created_rule"]
                self.assertIsNotNone(rule)
                self.assertEqual(rule["scope"], "company_role")
                self.assertEqual(rule["company_slug"], "northstar-edtech")
                self.assertIn("manager", rule["role_keywords"])
                self.assertEqual(rule["penalty"], 35)
                self.assertFalse(rule["hard_hide"])

                fb = passion_scout.load_scout_feedback()
                self.assertEqual(len(fb["rules"]), 1)

                fake_fit = {"fit_score": 88, "matched_keywords": ["edtech", "apis"], "missing_keywords": []}
                raw_jobs = [
                    {
                        "id": "ns-eng-mgr",
                        "company": "Northstar EdTech",
                        "role": "Engineering Manager",
                        "domain_id": "k12-edtech",
                        "jd_text": "Manage K-12 platform engineering teams.",
                        "is_watchlist": True,
                    },
                    {
                        "id": "ns-staff-ic",
                        "company": "Northstar EdTech",
                        "role": "Staff Solutions Architect",
                        "domain_id": "k12-edtech",
                        "jd_text": "Design K-12 integrations.",
                        "is_watchlist": True,
                    },
                    {
                        "id": "bf-eng-mgr",
                        "company": "BusFlow EdTech",
                        "role": "Engineering Manager",
                        "domain_id": "k12-edtech",
                        "jd_text": "Manage K-12 routing engineering teams.",
                        "is_watchlist": True,
                    },
                ]
                with (
                    mock.patch.object(passion_scout, "choose_best_track", return_value=("edtech-resume", "# Jordan Taylor")),
                    mock.patch.object(passion_scout, "analyze_fit", return_value=fake_fit),
                ):
                    scored = passion_scout.agent_score_two_axis(
                        raw_jobs,
                        passion_scout.DEFAULT_PASSION_PROFILE,
                        fb,
                        [],
                    )
                by_id = {j["id"]: j for j in scored}
                self.assertEqual(by_id["ns-eng-mgr"]["preference_penalty"], 35)
                self.assertEqual(by_id["ns-staff-ic"]["preference_penalty"], 0)
                self.assertEqual(by_id["bf-eng-mgr"]["preference_penalty"], 0)
                self.assertLess(by_id["ns-eng-mgr"]["priority_score"], by_id["ns-staff-ic"]["priority_score"])
                self.assertLess(by_id["ns-eng-mgr"]["priority_score"], by_id["bf-eng-mgr"]["priority_score"])

                del_res = passion_scout.delete_feedback_rule(rule["id"])
                self.assertTrue(del_res["ok"])
                self.assertEqual(len(passion_scout.load_scout_feedback()["rules"]), 0)

    def test_expand_watchlist_custom_domain_never_dumps_unrelated_catalog_and_probes_explicit_companies(self) -> None:
        custom_profile = {
            "domains": [
                {
                    "id": "surfing-skateboarding",
                    "name": "Surfing & Skateboarding",
                    "keywords": ["surf", "skate", "apparel"],
                    "weight": 4,
                    "enabled": True,
                }
            ],
            "watchlist": [],
        }

        def _fake_probe(ats: str, token: str) -> int:
            if (ats, token) in {
                ("workday", "vfc:wd5:vfc_careers"),
                ("workday", "jdgroupnam:wd1:Shoe_Palace_Career_Site"),
            }:
                return 25
            return 0

        with (
            mock.patch.object(passion_scout, "load_passion_profile", return_value=custom_profile),
            mock.patch.object(passion_scout, "_ai_propose_watchlist_companies", return_value=[]),
            mock.patch.object(passion_scout, "_probe_public_ats_board", side_effect=_fake_probe),
            mock.patch.object(passion_scout, "_discover_ats_from_company_website", return_value=([], "")),
        ):
            res = passion_scout.agent_expand_watchlist(
                "Vans, Powell Peralta, Shoe Palace, Stussy",
                domain_id="surfing-skateboarding",
            )

        self.assertTrue(res["ok"])
        companies = [c["company"] for c in res["candidates"]]
        self.assertIn("VF Corp (Vans / The North Face)", companies)
        self.assertIn("Shoe Palace (JD Group NA)", companies)
        for unrelated in ("Datadog", "Grafana Labs", "Modern Animal", "Instructure", "Scholastic"):
            self.assertNotIn(unrelated, companies)

        unmatched_names = [u["company"] for u in res.get("unmatched_companies") or []]
        self.assertIn("Powell Peralta", unmatched_names)
        self.assertIn("Stussy", unmatched_names)
        for u in res.get("unmatched_companies") or []:
            self.assertTrue(u.get("reason"))

    @mock.patch("interview_engine.auto_complete_past_rounds", return_value=False)  # fixture dates are fixed
    def test_interview_confirmation_email_updates_round_time_timezone_link_and_gmail_url(self, _no_auto_complete) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            apps_dir = root / "applications"
            app_dir = apps_dir / "northstar-edtech-partner-engineer"
            app_dir.mkdir(parents=True)
            master_md = root / "master-resume.md"
            master_md.write_text("# Jordan Taylor\nStaff Systems Engineer\n", encoding="utf-8")
            (app_dir / "resume.md").write_text("# Jordan Taylor\nStaff Systems Engineer\n", encoding="utf-8")
            (app_dir / "job-description.md").write_text("OneRoster, LTI, integration engineering.", encoding="utf-8")

            email_body = (
                "Hi Jordan,\n\n"
                "You are confirmed for a Virtual Interview with Jordan Rivera, Sr. VP Strategy.\n"
                "You will find the MS Teams link for the interview on your calendar.\n\n"
                "*Schedule:*\n"
                "12/9/2026\n\n"
                "1:00 PM - 2:00 PM (EST America/New_York) with Jordan Rivera at "
                "https://teams.microsoft.com/l/meetup-join/new-r3-meeting\n"
            )
            converted_mt = interview_engine._extract_confirmed_datetime(
                "Northstar EdTech Virtual Interview (MS Teams)",
                email_body,
                target_tz_name="America/Denver",
            )
            self.assertEqual(converted_mt, "Wed, Dec 9, 2026 @ 11:00 AM - 12:00 PM MT (1:00 PM - 2:00 PM EST)")

            tracker_state = {
                "applications": [
                    {
                        "slug": "northstar-edtech-partner-engineer",
                        "company": "Northstar EdTech",
                        "role": "Partner Solutions Engineer",
                        "status": "Interviewing",
                        "interview_action": {
                            "needs_action": False,
                            "scheduled_datetime": "12/9/2026 1:00 PM - 2:00 PM (EST America/New_York)",
                            "gmail_url": "https://mail.google.com/mail/u/0/#inbox/oldround2",
                            "scheduling_links": ["http://calendly.com/stale-link"],
                        },
                        "interviews": [
                            {"id": "r1", "round": 1, "status": "Completed", "scheduled_datetime": "Nov 18, 2026"},
                            {"id": "r2", "round": 2, "status": "Completed", "scheduled_datetime": "Dec 1, 2026"},
                            {
                                "id": "r3",
                                "round": 3,
                                "status": "Needs Scheduling",
                                "scheduled_datetime": "",
                                "meeting_link": "http://calendly.com/stale-link",
                                "gmail_url": "https://mail.google.com/mail/u/0/#inbox/oldround2",
                                "message_id": "oldmsg2",
                            },
                        ],
                    }
                ]
            }
            saved_trackers = []

            with (
                mock.patch.object(interview_engine, "APPS_DIR", apps_dir),
                mock.patch.object(interview_engine, "MASTER_MD_PATH", master_md),
                mock.patch.object(interview_engine, "load_tracker", return_value=tracker_state),
                mock.patch.object(interview_engine, "save_tracker", side_effect=lambda t: saved_trackers.append(t)),
                mock.patch.object(interview_engine, "load_profile", return_value={}),
            ):
                ia = interview_engine.process_interview_email_for_app(
                    slug="northstar-edtech-partner-engineer",
                    subject="Northstar EdTech Virtual Interview (MS Teams)",
                    sender="Recruiter <recruiting@example.org>",
                    body=email_body,
                    gmail_url="https://mail.google.com/mail/u/0/#inbox/newmsg999",
                    timestamp="2026-12-07T16:14:59-07:00",
                    message_id="newmsg999",
                )

            self.assertEqual(len(saved_trackers), 1)
            r3 = tracker_state["applications"][0]["interviews"][2]
            self.assertEqual(r3["status"], "Scheduled")
            self.assertEqual(r3["meeting_link"], "https://teams.microsoft.com/l/meetup-join/new-r3-meeting")
            self.assertEqual(r3["gmail_url"], "https://mail.google.com/mail/u/0/#inbox/newmsg999")
            self.assertEqual(r3["format"], "MS Teams")
            self.assertIn("Jordan Rivera", r3["interviewers"])
            self.assertIn("Dec 9, 2026", r3["scheduled_datetime"])
            self.assertFalse(ia["needs_action"])
            self.assertEqual(ia["gmail_url"], "https://mail.google.com/mail/u/0/#inbox/newmsg999")
            self.assertEqual(ia["scheduling_links"], ["https://teams.microsoft.com/l/meetup-join/new-r3-meeting"])

    def test_expand_watchlist_handles_15_sports_brands_without_truncation_and_reports_portals(self) -> None:
        custom_profile = {
            "excluded_industries": ["gambling", "sportsbook"],
            "domains": [
                {
                    "id": "sports-athletics",
                    "name": "Sports & College Athletics",
                    "keywords": ["sports", "athletics", "ncaa", "stadium"],
                    "weight": 5,
                    "enabled": True,
                }
            ],
            "watchlist": [
                {"company": "Teamworks", "ats": "ashby", "token": "teamworks", "domain_id": "sports-athletics", "enabled": True},
            ],
        }
        long_15 = (
            "Teamworks, SIDEARM Sports, Paciolan, Learfield, Hudl, Opendorse, Spry, Athliance, "
            "Stack Sports, PlayMetrics, Genius Sports, Sportradar, Opta, Hawk-Eye Innovations, Catapult Sports"
        )
        live_map = {
            ("ashby", "teamworks"): 13,
            ("greenhouse", "hudl"): 37,
            ("workday", "learfield:wd5:Learfield"): 53,
            ("workday", "learfield:wd5:SIDEARM"): 3,
            ("workday", "learfield:wd5:Paciolan"): 7,
            ("greenhouse", "catapultsports"): 16,
            ("ashby", "hawkeyeinnovations"): 9,
            ("greenhouse", "geniussports"): 33,
            ("smartrecruiters", "Sportradar"): 110,
            ("bamboohr", "opendorse"): 2,
        }

        with (
            mock.patch.object(passion_scout, "load_passion_profile", return_value=custom_profile),
            mock.patch.object(passion_scout, "_ai_propose_watchlist_companies", return_value=[]),
            mock.patch.object(
                passion_scout,
                "_probe_public_ats_board",
                side_effect=lambda ats, tok: live_map.get((ats, tok), 0),
            ),
            mock.patch.object(passion_scout, "_discover_ats_from_company_website", return_value=([], "")),
        ):
            res = passion_scout.agent_expand_watchlist(long_15, domain_id="sports-athletics")

        self.assertTrue(res["ok"])
        self.assertEqual(len(res["requested_companies"]), 15)
        self.assertIn("Catapult Sports", res["requested_companies"])
        self.assertIn("Hawk-Eye Innovations", res["requested_companies"])
        companies = [c["company"] for c in res["candidates"]]
        for expected in (
            "Learfield",
            "SIDEARM Sports (Learfield)",
            "Paciolan (Learfield)",
            "Catapult Sports",
            "Hawk-Eye Innovations",
            "Genius Sports",
            "Sportradar",
            "Opendorse",
        ):
            self.assertIn(expected, companies)
        unmatched_by_name = {u["company"]: u["reason"] for u in res["unmatched_companies"]}
        self.assertEqual(set(unmatched_by_name.keys()), {"Spry", "Athliance", "Stack Sports", "PlayMetrics", "Opta"})
        self.assertIn("Paylocity", unmatched_by_name["PlayMetrics"])
        self.assertIn("Oracle Cloud", unmatched_by_name["Opta"])

    def test_extract_ats_links_and_ssrf_safe_website_discovery(self) -> None:
        links_wd, portal_wd = passion_scout._extract_ats_links_from_html_or_url(
            '<link rel="icon" href="https://learfield.wd5.myworkdayjobs.com/SIDEARM/assets/logo.png"/>',
            final_url="https://learfield.wd5.myworkdayjobs.com/SIDEARM",
        )
        self.assertEqual(links_wd, [("workday", "learfield:wd5:SIDEARM")])
        self.assertEqual(portal_wd, "")

        links_html, portal_pay = passion_scout._extract_ats_links_from_html_or_url(
            '<a href="https://boards.greenhouse.io/catapultsports">Careers</a>'
            '<a href="https://jobs.ashbyhq.com/hawkeyeinnovations/assets/style.css">CSS</a>'
            '<a href="https://recruiting.paylocity.com/Recruiting/Jobs/All/123">Apply</a>'
        )
        self.assertIn(("greenhouse", "catapultsports"), links_html)
        self.assertIn(("ashby", "hawkeyeinnovations"), links_html)
        self.assertIn("Paylocity", portal_pay)

        handler = passion_scout._SafeRedirectHandler()
        req = passion_scout.urllib.request.Request("https://example.org/careers")
        with (
            mock.patch.object(passion_scout, "validate_public_http_url", side_effect=ValueError("Blocked non-public IP")),
            self.assertRaises(passion_scout.urllib.error.URLError),
        ):
            handler.redirect_request(req, None, 302, "Found", {}, "http://127.0.0.1:8080/internal")

    def test_add_watchlist_boards_merges_atomically_and_deduplicates(self) -> None:
        profile_store = {
            "passion_profile": {
                "domains": passion_scout.DEFAULT_PASSION_PROFILE["domains"],
                "watchlist": [
                    {"company": "Nike (Nike SB / Converse)", "ats": "workday", "token": "nike:wd1:nke", "domain_id": "surfing-skateboarding", "enabled": True},
                    {"company": "Hudl", "ats": "greenhouse", "token": "hudl", "domain_id": "sports-athletics", "enabled": True},
                ],
            }
        }

        def _save(p: dict) -> None:
            profile_store["passion_profile"] = json.loads(json.dumps(p["passion_profile"]))

        with (
            mock.patch.object(passion_scout, "load_profile", side_effect=lambda: json.loads(json.dumps(profile_store))),
            mock.patch.object(passion_scout, "save_profile", side_effect=_save),
        ):
            res = passion_scout.add_watchlist_boards(
                [
                    {"company": "Nike Duplicate", "ats": "workday", "token": "nike:wd1:NKE", "domain_id": "surfing-skateboarding"},
                    {"company": "Learfield", "ats": "workday", "token": "learfield:wd5:Learfield", "domain_id": "sports-athletics"},
                    {"company": "Catapult Sports", "ats": "greenhouse", "token": "https://boards.greenhouse.io/catapultsports", "domain_id": "sports-athletics"},
                    {"company": "Bad Board", "ats": "greenhouse", "token": "../bad/token"},
                ]
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["added_count"], 2)
        self.assertEqual(res["skipped_duplicate"], 1)
        self.assertEqual(res["skipped_invalid"], 1)
        self.assertEqual(res["total_watchlist"], 4)
        tokens = [b["token"] for b in profile_store["passion_profile"]["watchlist"]]
        self.assertIn("nike:wd1:nke", tokens)
        self.assertIn("hudl", tokens)
        self.assertIn("learfield:wd5:Learfield", tokens)

    def test_auto_populate_watchlists_iterates_domains_injects_roles_and_excludes_gambling(self) -> None:
        profile_store = {
            "search_preferences": {"target_roles": ["Staff SRE", "QA Lead", "Solutions Engineer"]},
            "passion_profile": {
                "preferred_role_archetypes": ["QA Manager", "Implementations"],
                "excluded_industries": ["sportsbook", "gambling", "betting"],
                "domains": [
                    {"id": "sports-athletics", "name": "Sports & College Athletics", "keywords": ["sports", "ncaa"], "weight": 5, "enabled": True},
                    {"id": "rv-camping-outdoor", "name": "RV / Camping / Outdoor", "keywords": ["rv", "camping"], "weight": 5, "enabled": True},
                ],
                "watchlist": [
                    {"company": "Hudl", "ats": "greenhouse", "token": "hudl", "domain_id": "sports-athletics", "enabled": True},
                ],
            },
        }
        seen_calls = []

        def _fake_ai(interest: str, domain_name: str = "", target_roles=None):
            seen_calls.append((interest, domain_name, list(target_roles or [])))
            if "Sports" in domain_name:
                return [
                    {"company": "Catapult Sports", "ats": "greenhouse", "token": "catapultsports"},
                    {"company": "BetKing Sportsbook", "ats": "greenhouse", "token": "betking", "note": "Online sports betting operator"},
                ]
            return [{"company": "onX", "ats": "greenhouse", "token": "onxmaps"}]

        live_counts = {
            ("greenhouse", "hudl"): 37,
            ("greenhouse", "catapultsports"): 16,
            ("greenhouse", "betking"): 99,
            ("greenhouse", "onxmaps"): 12,
        }

        def _save(p: dict) -> None:
            profile_store["passion_profile"] = json.loads(json.dumps(p["passion_profile"]))

        with (
            mock.patch.object(passion_scout, "load_profile", side_effect=lambda: json.loads(json.dumps(profile_store))),
            mock.patch.object(passion_scout, "save_profile", side_effect=_save),
            mock.patch.object(passion_scout, "_ai_propose_watchlist_companies", side_effect=_fake_ai),
            mock.patch.object(
                passion_scout,
                "_probe_public_ats_board",
                side_effect=lambda ats, tok: live_counts.get((ats, tok), 0),
            ),
        ):
            res = passion_scout.agent_auto_populate_watchlists(
                max_per_domain=3,
                save_to_profile=True,
                probe_websites=False,
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["domains_processed"], 2)
        self.assertEqual(len(seen_calls), 2)
        self.assertIn("QA Manager", seen_calls[0][2])
        self.assertIn("Staff SRE", seen_calls[0][2])
        added_tokens = {b["token"] for b in profile_store["passion_profile"]["watchlist"]}
        self.assertIn("hudl", added_tokens)
        self.assertIn("catapultsports", added_tokens)
        self.assertIn("onxmaps", added_tokens)
        self.assertNotIn("betking", added_tokens)

    def test_careers_page_token_validation_and_ssrf_rejection(self) -> None:
        norm_ok = passion_scout._normalize_ats_token("careers_page", "stacksports.com/careers#open")
        self.assertEqual(norm_ok, "https://stacksports.com/careers")
        self.assertTrue(passion_scout._is_valid_ats_token(norm_ok, ats="careers_page"))
        self.assertTrue(passion_scout._is_valid_ats_token("https://app.playmetrics.com/careers", ats="careers_page"))
        for bad in (
            "http://127.0.0.1:8080/careers",
            "http://localhost/jobs",
            "https://169.254.169.254/latest/meta-data",
            "https://internal.company.local/careers",
            "javascript:alert(1)",
            "https://example.org/../etc/passwd",
        ):
            self.assertFalse(passion_scout._is_valid_ats_token(bad, ats="careers_page"), msg=bad)

    def test_extract_jobs_from_careers_html_paylocity_jsonld_and_links(self) -> None:
        homepage_html = (
            '<header><a href="/info/privacy">Privacy Policy</a>'
            '<a href="/jobs">NHS Careers</a></header>'
        )
        self.assertEqual(
            passion_scout._find_careers_link_in_html(homepage_html, "https://nhs-inc.com/"),
            "https://nhs-inc.com/jobs",
        )

        paylocity_html = """
        <html><script>
        window.pageData = {"Jobs":[
          {"JobId":"99001","JobTitle":"Senior QA Automation Lead","LocationName":"Remote - US","IsRemote":true,"Department":"Quality","Description":"<p>Own Playwright release gates.</p>","PublishedDate":"2026-12-01T00:00:00Z"}
        ]};
        </script></html>
        """
        pay_jobs = passion_scout._extract_jobs_from_careers_html(
            paylocity_html,
            "https://recruiting.paylocity.com/recruiting/jobs/All/abc-123/SportsCo",
            "SportsCo",
        )
        self.assertEqual(len(pay_jobs), 1)
        self.assertEqual(pay_jobs[0]["title"], "Senior QA Automation Lead")
        self.assertIn("99001", pay_jobs[0]["url"])
        self.assertIn("Remote", pay_jobs[0]["location"])

        mixed_html = """
        <html><head>
        <script type="application/ld+json">
        {"@context":"https://schema.org","@type":"JobPosting","title":"Staff Site Reliability Engineer",
         "url":"https://sports.example.org/jobs/sre-staff","jobLocationType":"TELECOMMUTE",
         "description":"<p>Run Kubernetes observability pipelines.</p>"}
        </script></head><body>
          <a href="/privacy-policy">Privacy Policy</a>
          <a href="/jobs/apply-here">apply here</a>
          <a href="https://vimeo.com/user123">Product Videos</a>
          <a href="/jobs/implementation-engineer">Partner Implementation Engineer</a>
        </body></html>
        """
        extracted = passion_scout._extract_jobs_from_careers_html(mixed_html, "https://sports.example.org/careers", "SportsCo")
        titles = [j["title"] for j in extracted]
        self.assertIn("Staff Site Reliability Engineer", titles)
        self.assertIn("Partner Implementation Engineer", titles)
        self.assertNotIn("Privacy Policy", titles)
        self.assertNotIn("apply here", titles)
        self.assertNotIn("Product Videos", titles)

        homepage_non_careers = '<html><head><title>SportsCo Platform</title></head><body><a href="/product-update/">Product Updates</a></body></html>'
        self.assertEqual(passion_scout._extract_jobs_from_careers_html(homepage_non_careers, "https://sportsco.example.org/"), [])

    def test_fetch_board_careers_page_emits_relevant_watchlist_jobs(self) -> None:
        careers_html = """
        <html><head>
        <script type="application/ld+json">
        [
          {"@type":"JobPosting","title":"Lead Quality Assurance Engineer","url":"https://sports.example.org/jobs/qa-lead","jobLocationType":"TELECOMMUTE","description":"Own Playwright CI/CD quality gates and integrations."},
          {"@type":"JobPosting","title":"Warehouse Forklift Operator","url":"https://sports.example.org/jobs/warehouse","jobLocationType":"TELECOMMUTE","description":"Shipping dock role."}
        ]
        </script></head><body>
          <a href="/positions/solutions-engineer">Technical Solutions Engineer</a>
        </body></html>
        """
        board = {
            "company": "Apex Sports Tech",
            "ats": "careers_page",
            "token": "https://sports.example.org/careers",
            "domain_id": "sports-athletics",
            "enabled": True,
        }
        with mock.patch.object(
            passion_scout,
            "_probe_careers_page_status",
            return_value=(
                True,
                3,
                "https://sports.example.org/careers",
                [],
                passion_scout._extract_jobs_from_careers_html(careers_html, "https://sports.example.org/careers"),
                "",
            ),
        ):
            jobs = passion_scout._fetch_board_careers_page(board, "Sports & College Athletics")

        roles = [j["role"] for j in jobs]
        self.assertIn("Lead Quality Assurance Engineer", roles)
        self.assertIn("Technical Solutions Engineer", roles)
        self.assertNotIn("Warehouse Forklift Operator", roles)
        self.assertEqual(jobs[0]["ats"], "careers_page")
        self.assertTrue(jobs[0]["is_watchlist"])

    def test_careers_page_clean_title_chrome_stripping_and_strict_detail_hrefs(self) -> None:
        self.assertEqual(
            passion_scout._clean_scraped_job_title("Partner Solutions Engineer Apply \uf061"),
            "Partner Solutions Engineer",
        )
        self.assertEqual(
            passion_scout._clean_scraped_job_title("Senior QA Lead - Apply Now →"),
            "Senior QA Lead",
        )
        self.assertEqual(
            passion_scout._clean_scraped_job_title("Staff SRE New"),
            "Staff SRE",
        )
        self.assertEqual(
            passion_scout._clean_scraped_job_title("New Grad SRE"),
            "New Grad SRE",
        )

        noisy_html = """
        <html><body>
          <header><a href="/jobs/1111-header-trap">Header Director of Engineering</a></header>
          <nav><a href="/jobs/2222-nav-trap">Nav Staff SRE</a></nav>
          <footer><a href="/careers/3333-footer-trap">Footer QA Manager</a></footer>
          <main>
            <a href="/features/">40+ Integrations</a>
            <a href="/integrations/">Integrations Get the most of your software</a>
            <a href="/quality-policy">Quality Policy</a>
            <a href="/community-support">Community Support</a>
            <a href="https://support.example-edtech.org/hc/articles/1">Customer Support Lead</a>
            <a href="/careers/benefits">Benefits &amp; Culture</a>
            <a href="/search/jobs/in/il-illinois">Illinois Engineering Jobs</a>
            <a href="/search/jobs?page=2">2</a>
            <a href="/solutions/district-sync">K-12 Data Integrations Engineer Overview</a>
            <a href="/job-description?gh_jid=6745072">Senior Site Reliability Engineer Apply \uf061</a>
            <a href="https://recruiting.paylocity.com/Recruiting/Jobs/Details/334455">Partner Solutions Engineer Apply \uf061</a>
            <a href="https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?cid=1&amp;jobId=554433">QA Automation Engineer</a>
            <a href="/jobs/18447954-technical-solution-architect">Technical Solution Architect - Apply Now</a>
            <a href="/careers/creative-strategist/">Creative Strategist</a>
          </main>
        </body></html>
        """
        extracted = passion_scout._extract_jobs_from_careers_html(
            noisy_html,
            "https://www.example-edtech.org/careers/",
            "Example EdTech",
        )
        titles = [j["title"] for j in extracted]
        self.assertEqual(
            titles,
            [
                "Senior Site Reliability Engineer",
                "Partner Solutions Engineer",
                "QA Automation Engineer",
                "Technical Solution Architect",
                "Creative Strategist",
            ],
        )

    def test_find_job_board_cta_link_and_probe_hop(self) -> None:
        landing_html = """
        <html><head><title>Careers | Example EdTech</title></head><body>
          <header><a href="/about/careers/">Careers</a></header>
          <section>
            <a href="/privacy-policy">Privacy Policy</a>
            <a class="btn" href="https://careers.example-edtech.org/search/jobs">View Openings →</a>
          </section>
        </body></html>
        """
        cta = passion_scout._find_job_board_cta_link(landing_html, "https://www.example-edtech.org/about/careers/")
        self.assertEqual(cta, "https://careers.example-edtech.org/search/jobs")

        board_html = """
        <html><head><title>Open Jobs</title></head><body>
          <a href="/jobs/90123-director-solutions-architecture">Director, Solutions Architecture</a>
          <a href="/search/jobs/in/ut-utah">Utah</a>
        </body></html>
        """

        def _fake_fetch(url: str, timeout: float = 5.0):
            if "www.example-edtech.org" in url:
                return "https://www.example-edtech.org/about/careers/", landing_html, ""
            if "careers.example-edtech.org" in url:
                return "https://careers.example-edtech.org/search/jobs", board_html, ""
            return "", "", ""

        with mock.patch.object(passion_scout, "_fetch_careers_html_safe", side_effect=_fake_fetch):
            reachable, count, final_url, _emb, jobs, _note = passion_scout._probe_careers_page_status(
                "https://www.example-edtech.org/about/careers/",
                allow_browser=False,
            )
        self.assertTrue(reachable)
        self.assertEqual(count, 1)
        self.assertEqual(final_url, "https://careers.example-edtech.org/search/jobs")
        self.assertEqual([j["title"] for j in jobs], ["Director, Solutions Architecture"])

    def test_agent_score_two_axis_marks_already_tracked_across_url_and_cta_title(self) -> None:
        raw_jobs = [
            {
                "company": "Example EdTech",
                "role": "Partner Solutions Engineer Apply \uf061",
                "url": "https://recruiting.paylocity.com/Recruiting/Jobs/Details/334455/",
                "job_url": "https://recruiting.paylocity.com/Recruiting/Jobs/Details/334455/",
                "jd_text": "Lead EdTech OneRoster and SSO partner integrations, Python APIs, and QA automation.",
                "location": "Remote",
                "domain_id": "edtech-k12",
                "is_watchlist": True,
            },
            {
                "company": "Another EdTech",
                "role": "Staff Site Reliability Engineer",
                "url": "https://boards.greenhouse.io/anotheredtech/jobs/998877",
                "job_url": "https://boards.greenhouse.io/anotheredtech/jobs/998877",
                "jd_text": "Kubernetes, Terraform, Datadog SRE observability on AWS.",
                "location": "Remote",
                "domain_id": "edtech-k12",
                "is_watchlist": True,
            },
        ]
        existing_apps = [
            {
                "id": "example-edtech-partner-solutions",
                "company": "Example EdTech",
                "role": "Partner Solutions Engineer",
                "url": "https://recruiting.paylocity.com/Recruiting/Jobs/Details/334455",
                "job_url": "",
                "status": "interviewing",
            }
        ]
        scored = passion_scout.agent_score_two_axis(
            raw_jobs,
            passion_scout.DEFAULT_PASSION_PROFILE,
            {},
            existing_apps,
        )
        by_comp = {j["company"]: j for j in scored}
        self.assertEqual(by_comp["Example EdTech"]["role"], "Partner Solutions Engineer")
        self.assertTrue(by_comp["Example EdTech"]["already_tracked"])
        self.assertFalse(by_comp["Another EdTech"]["already_tracked"])

    def test_expand_watchlist_upgrades_careers_page_native_ats_and_autopop_requires_live_jobs(self) -> None:
        passion_profile = {
            "excluded_industries": [],
            "domains": passion_scout.DEFAULT_PASSION_PROFILE["domains"],
            "watchlist": [],
        }
        ai_items = [
            {"company": "AlphaEd", "ats": "careers_page", "token": "https://alphaed.example.org/careers"},
            {"company": "EmptyCareersCo", "ats": "careers_page", "token": "https://empty.example.org/careers"},
        ]

        def _fake_probe_cp(url: str, allow_browser: bool = False, timeout: float = 5.0):
            if "alphaed" in url:
                return True, 0, url, [("greenhouse", "alphaed")], [], ""
            return True, 0, url, [], [], ""

        with (
            mock.patch.object(passion_scout, "load_passion_profile", return_value=passion_profile),
            mock.patch.object(passion_scout, "_ai_propose_watchlist_companies", return_value=ai_items),
            mock.patch.object(passion_scout, "_probe_careers_page_status", side_effect=_fake_probe_cp),
            mock.patch.object(passion_scout, "_probe_public_ats_board", side_effect=lambda ats, tok: 14 if (ats, tok) == ("greenhouse", "alphaed") else 0),
        ):
            exp = passion_scout.agent_expand_watchlist(
                "AlphaEd, EmptyCareersCo",
                domain_id="edtech-k12",
                probe_websites=False,
            )

        self.assertEqual(len(exp["candidates"]), 1)
        self.assertEqual(exp["candidates"][0]["ats"], "greenhouse")
        self.assertEqual(exp["candidates"][0]["token"], "alphaed")
        self.assertEqual(exp["candidates"][0]["live_jobs"], 14)

        zero_cp_profile = {
            "search_preferences": {"target_roles": ["Staff SRE"]},
            "passion_profile": {
                "domains": [{"id": "edtech-k12", "name": "EdTech & K-12 SaaS", "keywords": ["edtech"], "weight": 5, "enabled": True}],
                "watchlist": [],
            },
        }
        with (
            mock.patch.object(passion_scout, "load_profile", return_value=zero_cp_profile),
            mock.patch.object(passion_scout, "save_profile"),
            mock.patch.object(
                passion_scout,
                "agent_expand_watchlist",
                return_value={
                    "ok": True,
                    "candidates": [
                        {"company": "ZeroJobsCo", "ats": "careers_page", "token": "https://zero.example.org/careers", "live_jobs": 0},
                        {"company": "LiveNativeCo", "ats": "ashby", "token": "livenative", "live_jobs": 5},
                    ],
                },
            ),
        ):
            pop = passion_scout.agent_auto_populate_watchlists(max_per_domain=5, save_to_profile=False)

        added_companies = [b["company"] for b in pop["added_boards"]]
        self.assertNotIn("ZeroJobsCo", added_companies)
        self.assertIn("LiveNativeCo", added_companies)

    def test_load_cached_discovered_jobs_preserves_watchlist_see_posting(self) -> None:
        import job_discovery

        cache_payload = {
            "ok": True,
            "scanned_at": "2026-12-08T08:51:00-07:00",
            "jobs": [
                {
                    "id": "careers-1",
                    "company": "Example EdTech",
                    "role": "Director, Solutions Architecture",
                    "location": "See Posting",
                    "source": "Careers Page (Example EdTech)",
                    "url": "https://careers.example-edtech.org/jobs/18426715-director-solutions-architecture",
                    "jd_text": "Lead EdTech district data integrations.",
                    "is_watchlist": True,
                },
                {
                    "id": "euro-1",
                    "company": "EuroCo",
                    "role": "Staff Site Reliability Engineer",
                    "location": "Remote (Europe)",
                    "source": "RemoteOK",
                    "url": "https://euroco.example.org/jobs/2",
                    "jd_text": "Kubernetes SRE.",
                    "is_watchlist": False,
                },
            ],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_cache = Path(tmpdir) / "discovered_jobs.json"
            tmp_cache.write_text(json.dumps(cache_payload), encoding="utf-8")
            with mock.patch.object(job_discovery, "DISCOVERED_CACHE_PATH", tmp_cache):
                loaded = job_discovery.load_cached_discovered_jobs()

        roles = [j["role"] for j in loaded.get("jobs") or []]
        self.assertEqual(roles, ["Director, Solutions Architecture"])
        self.assertEqual(loaded["jobs"][0]["location"], "See Posting")

    def test_remoteok_canary_stripping_prioritized_direct_ats_upgrade_and_paywall_filter(self) -> None:
        import job_discovery

        fake_api = [
            {"legal": "Notice"},
            {
                "id": "1138633",
                "position": "Senior Staff Technical Program Manager, Observability",
                "company": "TelemetryCo",
                "location": "Remote",
                "url": "/remote-jobs/remote-senior-staff-tpm-telemetryco-1138633",
                "salary_min": 153000,
                "salary_max": 239000,
                "date": "2026-12-06T00:00:00Z",
                "description": (
                    "<p>Lead OpenTelemetry observability programs.</p>"
                    "<p>Please mention the word **FRUITFUL** and tag RMjYwNTphNjAx when applying to show you read the job post completely (#RMjYwNTphNjAx). This is a beta feature to avoid spam applicants. Companies can search these words to find applicants that read this and see they're human.</p>"
                ),
            },
        ]
        with mock.patch.object(job_discovery, "_fetch_json", return_value=fake_api):
            fetched = job_discovery._fetch_remoteok_jobs()
        self.assertEqual(len(fetched), 1)
        self.assertNotIn("FRUITFUL", fetched[0]["jd_text"])
        self.assertNotIn("RMjYwNT", fetched[0]["jd_text"])
        self.assertEqual(fetched[0]["url"], "https://remoteok.com/remote-jobs/remote-senior-staff-tpm-telemetryco-1138633")

        # Paywalled RemoteOK leads are prioritized ahead of free-board leads and dropped if unresolvable
        mixed_jobs = [
            {
                "id": "free-1",
                "company": "FreeBoardCo",
                "role": "Staff SRE",
                "url": "https://himalayas.app/companies/freeboard/jobs/staff-sre",
                "job_url": "https://himalayas.app/companies/freeboard/jobs/staff-sre",
                "location": "Remote",
                "jd_text": "Kubernetes SRE.",
            },
            {
                "id": "remoteok-resolvable",
                "company": "TelemetryCo",
                "role": "Senior Staff Technical Program Manager, Observability",
                "url": "https://remoteOK.com/remote-jobs/remote-senior-staff-tpm-telemetryco-1138633",
                "job_url": "https://remoteOK.com/remote-jobs/remote-senior-staff-tpm-telemetryco-1138633",
                "location": "Remote",
                "jd_text": "Observability.",
            },
            {
                "id": "remoteok-unresolvable",
                "company": "PaywallCo",
                "role": "Senior QA Lead",
                "url": "https://remoteok.com/remote-jobs/paywallco-qa-lead-999",
                "job_url": "https://remoteok.com/remote-jobs/paywallco-qa-lead-999",
                "location": "Remote",
                "jd_text": "QA Lead.",
            },
        ]
        probed_companies = []

        def _fake_resolve(comp: str, role: str, jd_hint: str = ""):
            probed_companies.append(comp)
            if comp == "TelemetryCo":
                return {
                    "ats": "ashby",
                    "token": "telemetryco",
                    "company": "TelemetryCo",
                    "role": role,
                    "location": "Remote (United States)",
                    "url": "https://jobs.ashbyhq.com/telemetryco/abc-123",
                    "jd_text": "Direct Ashby observability role.",
                    "salary_range": "$153,000 - $239,000",
                    "posted_at": "2026-12-06",
                }
            return None

        with mock.patch.object(job_discovery, "resolve_direct_ats_job", side_effect=_fake_resolve):
            upgraded = job_discovery._upgrade_jobs_to_direct_ats(mixed_jobs, max_probes=2)

        # Both remoteok items probed within max_probes=2 ahead of free Himalayas item
        self.assertEqual(set(probed_companies), {"TelemetryCo", "PaywallCo"})
        self.assertEqual([j["id"] for j in upgraded], ["free-1", "remoteok-resolvable"])
        self.assertEqual(upgraded[1]["url"], "https://jobs.ashbyhq.com/telemetryco/abc-123")

        # load_cached_discovered_jobs drops un-upgraded remoteok.com URLs while keeping upgraded Ashby URLs
        cache_payload = {
            "ok": True,
            "jobs": [
                {
                    "id": "rok-direct",
                    "company": "TelemetryCo",
                    "role": "Senior Staff TPM",
                    "location": "Remote (US)",
                    "source": "RemoteOK",
                    "url": "https://jobs.ashbyhq.com/telemetryco/abc-123",
                    "jd_text": "Remote US observability platform.",
                },
                {
                    "id": "rok-paywalled",
                    "company": "PaywallCo",
                    "role": "Senior QA Lead",
                    "location": "Remote (US)",
                    "source": "RemoteOK",
                    "url": "https://remoteok.com/remote-jobs/paywallco-qa-lead-999",
                    "jd_text": "Remote US QA platform.",
                },
            ],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_cache = Path(tmpdir) / "discovered_jobs.json"
            tmp_cache.write_text(json.dumps(cache_payload), encoding="utf-8")
            with mock.patch.object(job_discovery, "DISCOVERED_CACHE_PATH", tmp_cache):
                loaded = job_discovery.load_cached_discovered_jobs()
        self.assertEqual([j["id"] for j in loaded.get("jobs") or []], ["rok-direct"])

    def test_sync_state_atomic_backup_recovery_partial_merge_and_no_timeline_slack_replay(self) -> None:
        import gmail_sync
        import slack_notify

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_sync = Path(tmpdir) / "sync_state.json"
            with mock.patch.object(slack_notify, "SYNC_STATE_PATH", tmp_sync):
                slack_notify.save_sync_state(
                    {
                        "notified_message_ids": ["id-1", "id-2"],
                        "last_morning_scout_date": "2026-12-08",
                        "last_gmail_sync_at": "2026-12-08T12:00:00-07:00",
                    }
                )
                # Simulate 0-byte truncation crash on primary file: should recover cleanly from .json.bak
                tmp_sync.write_text("", encoding="utf-8")
                recovered = slack_notify.load_sync_state()
                self.assertEqual(recovered["notified_message_ids"], ["id-1", "id-2"])
                self.assertEqual(recovered["last_morning_scout_date"], "2026-12-08")

                # Partial state save from another thread must merge notified IDs and preserve metadata
                slack_notify.save_sync_state(
                    {
                        "last_github_backup_at": "2026-12-08T12:40:00-07:00",
                        "notified_message_ids": ["id-3"],
                    }
                )
                after_merge = slack_notify.load_sync_state()
                self.assertEqual(after_merge["notified_message_ids"], ["id-1", "id-2", "id-3"])
                self.assertEqual(after_merge["last_morning_scout_date"], "2026-12-08")
                self.assertEqual(after_merge["last_gmail_sync_at"], "2026-12-08T12:00:00-07:00")
                self.assertEqual(after_merge["last_github_backup_at"], "2026-12-08T12:40:00-07:00")

        # sync_gmail_inbox must NEVER re-notify Slack for emails already recorded in timeline.json
        fake_tracker = {
            "applications": [
                {
                    "slug": "telemetryco-sre",
                    "company": "TelemetryCo",
                    "role": "Staff SRE",
                    "status": "Applied",
                    "fit_score": 88,
                    "job_url": "https://jobs.ashbyhq.com/telemetryco/1",
                }
            ]
        }
        old_msg = {
            "id": "msg-already-123",
            "from": "recruiting@telemetryco.com",
            "subject": "Thank you for applying to TelemetryCo",
            "body": "Thank you for applying to TelemetryCo.",
            "snippet": "Thank you for applying to TelemetryCo.",
            "date": "2026-12-08T10:00:00Z",
            "gmailUrl": "https://mail.google.com/mail/u/0/#inbox/msg-already-123",
        }
        saved_states = []
        with (
            mock.patch.object(gmail_sync, "load_tracker", return_value=fake_tracker),
            mock.patch.object(gmail_sync, "save_tracker"),
            mock.patch.object(gmail_sync, "load_timeline", return_value=[{"event_type": "email", "message_id": "msg-already-123"}]),
            mock.patch.object(gmail_sync, "add_timeline_event"),
            mock.patch.object(gmail_sync, "load_sync_state", return_value={"notified_message_ids": []}),
            mock.patch.object(gmail_sync, "save_sync_state", side_effect=lambda st: saved_states.append(dict(st))),
            mock.patch.object(gmail_sync, "call_webhook_get", return_value={"ok": True, "messages": [old_msg]}),
            mock.patch.object(gmail_sync, "send_slack_email_notification") as mock_slack,
        ):
            res = sync_gmail_inbox(days=2, auto_discover=False)

        self.assertTrue(res["ok"])
        self.assertEqual(res["matched_emails"], 1)
        self.assertEqual(res["new_emails"], 0)
        self.assertEqual(res["slack_notifications_sent"], 0)
        mock_slack.assert_not_called()
        self.assertTrue(saved_states)
        self.assertIn("msg-already-123", saved_states[-1]["notified_message_ids"])

    def test_workplace_type_location_guards_and_industrial_automation_rejection(self) -> None:
        import job_discovery

        with mock.patch.object(
            job_discovery,
            "_load_profile_location_config",
            return_value=("Pleasant Grove, UT", ["pleasant grove", "utah", "lehi"], ["UT"]),
        ):
            # 1. Ashby OnSite in US - California must be rejected even if JD blurb says "remote-first"
            ok_ca, _ = job_discovery._is_remote_or_utah(
                "US - California",
                "Senior Staff Technical Program Manager, Observability",
                "We are a remote-first company. #LI-Remote",
                is_remote_flag=False,
                workplace_type="OnSite",
            )
            self.assertFalse(ok_ca)

            # 2. Workday Atlanta must be rejected even when JD has "Distributed Control System" + "site based"
            industrial_jd = (
                "Support our manufacturing facility with on-site industrial controls, PLC programming, "
                "SCADA, DCS (Distributed Control System), cGMP compliance, and Factory Acceptance Test. "
                "Candidate position is site based in Lithia Springs GA."
            )
            ok_atl, _ = job_discovery._is_remote_or_utah(
                "Atlanta",
                "Sr. Engineer- Automation",
                industrial_jd,
                is_remote_flag=False,
            )
            self.assertFalse(ok_atl)

            # 3. Utah local on-site and genuine US remote remain allowed
            ok_ut, _ = job_discovery._is_remote_or_utah(
                "Pleasant Grove, UT",
                "Senior DevOps Engineer",
                "On-site role.",
                is_remote_flag=False,
                workplace_type="OnSite",
            )
            self.assertTrue(ok_ut)
            ok_rem, _ = job_discovery._is_remote_or_utah(
                "Remote - United States",
                "Staff SRE",
                "Kubernetes and OpenTelemetry.",
                is_remote_flag=True,
                workplace_type="Remote",
            )
            self.assertTrue(ok_rem)
            ok_ca_rem, _ = job_discovery._is_remote_or_utah(
                "US - California Remote",
                "Director, Quality Engineering",
                "Remote US quality leadership.",
                is_remote_flag=True,
            )
            self.assertTrue(ok_ca_rem)

        # 4. Industrial PLC/SCADA/cGMP roles rejected while software QA Automation is accepted
        self.assertTrue(job_discovery._is_non_software_industrial_role("Sr. Engineer- Automation", industrial_jd))
        self.assertFalse(
            passion_scout._matches_scout_relevance(
                "Sr. Engineer- Automation",
                industrial_jd,
                "",
                "BioManufacturingCo",
                "Animals / Conservation / Plants",
            )
        )
        sw_qa_jd = "Own Playwright and Pytest E2E test suites in GitHub Actions CI/CD pipelines testing REST APIs."
        self.assertFalse(job_discovery._is_non_software_industrial_role("Senior QA Automation Engineer", sw_qa_jd))
        self.assertTrue(
            passion_scout._matches_scout_relevance(
                "Senior QA Automation Engineer",
                sw_qa_jd,
                "",
                "SaaSCo",
                "General Tech",
            )
        )

    def test_create_application_emits_ordered_progress_callbacks(self) -> None:
        import build_docs
        import company_researcher
        import job_manager
        import resume_tailor

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            master_dir = root / "master"
            tracks_dir = master_dir / "tracks"
            apps_dir = root / "applications"
            tracker_dir = root / "tracker"
            tracks_dir.mkdir(parents=True, exist_ok=True)
            apps_dir.mkdir(parents=True, exist_ok=True)
            tracker_dir.mkdir(parents=True, exist_ok=True)

            sample_master = (
                "# Jordan Taylor\n"
                "**Lead Quality Engineer**\n"
                "Denver, CO · jordan.taylor@example.org · 555-234-5678\n\n"
                "## Professional Summary\n"
                "Quality and reliability leader focused on Playwright and CI/CD release gates.\n\n"
                "## Professional Experience\n"
                "### Staff Site Reliability Engineer | Apex Cloud\n"
                "2022 - Present\n"
                "- Built deployment quality gates across microservices.\n"
            )
            master_md_path = master_dir / "master-resume.md"
            master_md_path.write_text(sample_master, encoding="utf-8")
            (tracks_dir / "qa-lead.md").write_text(sample_master, encoding="utf-8")
            cover_tpl = master_dir / "cover-letter-template.md"
            cover_tpl.write_text("# Jordan Taylor\n{{DATE}}\n{{COMPANY}}\n{{ROLE}}\nDear {{COMPANY}},\n", encoding="utf-8")
            profile_path = master_dir / "profile.json"
            profile_path.write_text(
                json.dumps({"candidate": {"name": "Jordan Taylor", "email": "jordan.taylor@example.org"}}),
                encoding="utf-8",
            )

            events_seen: list[tuple[str, str, int, str]] = []

            def _cb(step_key: str, label: str, pct: int, detail: str = "") -> None:
                events_seen.append((step_key, label, pct, detail))

            with (
                mock.patch.object(job_manager, "ROOT_DIR", root),
                mock.patch.object(job_manager, "MASTER_MD_PATH", master_md_path),
                mock.patch.object(job_manager, "TRACKS_DIR", tracks_dir),
                mock.patch.object(job_manager, "COVER_TEMPLATE_PATH", cover_tpl),
                mock.patch.object(job_manager, "PROFILE_PATH", profile_path),
                mock.patch.object(job_manager, "TRACKER_JSON_PATH", tracker_dir / "applications.json"),
                mock.patch.object(job_manager, "TRACKER_CSV_PATH", tracker_dir / "tracker.csv"),
                mock.patch.object(job_manager, "APPS_DIR", apps_dir),
                mock.patch.object(resume_tailor, "MASTER_MD_PATH", master_md_path),
                mock.patch.object(resume_tailor, "TRACKS_DIR", tracks_dir),
                mock.patch.object(resume_tailor, "PROFILE_PATH", profile_path),
                mock.patch.object(resume_tailor, "APPS_DIR", apps_dir),
                mock.patch.object(company_researcher, "generate_company_research", return_value="# Acme Cloud Research\n"),
                mock.patch.object(
                    job_manager,
                    "build_application_docs",
                    return_value={
                        "resume": {"pdf": "applications/acme-cloud-lead-quality-engineer/exports/resume.pdf", "docx": ""},
                        "cover_letter": {"pdf": "", "docx": ""},
                    },
                ),
                mock.patch.object(build_docs, "build_application_docs", return_value={}),
            ):
                rec = job_manager.create_or_update_application(
                    company="Acme Cloud",
                    role="Lead Quality Engineer",
                    jd_text="Own Playwright E2E release gates, CI/CD pipelines, and observability feedback loops.",
                    auto_tailor=False,
                    progress_cb=_cb,
                )

            self.assertEqual(rec.get("slug"), "acme-cloud-lead-quality-engineer")
            step_keys = [e[0] for e in events_seen]
            for expected_key in (
                "init",
                "fetch_jd",
                "select_track",
                "company_research",
                "tailor_resume",
                "tailor_cover",
                "ats_fit",
                "build_exports",
                "finalize",
            ):
                self.assertIn(expected_key, step_keys)
            pcts = [e[2] for e in events_seen]
            self.assertEqual(pcts, sorted(pcts))

    def test_async_app_create_and_task_polling_endpoints(self) -> None:
        import io
        import time
        import server as dash_server

        class _NonClosingBytesIO(io.BytesIO):
            def close(self) -> None:
                self.flush()

        class _FakeSocket:
            def __init__(self, raw_request: bytes) -> None:
                self._rfile = _NonClosingBytesIO(raw_request)
                self._wfile = _NonClosingBytesIO()

            def makefile(self, mode: str, *args, **kwargs):
                return self._rfile if "r" in mode else self._wfile

            def sendall(self, data: bytes) -> None:
                self._wfile.write(data)

        def _fake_create_app(**kwargs):
            cb = kwargs.get("progress_cb")
            if cb:
                cb("init", "Initializing workspace", 10, "step 1")
                cb("tailor_resume", "Creating custom resume", 55, "step 5")
                cb("tailor_cover", "Creating custom cover letter", 75, "step 6")
                cb("finalize", "Saving tracker", 97, "done")
            return {
                "slug": "acme-cloud-lead-quality-engineer",
                "company": kwargs.get("company", ""),
                "role": kwargs.get("role", ""),
                "fit_score": 88,
            }

        def _invoke(path: str, method: str = "GET", payload: dict | None = None):
            body_bytes = json.dumps(payload).encode("utf-8") if payload is not None else b""
            hdr_lines = [
                f"{method} {path} HTTP/1.1",
                "Host: 127.0.0.1:8080",
            ]
            if payload is not None:
                hdr_lines.append("Content-Type: application/json")
                hdr_lines.append(f"Content-Length: {len(body_bytes)}")
            raw_req = ("\r\n".join(hdr_lines) + "\r\n\r\n").encode("utf-8") + body_bytes
            sock = _FakeSocket(raw_req)
            dash_server.DashboardHandler(sock, ("127.0.0.1", 50000), mock.MagicMock())
            raw_resp = sock._wfile.getvalue()
            head, body = raw_resp.split(b"\r\n\r\n", 1)
            status_code = int(head.split(b"\r\n", 1)[0].decode("utf-8").split()[1])
            return status_code, json.loads(body.decode("utf-8"))

        with mock.patch.object(dash_server, "create_or_update_application", side_effect=_fake_create_app):
            # 1. Missing required company/role -> 400
            st_bad, body_bad = _invoke("/api/app/create", "POST", {"company": "", "role": "QA", "async": True})
            self.assertEqual(st_bad, 400)
            self.assertFalse(body_bad["ok"])

            # 2. Invalid/missing task polling -> 400 and 404
            st_inv, _ = _invoke("/api/tasks/not-valid!")
            self.assertEqual(st_inv, 400)
            st_miss, _ = _invoke("/api/tasks/000000000000")
            self.assertEqual(st_miss, 404)

            # 3. Missing application folder on async tailor -> 404
            st_tailor_miss, body_tailor_miss = _invoke(
                "/api/app/nonexistent-acme-slug/tailor",
                "POST",
                {"fetch_url": False, "async": True},
            )
            self.assertEqual(st_tailor_miss, 404)
            self.assertFalse(body_tailor_miss["ok"])

            # 4. Async create -> 202 + poll until done
            st_async, body_async = _invoke(
                "/api/app/create",
                "POST",
                {"company": "Acme Cloud", "role": "Lead Quality Engineer", "async": True},
            )
            self.assertEqual(st_async, 202)
            self.assertTrue(body_async["ok"])
            self.assertTrue(body_async["async"])
            task_id = body_async["task_id"]

            snap = {}
            for _ in range(40):
                st_poll, snap = _invoke(f"/api/tasks/{task_id}")
                self.assertEqual(st_poll, 200)
                if snap.get("status") in ("done", "error"):
                    break
                time.sleep(0.05)

            self.assertEqual(snap.get("status"), "done")
            self.assertEqual(snap.get("percent"), 100)
            self.assertTrue(all(s.get("status") == "done" for s in snap.get("steps", [])))
            self.assertEqual(snap["result"]["slug"], "acme-cloud-lead-quality-engineer")
            self.assertEqual(snap["result"]["fit_score"], 88)

            # 5. Synchronous create remains 100% backward compatible
            st_sync, body_sync = _invoke(
                "/api/app/create",
                "POST",
                {"company": "Acme Cloud", "role": "Lead Quality Engineer"},
            )
            self.assertEqual(st_sync, 200)
            self.assertTrue(body_sync["ok"])
            self.assertEqual(body_sync["slug"], "acme-cloud-lead-quality-engineer")

        # 6. Exception inside worker populates status == 'error'
        with mock.patch.object(dash_server, "create_or_update_application", side_effect=RuntimeError("boom-test")):
            st_err_start, body_err_start = _invoke(
                "/api/app/create",
                "POST",
                {"company": "Acme Cloud", "role": "Lead Quality Engineer", "async": True},
            )
            self.assertEqual(st_err_start, 202)
            err_tid = body_err_start["task_id"]
            err_snap = {}
            for _ in range(40):
                st_poll, err_snap = _invoke(f"/api/tasks/{err_tid}")
                self.assertEqual(st_poll, 200)
                if err_snap.get("status") in ("done", "error"):
                    break
                time.sleep(0.05)
            self.assertEqual(err_snap.get("status"), "error")
            self.assertIn("boom-test", err_snap.get("error", ""))

    def test_gmail_alert_parsers_manager_ziprecruiter_linkedin_and_label_queries(self) -> None:
        # 1. Indeed Manager digest with escaped HTML list items & "See matching results on Indeed" header
        indeed_mgr_msg = {
            "id": "ind-mgr-1",
            "from": "Indeed <donotreply@jobalert.indeed.com>",
            "subject": "Quality Engineering Manager at BrightVision Cloud and 4 more new jobs",
            "date": "2026-12-09T17:50:00Z",
            "body": (
                "Indeed Job Alert\n"
                "5 new Quality Engineering Manager jobs (Remote)\n\n"
                "Jobs 1-5 of 5 new jobs\n"
                "See matching results on Indeed: https://www.indeed.com/jobs?q=Quality+Engineering+Manager&l=Remote\n\n"
                "Quality Engineering Manager\n"
                "BrightVision Cloud - Remote\n"
                "$140,000 - $175,000 a year\n"
                '&lt;ul style="margin:0"&gt;&lt;li&gt;Own Playwright release assurance and QA mentoring.&lt;/li&gt;&lt;/ul&gt;\n'
                "1 day ago\n"
                "https://www.indeed.com/rc/clk/dl?jk=mgr001abcd&from=ja\n\n"
                "Manager, Test Engineering (REMOTE)\n"
                "Summit Sporting Co - Remote\n"
                "$135,000 - $165,000 a year\n"
                '&lt;ul&gt;&lt;li&gt;Lead software quality engineering automation.&lt;/li&gt;&lt;/ul&gt;\n'
                "4 days ago\n"
                "https://www.indeed.com/rc/clk/dl?jk=mgr002efgh&from=ja\n"
            ),
        }
        mgr_leads = _parse_indeed_alert_email(indeed_mgr_msg)
        self.assertEqual(len(mgr_leads), 2)
        self.assertEqual(mgr_leads[0]["role"], "Quality Engineering Manager")
        self.assertEqual(mgr_leads[0]["company"], "BrightVision Cloud")
        self.assertEqual(mgr_leads[0]["url"], "https://www.indeed.com/viewjob?jk=mgr001abcd")
        self.assertNotIn("&lt;", mgr_leads[0]["snippet"])
        self.assertNotIn("<li", mgr_leads[0]["snippet"])
        self.assertIn("Own Playwright release assurance", mgr_leads[0]["snippet"])
        self.assertEqual(mgr_leads[1]["role"], "Manager, Test Engineering (REMOTE)")
        self.assertEqual(mgr_leads[1]["company"], "Summit Sporting Co")

        # 2. ZipRecruiter alert without bullet dividers and wide blank spacing + "View Details"
        zr_nobullet_msg = {
            "id": "zr-nobullet-1",
            "from": "ZipRecruiter <alerts@ziprecruiter.com>",
            "subject": "Jordan, Northstar Tech may want to hire you",
            "date": "2026-12-09T15:39:00Z",
            "body": (
                "Hi Jordan,\n\n"
                "Here are today's jobs recommended for you:\n\n"
                "Principal Quality Engineering Lead (Remote) <https://www.ziprecruiter.com/ekm/AAA?auth_token=SECRET1>\n\n\n\n"
                "Northstar Tech\n\n\n\n"
                "$155K - $185K/yr\n\n\n\n"
                "View Details <https://www.ziprecruiter.com/ekm/AAA?auth_token=SECRET1>\n"
            ),
        }
        zr_leads = _parse_ziprecruiter_alert_email(zr_nobullet_msg)
        self.assertEqual(len(zr_leads), 1)
        self.assertEqual(zr_leads[0]["role"], "Principal Quality Engineering Lead (Remote)")
        self.assertEqual(zr_leads[0]["company"], "Northstar Tech")
        self.assertEqual(zr_leads[0]["salary_range"], "$155,000 - $185,000")
        self.assertTrue(zr_leads[0]["is_remote_hint"])

        # 3. LinkedIn jobs-noreply@linkedin.com: skip confirmations, parse recommendations cleanly
        li_confirm_msg = {
            "id": "li-conf-1",
            "from": "LinkedIn <jobs-noreply@linkedin.com>",
            "subject": "Jordan, your application was sent to OpenCloud",
            "date": "2026-12-09T20:27:00Z",
            "body": (
                "Your application was sent to OpenCloud\n\n"
                "Founding School Success Manager\nOpenCloud\nUnited States\n"
                "View job: https://www.linkedin.com/comm/jobs/view/4499063731/\n\n"
                "View similar jobs you may be interested in\n"
                "Staff Site Reliability Engineer\nOtherCo\nRemote\n"
                "View job: https://www.linkedin.com/comm/jobs/view/4496986722/\n"
            ),
        }
        self.assertEqual(_parse_linkedin_alert_email(li_confirm_msg), [])

        li_rec_msg = {
            "id": "li-rec-1",
            "from": "LinkedIn <jobs-noreply@linkedin.com>",
            "subject": "Acme Platforms is hiring a Senior Technical Account Manager",
            "date": "2026-12-09T20:43:00Z",
            "body": (
                "Expand your search\n\n"
                "Recommendations based on your activity.\n\n"
                "Senior Solutions Engineer\n"
                "Acme Platforms\n"
                "Remote (United States)\n"
                "Apply with resume & profile\n"
                "View job: https://www.linkedin.com/comm/jobs/view/4487838082/\n"
            ),
        }
        li_rec_leads = _parse_linkedin_alert_email(li_rec_msg)
        self.assertEqual(len(li_rec_leads), 1)
        self.assertEqual(li_rec_leads[0]["role"], "Senior Solutions Engineer")
        self.assertEqual(li_rec_leads[0]["company"], "Acme Platforms")
        self.assertEqual(li_rec_leads[0]["location"], "Remote (United States)")

        # 4. _fetch_gmail_job_alerts queries label:<configured_label>, parallel board queries, & deduplicates
        queries_seen: list[str] = []
        with tempfile.TemporaryDirectory() as td:
            master_dir = Path(td) / "master"
            master_dir.mkdir(parents=True)
            (master_dir / "profile.json").write_text(
                json.dumps({
                    "google_drive": {"apps_script_webhook_url": "https://script.google.com/macros/s/MOCK/exec"},
                    "notifications": {"gmail_job_alerts_label": "Job-Alerts"},
                }),
                encoding="utf-8",
            )

            def _fake_bridge(params: dict, webhook_url: str = ""):
                q = str(params.get("query") or "")
                queries_seen.append(q)
                return {"ok": True, "messages": [indeed_mgr_msg, zr_nobullet_msg, li_confirm_msg, li_rec_msg]}

            env_clean = {k: v for k, v in os.environ.items() if k != "JOBSEARCH_DISABLE_GMAIL_ALERTS"}
            with (
                mock.patch.dict(os.environ, env_clean, clear=True),
                mock.patch.object(job_discovery, "ROOT_DIR", Path(td)),
                mock.patch("job_discovery.call_webhook_get", side_effect=_fake_bridge),
                mock.patch("job_discovery._fetch_linkedin_job_detail", return_value="Remote US engineering role. $165,000."),
                mock.patch("job_discovery.resolve_direct_ats_job", return_value=None),
            ):
                fetched = _fetch_gmail_job_alerts("", days=14)

            self.assertTrue(any("label:Job-Alerts" in q for q in queries_seen))
            self.assertTrue(any("from:jobalert.indeed.com" in q for q in queries_seen))
            self.assertTrue(any("from:jobs-noreply@linkedin.com" in q for q in queries_seen))
            pairs = [(j["company"], j["role"]) for j in fetched]
            self.assertIn(("BrightVision Cloud", "Quality Engineering Manager"), pairs)
            self.assertIn(("Summit Sporting Co", "Manager, Test Engineering (REMOTE)"), pairs)
            self.assertIn(("Northstar Tech", "Principal Quality Engineering Lead (Remote)"), pairs)
            self.assertIn(("Acme Platforms", "Senior Solutions Engineer"), pairs)
            self.assertFalse(any("OpenCloud" in j["company"] for j in fetched))
            self.assertEqual(len(pairs), len(set(pairs)))

    def test_hiring_manager_outreach_kit_followup_queue_and_logging(self) -> None:
        import email_sender
        import job_manager

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            apps_dir = root / "applications"
            tracker_dir = root / "tracker"
            master_dir = root / "master"
            apps_dir.mkdir(parents=True)
            tracker_dir.mkdir(parents=True)
            master_dir.mkdir(parents=True)

            profile_path = master_dir / "profile.json"
            profile_path.write_text(
                json.dumps({
                    "candidate": {
                        "name": "Jordan Taylor",
                        "email": "jordan.taylor@example.org",
                        "location": "Denver, CO (Remote)",
                        "linkedin": "https://www.linkedin.com/in/jordantaylor",
                    }
                }),
                encoding="utf-8",
            )

            app_sweet = {
                "slug": "acme-edtech-solutions-lead",
                "company": "Acme EdTech, LLC",
                "role": "Solutions Integration Lead",
                "status": "Applied",
                "applied_date": "2026-12-01",
                "fit_score": 92,
                "resume_track": "edtech-integration-resume",
                "matched_keywords": ["OneRoster", "REST API", "SSO", "Kubernetes"],
            }
            app_vesta = {
                "slug": "vesta-innovations-inc-technical-integration-specialist",
                "company": "Vesta Innovations Inc.",
                "role": "Technical Integration Specialist",
                "status": "Applied",
                "applied_date": "2026-12-01",
                "fit_score": 100,
                "resume_track": "edtech-integration-resume",
                "job_url": "https://jobicy.com/jobs/165190-technical-integration-specialist",
                "matched_keywords": ["MISMO", "REST API"],
            }
            app_stealth = {
                "slug": "shared-later-product-qa-engineer",
                "company": "Shared Later",
                "role": "Product QA Engineer",
                "status": "Applied",
                "applied_date": "2026-12-04",
                "fit_score": 100,
                "resume_track": "qa-release-leadership-resume",
                "job_url": "https://www.linkedin.com/jobs/view/4498536607/",
                "matched_keywords": ["QA", "Playwright"],
            }
            app_fresh = {
                "slug": "freshco-qa-lead",
                "company": "FreshCo",
                "role": "Quality Engineering Lead",
                "status": "Applied",
                "applied_date": "2026-12-09",
                "fit_score": 95,
                "resume_track": "qa-release-leadership-resume",
                "matched_keywords": ["Playwright", "CI/CD"],
            }
            app_rejected = {
                "slug": "oldco-sre",
                "company": "OldCo",
                "role": "Staff SRE",
                "status": "Rejected",
                "applied_date": "2026-11-20",
                "fit_score": 88,
                "resume_track": "sre-cloudops-resume",
            }
            (apps_dir / app_sweet["slug"]).mkdir(parents=True)
            (apps_dir / app_vesta["slug"]).mkdir(parents=True)
            (apps_dir / app_stealth["slug"]).mkdir(parents=True)
            (apps_dir / app_fresh["slug"]).mkdir(parents=True)
            (apps_dir / app_rejected["slug"]).mkdir(parents=True)
            (apps_dir / app_vesta["slug"] / "job-description.md").write_text(
                "Vesta is modern mortgage origination infrastructure for lenders.\nTechnical Integration Specialist.\n",
                encoding="utf-8",
            )
            (apps_dir / app_sweet["slug"] / "timeline.json").write_text(
                json.dumps(
                    [
                        {"sender": "no-reply@ashbyhq.com", "type": "email"},
                        {"sender": "Jordan Taylor <jordan.taylor@example.org>", "type": "email"},
                        {"sender": "Alex Rivera <arivera@acmeedtech.com>", "type": "email"},
                    ]
                ),
                encoding="utf-8",
            )
            tracker_path = tracker_dir / "applications.json"
            tracker_path.write_text(
                json.dumps({"applications": [app_sweet, app_vesta, app_stealth, app_fresh, app_rejected]}),
                encoding="utf-8",
            )

            ref_day = datetime.date(2026, 12, 10)
            with (
                mock.patch.object(email_sender, "APPS_DIR", apps_dir),
                mock.patch.object(job_manager, "APPS_DIR", apps_dir),
                mock.patch.object(job_manager, "TRACKER_JSON_PATH", tracker_path),
                mock.patch.object(job_manager, "TRACKER_CSV_PATH", tracker_dir / "tracker.csv"),
                mock.patch.object(job_manager, "PROFILE_PATH", profile_path),
                mock.patch.object(email_sender, "load_profile", side_effect=lambda: json.loads(profile_path.read_text(encoding="utf-8"))),
                mock.patch.object(email_sender, "load_timeline", side_effect=job_manager.load_timeline),
                mock.patch.object(email_sender, "add_timeline_event", side_effect=job_manager.add_timeline_event),
                mock.patch.object(email_sender, "load_tracker", side_effect=job_manager.load_tracker),
                mock.patch.object(email_sender, "save_tracker", side_effect=job_manager.save_tracker),
            ):
                # 1. Unverified company falls back to company search (not noisy global people keyword search)
                #    AND auto-extracts real human Gmail contact while ignoring no-reply/ATS/candidate self-sender
                kit = email_sender.build_hiring_manager_outreach_kit(app_sweet["slug"], app_rec=app_sweet, today=ref_day)
                self.assertEqual(kit["days_silent"], 9)
                self.assertTrue(kit["needs_followup"])
                self.assertTrue(kit["is_sweet_spot"])
                self.assertFalse(kit["is_stealth_company"])
                self.assertFalse(kit["linkedin_company_verified"])
                self.assertEqual(kit["search_company"], "Acme EdTech")
                self.assertEqual(kit["company_domain"], "acmeedtech.com")
                self.assertLessEqual(len(kit["linkedin_connect_note"]), 295)
                self.assertIn("linkedin.com/search/results/companies/", kit["linkedin_company_search_url"])
                self.assertEqual(kit["linkedin_hm_url"], kit["linkedin_company_search_url"])
                self.assertNotIn("LLC", kit["linkedin_company_search_url"])
                self.assertEqual(kit["followup_email"]["to"], "arivera@acmeedtech.com")
                self.assertTrue(kit["followup_email"]["body"].startswith("Hi Alex,"))
                self.assertIn("mail.google.com/mail/", kit["followup_email"]["gmail_compose_url"])
                combined_drafts = " ".join([
                    kit["linkedin_connect_note"],
                    kit["linkedin_inmail"],
                    kit["followup_email"]["body"],
                ])
                self.assertNotIn("20+ yrs", combined_drafts)
                self.assertNotIn("80%", combined_drafts)

                # 2. Resolve company website + LinkedIn company page (ignoring ATS LinkedIn badges)
                fake_vesta_html = (
                    "<html><head><title>Vesta | Modern Mortgage Origination</title></head>"
                    "<body><p>Vesta powers mortgage lenders nationwide.</p>"
                    "<a href='https://www.linkedin.com/company/ashby'>ATS</a>"
                    "<a href='https://www.linkedin.com/company/usevesta'>LinkedIn</a>"
                    "<a href='mailto:careers@vesta.com'>Careers</a></body></html>"
                )

                def _fake_http_get(url: str, timeout: int = 6) -> str:
                    if "vesta.com" in url:
                        return fake_vesta_html
                    raise OSError("not found")

                with mock.patch.object(email_sender, "_http_get_text", side_effect=_fake_http_get):
                    res_vesta = email_sender.resolve_company_outreach_profile(
                        app_vesta["slug"], persist=True, use_network=True, app_rec=app_vesta
                    )
                self.assertTrue(res_vesta["ok"])
                self.assertEqual(res_vesta["company_domain"], "vesta.com")
                self.assertEqual(res_vesta["linkedin_company_url"], "https://www.linkedin.com/company/usevesta")
                self.assertEqual(res_vesta["public_outreach_emails"], ["careers@vesta.com"])
                vkit = res_vesta["outreach_kit"]
                self.assertTrue(vkit["linkedin_company_verified"])
                self.assertEqual(vkit["linkedin_hm_url"], "https://www.linkedin.com/company/usevesta/people/?keywords=engineering")
                self.assertEqual(vkit["linkedin_recruiter_url"], "https://www.linkedin.com/company/usevesta/people/?keywords=recruiter")
                self.assertEqual(vkit["linkedin_people_url"], "https://www.linkedin.com/company/usevesta/people/")
                self.assertEqual(vkit["followup_email"]["to"], "careers@vesta.com")

                # Verify leading-'w' domains preserve 'w' via removeprefix("www.")
                w_rec = {
                    "slug": "w-prefix-co",
                    "company": "Willow",
                    "role": "Platform Engineer",
                    "status": "Applied",
                    "job_url": "https://www.willowcloud.com/careers/1",
                }
                w_kit = email_sender.build_hiring_manager_outreach_kit("w-prefix-co", app_rec=w_rec, today=ref_day)
                self.assertEqual(w_kit["company_domain"], "willowcloud.com")

                # 3. Stealth company clears LinkedIn people searches cleanly
                stealth_kit = email_sender.build_hiring_manager_outreach_kit(app_stealth["slug"], app_rec=app_stealth, today=ref_day)
                self.assertTrue(stealth_kit["is_stealth_company"])
                self.assertEqual(stealth_kit["linkedin_hm_url"], "")
                self.assertEqual(stealth_kit["linkedin_recruiter_url"], "")
                self.assertEqual(stealth_kit["linkedin_people_url"], "")
                self.assertEqual(stealth_kit["linkedin_network_url"], "")
                self.assertIn("stealth", stealth_kit["stealth_note"].lower())
                self.assertEqual(stealth_kit["job_url"], app_stealth["job_url"])

                # 4. Identifiable companies sort before stealth/confidential listing even when stealth has higher fit score
                all_apps_now = job_manager.load_tracker()["applications"]
                q = email_sender.get_followup_queue(all_apps_now, min_days=5, today=ref_day)
                self.assertEqual([item["slug"] for item in q], [app_vesta["slug"], app_sweet["slug"], app_stealth["slug"]])

                # Logging LinkedIn outreach clears sweet-spot items from queue immediately
                log_res = email_sender.log_outreach_touchpoint(
                    app_sweet["slug"],
                    channel="linkedin_connect",
                    recipient="Hiring Manager",
                    note="Sent connection request",
                )
                self.assertTrue(log_res["ok"])
                updated_apps = job_manager.load_tracker()["applications"]
                q_after = email_sender.get_followup_queue(updated_apps, min_days=5, today=ref_day)
                self.assertEqual([item["slug"] for item in q_after], [app_vesta["slug"], app_stealth["slug"]])

    def test_resume_tailor_strips_legacy_edu_years_and_adds_selected_impact(self) -> None:
        base_md = (
            "# Jordan Taylor\n\n"
            "**Staff CloudOps Engineer**\n"
            "Denver, CO · jordan.taylor@example.org\n\n"
            "## Professional Summary\n\n"
            "Experienced quality and implementation leader.\n\n"
            "## Core Competencies\n\n"
            "- **Quality Assurance:** Selenium, Playwright, Release Gatekeeping\n\n"
            "## Professional Experience\n\n"
            "### Lead QA Engineer | Apex Cloud – Remote\n"
            "2021 – 2024\n"
            "- Automated end-to-end regression suites cutting manual testing effort by 80%.\n"
            "- Built CI/CD release quality gates across multi-cloud pipelines.\n\n"
            "## Education & Certifications\n\n"
            "- **B.S. Computer Science** – State University (1998)\n"
        )
        res = tailor_resume_and_cover_letter(
            company="BrightPeak Systems",
            role="Quality Engineering Manager",
            jd_text="Own QA release gates, Playwright automation suites, and CI/CD quality strategy across engineering teams.",
            selected_track="qa-release-leadership-resume",
            base_resume_md=base_md,
            master_resume_md=base_md,
            use_ai=False,
        )
        tailored_md = res["resume_md"]
        self.assertIn("## Selected Quality Engineering Impact", tailored_md)
        self.assertNotIn("(1998)", tailored_md)
        self.assertIn("2021 – 2024", tailored_md)
        self.assertLess(
            tailored_md.index("## Selected Quality Engineering Impact"),
            tailored_md.index("## Professional Experience"),
        )

    def test_passion_scout_freshness_48h_computation_and_priority_boost(self) -> None:
        ref_utc = datetime.datetime(2026, 12, 10, 18, 0, 0, tzinfo=datetime.timezone.utc)
        self.assertLessEqual(passion_scout._compute_job_age_hours("2026-12-10", now_utc=ref_utc), 24.0)
        self.assertLessEqual(passion_scout._compute_job_age_hours("2026-12-09", now_utc=ref_utc), 48.0)
        self.assertGreater(passion_scout._compute_job_age_hours("2026-12-04", now_utc=ref_utc), 48.0)
        self.assertAlmostEqual(
            passion_scout._compute_job_age_hours("2026-12-10T10:00:00Z", now_utc=ref_utc),
            8.0,
            places=1,
        )

        base = passion_scout._compute_priority_score(80, 60, "")
        boosted = passion_scout._compute_priority_score(80, 60, "", is_fresh_48h=True)
        self.assertEqual(boosted - base, 5)
        self.assertEqual(passion_scout._compute_priority_score(100, 100, "like", is_fresh_48h=True), 100)

    def test_fetch_workable_job_api_and_log_auditor_signature_dedup(self) -> None:
        fake_workable_payload = {
            "shortcode": "A1B2C3D4E5",
            "title": "Technical Integration Consultant",
            "remote": True,
            "workplace": "remote",
            "location": {"city": "", "region": None, "country": "United States"},
            "description": "<p>Own end-to-end <strong>SIS integrations</strong> and REST API troubleshooting.</p>",
            "requirements": "<ul><li>3+ years integration consulting</li><li>Compensation: $120,000 - $140,000</li></ul>",
            "benefits": "<p>Remote flexibility and health benefits.</p>",
        }
        with mock.patch.object(resume_tailor, "_http_get_text", return_value=json.dumps(fake_workable_payload)):
            res = resume_tailor.fetch_job_posting_from_url("https://apply.workable.com/northstar-ed-1/j/A1B2C3D4E5/")
        self.assertTrue(res["ok"])
        self.assertEqual(res["source"], "workable_api")
        self.assertEqual(res["company"], "Northstar Ed")
        self.assertEqual(res["role"], "Technical Integration Consultant")
        self.assertEqual(res["location"], "Remote (United States)")
        self.assertIn("$120,000", res["salary_range"])
        self.assertIn("SIS integrations", res["jd_text"])
        self.assertIn("Remote flexibility", res["jd_text"])

        sig1 = log_auditor._normalize_signature(
            "[2026-12-11T09:57:56] [ResumeTailor AI Warning] agy exited 3 (elapsed=4.8s prompt_chars=25697 attempt=1/2): error: Third-party quota reached. Resets in 76h41m9s."
        )
        sig2 = log_auditor._normalize_signature(
            "[2026-12-11T12:21:26] [ResumeTailor AI Warning] agy exited 3 (elapsed=3.9s prompt_chars=25841 attempt=2/2): error: Third-party quota reached. Resets in 9h39m45s."
        )
        self.assertEqual(sig1, sig2)
        self.assertIn("elapsed=<S>", sig1)
        self.assertIn("prompt_chars=<N>", sig1)
        self.assertIn("attempt=<N>/<N>", sig1)
        self.assertIn("Resets in <DURATION>", sig1)

        ps_sig1 = log_auditor._normalize_signature(
            "[2026-12-13T07:39:10-07:00] [PassionScout Audit] boards=79 failed=0 web_raw=78 browser=24(10ats) scored=110 ai_ok=0/10 fallback=10 duration=61.10s"
        )
        ps_sig2 = log_auditor._normalize_signature(
            "[2026-12-14T07:40:19-07:00] [PassionScout Audit] boards=79 failed=0 web_raw=79 browser=22(9ats) scored=111 ai_ok=0/10 fallback=10 duration=57.42s"
        )
        self.assertEqual(ps_sig1, ps_sig2)
        self.assertEqual(
            log_auditor._human_title_from_signature(sig1, "scripts/resume_tailor.py"),
            "AI CLI Third-Party Quota Exhausted in scripts/resume_tailor.py",
        )

    def test_passion_scout_company_commission_and_full_time_exclusions(self) -> None:
        self.assertTrue(passion_scout._is_excluded_company("NorthStar Edu", "", ["northstar edu"]))
        self.assertTrue(passion_scout._is_excluded_company("ClassDojo", "", ["class dojo"]))
        self.assertTrue(
            passion_scout._is_excluded_company(
                "LMS Vendor",
                "https://jobs.ashbyhq.com/northstaredu/1234",
                ["northstar edu"],
            )
        )
        self.assertFalse(passion_scout._is_excluded_company("Acme EdTech", "https://acme.example/jobs/1", ["northstar edu"]))

        self.assertTrue(
            passion_scout._is_commission_role(
                "Solutions Engineer",
                "$92,000 - $112,800 • $18,000 - $28,220 Commission",
                "Partner with customers.",
            )
        )
        self.assertTrue(
            passion_scout._is_commission_role(
                "Solutions Engineer",
                "$120,000 - $140,000",
                "Compensation includes base + commission and uncapped OTE potential.",
            )
        )
        self.assertFalse(
            passion_scout._is_commission_role(
                "Technical Implementation Specialist",
                "$115,000 - $135,000",
                "Full-time salaried role implementing customer API integrations.",
            )
        )

        self.assertTrue(passion_scout._is_non_full_time_role("Contract QA Engineer", "Remote QA role"))
        self.assertTrue(passion_scout._is_non_full_time_role("QA Engineer", "Employment Type: Contract\n6 month engagement"))
        self.assertTrue(passion_scout._is_non_full_time_role("QA Engineer", "Remote role", employment_type="Part-time"))
        # Must NOT false-positive on SaaS contract management software
        self.assertFalse(
            passion_scout._is_non_full_time_role(
                "Technical Implementation Specialist",
                "Implement enterprise SaaS contract management workflows and customer onboarding integrations.",
                employment_type="Full-time",
            )
        )

    def test_interview_engine_ashby_consent_link_and_confirmation_merge(self) -> None:
        # Ashby recording opt-out consent link must NOT be treated as a scheduling link
        consent_body = (
            "Hi Alex, Thank you for sharing your availability for an initial call. "
            "We're scheduled to meet on Wed, Dec 16, 2026 at 11:45 AM MST. "
            "If you'd rather not be recorded, opt out here: https://you.ashbyhq.com/consent/abc123"
        )
        self.assertEqual(interview_engine.extract_scheduling_links(consent_body), [])
        self.assertFalse(interview_engine.detect_availability_request(consent_body))
        # Genuine Ashby meeting booking link IS still extracted
        booking_body = "Please share your availability via https://you.ashbyhq.com/meeting/xyz999/"
        self.assertEqual(
            interview_engine.extract_scheduling_links(booking_body),
            ["https://you.ashbyhq.com/meeting/xyz999/"],
        )
        self.assertTrue(interview_engine.detect_availability_request(booking_body))

        # Gmail emoji reaction emails must NOT classify as interview or parse quoted reply dates
        emoji_body = (
            "👍 Recruiter reacted via Gmail "
            "<https://www.google.com/gmail/about/?utm_campaign=emojireactionemail#app> "
            "On Tue, Dec 15, 2026 at 10:23 AM Candidate <cand@example.org> wrote: > Confirmed!"
        )
        import gmail_sync as _gmail_sync
        self.assertEqual(
            _gmail_sync.classify_email("Re: Acme: Scheduled, Initial Call", "Recruiter <r@acme.com>", emoji_body),
            "correspondence",
        )
        self.assertTrue(interview_engine._is_gmail_emoji_reaction("Re: Acme: Scheduled", emoji_body))
        self.assertEqual(
            interview_engine._extract_confirmed_datetime("Re: Acme: Scheduled", emoji_body),
            "",
        )

    def test_manual_bug_and_enhancement_creation_persists_to_bugs_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_bugs = Path(td) / "bugs"
            with (
                mock.patch.object(log_auditor, "BUGS_DIR", tmp_bugs),
                mock.patch.object(log_auditor, "BUGS_MANIFEST_PATH", tmp_bugs / "bugs.json"),
                mock.patch.object(log_auditor, "BUGS_INDEX_PATH", tmp_bugs / "README.md"),
            ):
                res = log_auditor.create_manual_bug(
                    title="Add dark mode toggle shortcut",
                    description="Pressing Ctrl+Shift+D should toggle dark mode cleanly.",
                    item_type="enhancement",
                    severity="P3",
                    component="dashboard/index.html",
                    attachments=[{
                        "filename": "../evil/screenshot.png",
                        "content_type": "image/png",
                        "data_base64": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
                    }],
                )
                self.assertTrue(res["ok"])
                item = res["bug"]
                self.assertTrue(item["id"].startswith("ENH-"))
                self.assertEqual(item["kind"], "enhancement")
                self.assertEqual(item["source"], "manual")
                self.assertEqual(res["summary"]["open_count"], 1)
                self.assertEqual(len(item["attachments"]), 1)
                self.assertEqual(item["attachments"][0]["filename"], "screenshot.png")
                self.assertTrue((tmp_bugs / "attachments" / item["id"] / "screenshot.png").is_file())
                md_file = tmp_bugs / item["filename"]
                self.assertTrue(md_file.exists())
                md_text = md_file.read_text(encoding="utf-8")
                self.assertIn("[Enhancement]", md_text)
                self.assertIn("Pressing Ctrl+Shift+D", md_text)
                self.assertIn("## Attachments", md_text)
                self.assertIn("screenshot.png", md_text)
                readme_text = (tmp_bugs / "README.md").read_text(encoding="utf-8")
                self.assertIn(item["id"], readme_text)
                self.assertIn("`Enhancement`", readme_text)

                upd = log_auditor.update_bug_status(item["id"], "Fixed", "Implemented shortcut")
                self.assertTrue(upd["ok"])
                self.assertEqual(upd["summary"]["open_count"], 0)

        import company_researcher as _cr
        self.assertEqual(
            _cr._infer_website_from_contacts(["FlavorCloud <do-not-reply@mail.paylocity.com>"]),
            "",
        )
        self.assertEqual(
            _cr._infer_website_from_contacts(["Recruiter <alex@stellic.com>"]),
            "https://www.stellic.com",
        )

    def test_fetch_workday_job_cxs_api(self) -> None:
        import resume_tailor as _rt

        sample_cxs = json.dumps({
            "hiringOrganization": {"name": "Cambium Assessment, Inc.", "url": ""},
            "jobPostingInfo": {
                "title": "Technical Project Manager II",
                "location": "Remote",
                "remoteType": "Remote",
                "jobDescription": "<p>Lead K-12 assessment platform implementations and integrations across state departments of education. Salary range: $115,000 - $135,000.</p>",
            },
        })
        captured_urls = []

        def _fake_get(url: str, accept: str = "text/html", timeout: int = 12) -> str:
            captured_urls.append(url)
            return sample_cxs

        with mock.patch.object(_rt, "_http_get_text", side_effect=_fake_get):
            res = _rt.fetch_job_posting_from_url(
                "https://cambiumlearning.wd1.myworkdayjobs.com/en-US/camb/job/Technical-Project-Manager-II_REQ-4735/apply?source=LinkedIn"
            )
        self.assertTrue(res["ok"])
        self.assertEqual(res["source"], "workday_api")
        self.assertEqual(res["company"], "Cambium Assessment, Inc.")
        self.assertEqual(res["role"], "Technical Project Manager II")
        self.assertEqual(res["location"], "Remote")
        self.assertIn("$115,000", res["salary_range"])
        self.assertIn("implementations and integrations", res["jd_text"])
        self.assertEqual(
            captured_urls[0],
            "https://cambiumlearning.wd1.myworkdayjobs.com/wday/cxs/cambiumlearning/camb/job/Technical-Project-Manager-II_REQ-4735",
        )

        # Verify Paycor / Newton (?gnk=job&gni=<id>) embedded careers URL extraction
        sample_newton = """
        <div id="gnewtonCareerBody">
          <div id="gnewtonJobPosition">Position: Senior QA Analyst</div>
          <div id="gnewtonJobLocationInfo">Location: Remote</div>
          <div id="gnewtonJobDescriptionText">
            <p>At Accelerate Learning, we are dedicated to PreK-12 STEM education. Own test plans, exploratory QA, and automated regression suites. Salary: $110,000 - $130,000.</p>
          </div>
        </div>
        """
        newton_urls = []

        def _fake_newton_get(url: str, accept: str = "text/html", timeout: int = 12) -> str:
            newton_urls.append(url)
            return sample_newton

        with mock.patch.object(_rt, "_http_get_text", side_effect=_fake_newton_get):
            nres = _rt.fetch_job_posting_from_url(
                "https://acceleratelearning.com/careers/?gnk=job&gni=8a78859e9e46f63e019e4ca1219c19ae"
            )
        self.assertTrue(nres["ok"])
        self.assertEqual(nres["source"], "paycor_newton_api")
        self.assertEqual(nres["company"], "Accelerate Learning")
        self.assertEqual(nres["role"], "Senior QA Analyst")
        self.assertEqual(nres["location"], "Remote")
        self.assertIn("$110,000", nres["salary_range"])
        self.assertEqual(
            newton_urls[0],
            "https://recruitingbypaycor.com/career/JobIntroduction.action?id=8a78859e9e46f63e019e4ca1219c19ae",
        )

        # Verify match_email_to_existing_app prefers active Tailoring app over Rejected app on same Workday tenant
        import gmail_sync as _gs
        wd_msg = {
            "subject": "Thank You for Applying!",
            "from": "Cambium Learning Workday <cambiumlearning@myworkday.com>",
            "to": "candidate@example.com",
            "body": "Thank you for applying for a position with our company. https://cambiumlearning.wd1.myworkdayjobs.com/camb",
        }
        apps = [
            {
                "slug": "cambium-old",
                "company": "Cambium Learning Group",
                "role": "Quality Integration Lead",
                "status": "Rejected",
                "job_url": "https://cambiumlearning.wd1.myworkdayjobs.com/camb/job/old_req-1",
            },
            {
                "slug": "cambium-new",
                "company": "Cambium Assessment, Inc.",
                "role": "Technical Project Manager II",
                "status": "Tailoring",
                "job_url": "https://cambiumlearning.wd1.myworkdayjobs.com/en-US/camb/job/new_req-2",
            },
        ]
        matched = _gs.match_email_to_existing_app(wd_msg, apps)
        self.assertIsNotNone(matched)
        assert matched is not None
        self.assertEqual(matched["slug"], "cambium-new")

        # Verify ATS-vendor-as-employer guard: other companies' Greenhouse ATS emails must NOT match Greenhouse
        gh_apps = [
            {
                "slug": "greenhouse-senior-implementation-consultant",
                "company": "Greenhouse",
                "role": "Senior Implementation Consultant",
                "status": "Applied",
                "job_url": "https://job-boards.greenhouse.io/greenhouse/jobs/8220443",
            }
        ]
        other_company_msg = {
            "subject": "Thank you for applying to Comfrt",
            "from": "no-reply@us.greenhouse-mail.io",
            "to": "candidate@example.com",
            "body": "Thanks for applying to Comfrt. We've received your application.",
        }
        stripe_code_msg = {
            "subject": "Security code for your application to Stripe",
            "from": "Greenhouse <no-reply@us.greenhouse-mail.io>",
            "to": "candidate@example.com",
            "body": "[image: Greenhouse Recruiting]\nCopy and paste this code: 96897555\n© 2026 Greenhouse",
        }
        real_gh_msg = {
            "subject": "Thank you for applying to Greenhouse!",
            "from": "no-reply@us.greenhouse-mail.io",
            "to": "candidate@example.com",
            "body": "Thank you for applying to the Senior Implementation Consultant role at Greenhouse!",
        }
        self.assertIsNone(_gs.match_email_to_existing_app(other_company_msg, gh_apps))
        self.assertIsNone(_gs.match_email_to_existing_app(stripe_code_msg, gh_apps))
        real_match = _gs.match_email_to_existing_app(real_gh_msg, gh_apps)
        self.assertIsNotNone(real_match)
        assert real_match is not None
        self.assertEqual(real_match["slug"], "greenhouse-senior-implementation-consultant")

        # Verify marketing newsletters & common-word company aliases (e.g. "Outside") don't false-match
        outside_apps = [
            {
                "slug": "gaia-gps-outside-qa-automation-engineer",
                "company": "Gaia GPS / Outside",
                "role": "QA Automation Engineer",
                "status": "Rejected",
                "job_url": "https://www.outsideinc.com/careers/",
            }
        ]
        k9_msg_1 = {
            "subject": "Do THIS With Your Dog's Toys!",
            "from": "Team K9 Tips <yourfriends@teamk9.com>",
            "to": "candidate@example.com",
            "body": "https://teamk9.com/collections/best-sellers?el=newsletter Welcome to Day 3! Outside, it's freezing.",
        }
        k9_msg_2 = {
            "subject": "Do THIS Before Training Outside!",
            "from": "Team K9 Tips <yourfriends@teamk9.com>",
            "to": "candidate@example.com",
            "body": "Why your dog listens at home but not outside.",
        }
        real_outside_msg = {
            "subject": "Thank you for applying to Outside",
            "from": "no-reply@us.greenhouse-mail.io",
            "to": "candidate@example.com",
            "body": "Thank you for your application for QA Automation Engineer at Outside!",
        }
        self.assertIsNone(_gs.match_email_to_existing_app(k9_msg_1, outside_apps))
        self.assertIsNone(_gs.match_email_to_existing_app(k9_msg_2, outside_apps))
        real_out = _gs.match_email_to_existing_app(real_outside_msg, outside_apps)
        self.assertIsNotNone(real_out)
        assert real_out is not None
        self.assertEqual(real_out["slug"], "gaia-gps-outside-qa-automation-engineer")

        # Verify Discover -> Google Sheet feed row mapping, deduplication, and backfill
        import passion_scout as _ps
        fake_jobs = [
            {
                "id": "ashby-acme-123",
                "company": "Acme EdTech",
                "role": "Partner Solutions Engineer",
                "domain_name": "EdTech",
                "fit_score": 92,
                "salary_range": "$125,000 - $145,000",
                "location": "Remote",
                "source": "Ashby (Acme)",
                "url": "https://jobs.ashbyhq.com/acme/123",
                "scout_note": "Strong K-12 integration fit.",
                "posted_at": "2026-12-17",
                "already_tracked": False,
            }
        ]
        posted_payloads = []

        class _FakeResp:
            def read(self) -> bytes:
                return json.dumps({
                    "ok": True,
                    "tabName": "Command Center Feed",
                    "createdTab": True,
                    "appended": 1,
                    "skippedDuplicates": 0,
                    "totalRows": 1,
                }).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        def _fake_urlopen(req, timeout=45):
            posted_payloads.append(json.loads(req.data.decode("utf-8")))
            return _FakeResp()

        fake_state: dict = {}
        with (
            mock.patch.object(_ps, "_load_sheet_feed_config", return_value={"enabled": True, "sheet_id": "sheet-abc", "tab_name": "Command Center Feed"}),
            mock.patch.object(_ps, "load_sync_state", side_effect=lambda: dict(fake_state)),
            mock.patch.object(_ps, "save_sync_state", side_effect=lambda s: fake_state.update(s)),
            mock.patch("gdrive_sync.get_webhook_url", return_value="https://script.google.com/macros/s/test/exec"),
            mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen),
        ):
            r1 = _ps.sync_discover_jobs_to_sheet(fake_jobs, backfill=False)
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["appended"], 1)
            self.assertEqual(len(posted_payloads), 1)
            self.assertEqual(posted_payloads[0]["action"], "append_sheet_rows")
            self.assertEqual(posted_payloads[0]["rows"][0][1], "Acme EdTech")
            self.assertEqual(posted_payloads[0]["rows"][0][11], "ashby-acme-123")

            # Second regular call should skip already-synced job locally without POSTing
            r2 = _ps.sync_discover_jobs_to_sheet(fake_jobs, backfill=False)
            self.assertTrue(r2["skipped"])
            self.assertEqual(len(posted_payloads), 1)

            # Backfill call should re-POST and let the Sheet dedupe
            r3 = _ps.sync_discover_jobs_to_sheet(fake_jobs, backfill=True)
            self.assertTrue(r3["ok"])
            self.assertEqual(len(posted_payloads), 2)


class NegativeTestingSuite(unittest.TestCase):
    """Explicit negative & adversarial tests verifying graceful failure on bad inputs, corrupt files, and upstream errors."""

    def test_negative_malformed_and_oversized_api_payloads_and_slug_traversal(self) -> None:
        import io
        import server as dash_server

        # 1. Oversized Content-Length raises PayloadTooLargeError (HTTP 413)
        handler = object.__new__(dash_server.DashboardHandler)
        handler.headers = {"Content-Length": str(dash_server.MAX_JSON_BODY_BYTES + 1)}
        handler.rfile = io.BytesIO(b"")
        with self.assertRaises(dash_server.PayloadTooLargeError):
            handler._read_json_body()

        # 2. Non-numeric Content-Length raises ValueError (HTTP 400)
        handler.headers = {"Content-Length": "not-a-number"}
        with self.assertRaises(ValueError):
            handler._read_json_body()

        # 3. Malformed JSON raises JSONDecodeError (HTTP 400)
        bad_json = b'{"company": "Acme", "role": '
        handler.headers = {"Content-Length": str(len(bad_json))}
        handler.rfile = io.BytesIO(bad_json)
        with self.assertRaises(json.JSONDecodeError):
            handler._read_json_body()

        # 4. Path-traversal & non-export files are rejected by _resolve_safe_export_file
        for bad_rel in (
            "../../etc/passwd",
            "..%2fmaster/profile.json",
            "tracker/applications.json",
            "tracker/auth_secret.key",
            "dashboard/server.py",
            "applications/../../master/master-resume.md",
        ):
            self.assertIsNone(dash_server.resolve_safe_export_file(ROOT_DIR, bad_rel), f"Should block {bad_rel}")

    def test_negative_corrupt_binary_uploads_and_broken_state_files(self) -> None:
        import resume_importer as _ri
        import resume_tailor as _rt

        # 1. Corrupt .docx (not a valid ZIP/OOXML container) fails cleanly
        res_docx = _ri.import_resume_file("corrupt.docx", b"NOT_A_ZIP_HEADER_BYTES_12345", use_ai_polish=False)
        self.assertFalse(res_docx.get("ok"))
        self.assertTrue(res_docx.get("error"))

        # 2. Corrupt/empty fake .pdf fails cleanly without crashing
        res_pdf = _ri.import_resume_file("corrupt.pdf", b"\x00\xff\xfe\xfd_garbage_bytes", use_ai_polish=False)
        self.assertFalse(res_pdf.get("ok"))
        self.assertTrue(res_pdf.get("error"))

        # 3. Truncated/corrupt AI quota cooldown file fails safe (0s blocked) instead of wedging AI calls
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_quota = Path(tmpdir) / "corrupt-quota.json"
            bad_quota.write_text("{truncated json", encoding="utf-8")
            with mock.patch.object(_rt, "_AI_QUOTA_FILE", bad_quota):
                self.assertEqual(_rt.ai_quota_blocked_seconds(), 0)

    def test_negative_hostile_url_schemes_and_broken_upstream_ats(self) -> None:
        import resume_tailor as _rt

        # 1. Hostile / non-HTTP URL schemes are rejected immediately without network I/O
        for bad_url in ("", "file:///etc/passwd", "javascript:alert(1)", "ftp://example.com/job", "not-a-url"):
            res = _rt.fetch_job_posting_from_url(bad_url)
            self.assertFalse(res["ok"], f"Should reject {bad_url!r}")
            self.assertTrue(res["error"])

        # 2. Upstream HTML 500 error page on BambooHR / Ashby / Workday APIs degrades cleanly to ok=False
        with mock.patch.object(_rt, "_http_get_text", return_value="<html><body>502 Bad Gateway</body></html>"):
            for ats_url in (
                "https://safetychain.bamboohr.com/careers/196",
                "https://jobs.ashbyhq.com/example/12345",
                "https://acme.wd1.myworkdayjobs.com/en-US/ext/job/Role_123",
            ):
                res = _rt.fetch_job_posting_from_url(ats_url)
                self.assertFalse(res["ok"])

        # 3. Network TimeoutError returns ok=False without raising uncaught exceptions
        with mock.patch.object(_rt, "_http_get_text", side_effect=TimeoutError("timed out")):
            res = _rt.fetch_job_posting_from_url("https://safetychain.bamboohr.com/careers/196")
            self.assertFalse(res["ok"])
            self.assertIn("timed out", res["error"].lower())


if __name__ == "__main__":
    unittest.main()
