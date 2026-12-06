#!/usr/bin/env python3
"""
Automated stdlib unit tests for Job Search Command Center security boundaries,
local resume parsing, ATS fit scoring, and state work-search configuration.

Run:
  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "scripts"))
sys.path.insert(0, str(ROOT_DIR / "dashboard"))

from build_docs import build_single_markdown  # noqa: E402
from gmail_sync import (  # noqa: E402
    _extract_custom_job_domain_alias,
    classify_email,
    extract_company_and_role,
    match_email_to_existing_app,
)
from job_discovery import (  # noqa: E402
    _candidate_ats_slugs,
    _fetch_himalayas_jobs,
    _fetch_hn_whoishiring_jobs,
    _fetch_linkedin_guest_jobs,
    _fetch_workingnomads_jobs,
    _fetch_wwr_direct_ats_leads,
    get_curated_board_launchers,
    resolve_direct_ats_job,
)
import job_discovery  # noqa: E402
from job_manager import analyze_fit  # noqa: E402
from passion_scout import (  # noqa: E402
    _fetch_board_bamboohr,
    _fetch_board_smartrecruiters,
    _fetch_board_workday,
    _is_valid_ats_token,
    _normalize_ats_token,
    _scrub_pii,
)
from question_crafter import (  # noqa: E402
    _detect_product_audit_target,
    _extract_resume_context,
    _synthesize_structured_answer,
)
from resume_importer import MAX_UPLOAD_BYTES, import_resume_file  # noqa: E402
from resume_tailor import tailor_resume_and_cover_letter, validate_public_http_url  # noqa: E402
from server import _is_loopback_origin, resolve_safe_export_file  # noqa: E402
from slack_notify import save_slack_config  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
