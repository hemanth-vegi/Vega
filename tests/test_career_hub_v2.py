"""Deterministic, zero-network unit tests for Career Hub v2 (Multi-ATS, Hard Fit, 3-Signal Trust & Ghost Detection)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from career import connectors  # noqa: E402
from career import db as career_db  # noqa: E402
from career import matcher  # noqa: E402
from career import scam_shield  # noqa: E402


class MultiAtsParserTests(unittest.TestCase):
    def test_smartrecruiters_zero_total_found_returns_empty(self):
        payload = {"totalFound": 0, "content": [{"id": "123", "name": "DevOps Intern"}]}
        self.assertEqual(connectors.parse_smartrecruiters_payload(payload, "UnknownCo", "UnknownCo"), [])

    def test_smartrecruiters_normalizes_valid_posting(self):
        payload = {
            "totalFound": 1,
            "content": [
                {
                    "id": "744000123456",
                    "name": "DevOps Cloud Intern",
                    "releasedDate": "2026-12-16T09:00:00.000Z",
                    "location": {"city": "Chennai", "region": "TN", "country": "in", "remote": False},
                    "experienceLevel": {"label": "Internship"},
                    "typeOfEmployment": {"label": "Intern"},
                    "department": {"label": "Cloud Platform"},
                },
                {
                    "id": "744000999999",
                    "name": "Manager, Internal Audit",
                    "releasedDate": "2026-12-16T09:00:00.000Z",
                    "location": {"city": "Bengaluru", "country": "in", "remote": False},
                    "experienceLevel": {"label": "Mid-Senior level"},
                    "typeOfEmployment": {"label": "Full-time"},
                    "department": {"label": "Finance"},
                },
            ],
        }
        jobs = connectors.parse_smartrecruiters_payload(payload, "Freshworks", "Freshworks")
        self.assertEqual(len(jobs), 1)
        j = jobs[0]
        self.assertEqual(j["url"], "https://jobs.smartrecruiters.com/Freshworks/744000123456")
        self.assertEqual(j["location"], "Chennai, India")
        self.assertTrue(connectors.is_india_location(j))
        self.assertEqual(j["posted_at"], "2026-12-16T09:00:00.000Z")
        self.assertEqual(j["experience_level"], "Internship")
        self.assertEqual(j["employment_type"], "Intern")
        self.assertEqual(j["track"], "devops_cloud")
        self.assertEqual(j["level"], "intern")

    def test_workable_normalizes_valid_posting(self):
        payload = {
            "jobs": [
                {
                    "title": "Junior Python Backend Developer",
                    "url": "https://apply.workable.com/acme/j/ABC123/",
                    "application_url": "https://apply.workable.com/acme/j/ABC123/apply/",
                    "city": "Bengaluru",
                    "state": "Karnataka",
                    "country": "IN",
                    "telecommuting": True,
                    "employment_type": "Full-time",
                    "published_on": "2026-12-15",
                    "department": "Engineering",
                },
                {
                    "title": "Talent Acquisition Intern - IT Recruitment",
                    "url": "https://apply.workable.com/acme/j/HR001/",
                    "city": "Mumbai",
                    "country": "India",
                    "department": "People Operations",
                },
            ]
        }
        jobs = connectors.parse_workable_payload(payload, "acme", "Acme")
        self.assertEqual(len(jobs), 1)
        j = jobs[0]
        self.assertEqual(j["url"], "https://apply.workable.com/acme/j/ABC123/apply/")
        self.assertIn("Bengaluru", j["location"])
        self.assertIn("India", j["location"])
        self.assertIn("Remote", j["location"])
        self.assertEqual(j["posted_at"], "2026-12-15")
        self.assertEqual(j["employment_type"], "Full-time")
        self.assertEqual(j["department"], "Engineering")
        self.assertEqual(j["track"], "swe_backend")
        self.assertEqual(j["level"], "fresher_entry")

    def test_ashby_skips_unlisted_and_reads_published_at(self):
        payload = {
            "jobs": [
                {
                    "id": "unlisted-1",
                    "title": "Cloud Intern",
                    "location": "Bengaluru, India",
                    "isListed": False,
                    "publishedAt": "2026-12-17T08:00:00Z",
                },
                {
                    "id": "listed-2",
                    "title": "Platform Engineering Intern",
                    "location": "Remote",
                    "secondaryLocations": [{"location": "Hyderabad, India"}],
                    "isListed": True,
                    "publishedAt": "2026-12-17T08:00:00Z",
                    "employmentType": "Intern",
                    "isRemote": True,
                },
            ]
        }
        jobs = connectors.parse_ashby_payload(payload, "signoz", "SigNoz")
        self.assertEqual(len(jobs), 1)
        self.assertIn("listed-2", jobs[0]["url"])
        self.assertEqual(jobs[0]["posted_at"], "2026-12-17T08:00:00Z")
        self.assertIn("Hyderabad", jobs[0]["location"])

    def test_lever_converts_millisecond_epoch_created_at(self):
        ts_ms = int(datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
        payload = [
            {
                "text": "SRE Intern",
                "hostedUrl": "https://jobs.lever.co/paytm/sre-1",
                "createdAt": ts_ms,
                "categories": {"location": "Noida, India", "department": "Engineering", "commitment": "Intern"},
                "descriptionPlain": "Linux, Docker, Kubernetes, Python automation.",
            }
        ]
        jobs = connectors.parse_lever_payload(payload, "paytm", "Paytm")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["posted_at"], "2026-12-10T12:00:00+00:00")
        self.assertTrue(connectors.is_india_location(jobs[0]))

    def test_greenhouse_detects_india_city_in_offices_and_metadata(self):
        payload = {
            "jobs": [
                {
                    "id": 42,
                    "title": "Associate Cloud Engineer",
                    "absolute_url": "https://boards.greenhouse.io/razorpaysoftwareprivatelimited/jobs/42",
                    "location": {"name": "Multiple Locations"},
                    "offices": [{"name": "Bengaluru HQ"}],
                    "metadata": [{"name": "Work Hub", "value": "Karnataka, India"}],
                    "departments": [{"name": "Infrastructure"}],
                    "updated_at": "2026-12-18T10:00:00Z",
                    "content": "<p>AWS Linux Docker Python CI/CD</p>",
                }
            ]
        }
        jobs = connectors.parse_greenhouse_payload(payload, "razorpaysoftwareprivatelimited", "Razorpay")
        self.assertEqual(len(jobs), 1)
        self.assertIn("Bengaluru", jobs[0]["location"])
        self.assertTrue(connectors.is_india_location(jobs[0]))


class HardFitAndScoringTests(unittest.TestCase):
    def test_non_tech_and_senior_roles_excluded_and_low_scored(self):
        noise_cases = [
            ("Talent Acquisition Intern - IT Recruitment", "People Operations", ""),
            ("Manager, Internal Audit", "Finance & Audit", ""),
            ("Assistant Program Manager", "Operations", ""),
        ]
        for role, dept, jd in noise_cases:
            with self.subTest(role=role):
                self.assertFalse(connectors.is_role_relevant(role, "Bengaluru, India", department=dept))
                res = matcher.match_job_and_tailor(jd, company="Acme", role=role, department=dept)
                self.assertEqual(res["track"], "non_tech")
                self.assertLessEqual(res["match_score"], 12)
                if "Manager" in role:
                    self.assertEqual(res["level"], "senior_mgmt")

    def test_high_signal_devops_intern_scores_high(self):
        jd = (
            "DevOps & Cloud Intern working with Linux, Docker, Kubernetes, AWS, Python, "
            "CI/CD pipelines, Git, GitHub Actions, and Bash automation."
        )
        with mock.patch.object(matcher, "PROFILE_PATH", str(PROJECT_ROOT / "nonexistent_profile.json")):
            res = matcher.match_job_and_tailor(jd, company="Razorpay", role="DevOps Cloud Intern")
        self.assertEqual(res["track"], "devops_cloud")
        self.assertEqual(res["level"], "intern")
        self.assertGreaterEqual(res["match_score"], 75)

    def test_jd_demanding_5_plus_years_is_not_fresher_entry(self):
        jd = "We require 5+ years of production backend engineering experience in Java and Go."
        self.assertEqual(matcher.classify_job_level("Associate Software Engineer", "", jd), "mid")
        self.assertEqual(matcher.classify_job_level("Backend Engineering Intern", "", jd), "senior_mgmt")


class ThreeSignalTrustAndGhostTests(unittest.TestCase):
    def test_official_ats_without_salary_is_never_quarantined(self):
        fake_llm_result = {
            "scam_score": 85,
            "risk_level": "HIGH_RISK",
            "red_flags": ["Salary not disclosed", "Role is senior"],
            "verification_tip": "Check portal.",
        }
        with mock.patch.object(scam_shield, "run_llm_credibility_audit", return_value=fake_llm_result):
            res = scam_shield.audit_job_listing(
                "Join our engineering team to build distributed Linux services with Go and Kubernetes.",
                company="Databricks",
                role="Software Engineer",
                url="https://boards.greenhouse.io/databricks/jobs/12345",
            )
        self.assertEqual(res["risk_level"], "LOW_RISK")
        self.assertEqual(res["trust_label"], "ATS_VERIFIED")
        self.assertTrue(res["ats_verified"])

    def test_spoofed_ats_domain_is_not_treated_as_official(self):
        self.assertFalse(scam_shield.is_official_ats_url("https://evil.example.com/boards.greenhouse.io/fake"))
        self.assertTrue(scam_shield.is_official_ats_url("https://jobs.smartrecruiters.com/Freshworks/123"))
        self.assertTrue(scam_shield.is_official_ats_url("https://apply.workable.com/acme/j/123/"))

    def test_freshness_classifies_fresh_active_stale_and_unknown(self):
        now = datetime(2026, 12, 19, 0, 0, 0, tzinfo=timezone.utc)
        fresh = scam_shield.compute_freshness((now - timedelta(days=3)).isoformat(), now=now)
        active = scam_shield.compute_freshness((now - timedelta(days=20)).isoformat(), now=now)
        stale = scam_shield.compute_freshness((now - timedelta(days=62)).isoformat(), now=now)
        unknown = scam_shield.compute_freshness(None, now=now)

        self.assertEqual(fresh["freshness"], "FRESH")
        self.assertEqual(fresh["age_days"], 3)
        self.assertEqual(active["freshness"], "ACTIVE")
        self.assertEqual(stale["freshness"], "STALE")
        self.assertTrue(stale["is_stale"])
        self.assertIn("Possible Ghost", stale["freshness_label"])
        self.assertEqual(unknown["freshness"], "UNKNOWN_AGE")
        self.assertFalse(unknown["is_stale"])

    def test_real_scam_jd_is_quarantined(self):
        scam_text = (
            "Urgent hiring! Pay Rs 1500 registration fee and contact HR on WhatsApp only at wa.me/919999999999."
        )
        res = scam_shield.audit_job_listing(
            scam_text,
            company="FakeCorp",
            role="Python Intern",
            url="https://bit.ly/fake-intern",
        )
        self.assertEqual(res["risk_level"], "HIGH_RISK")
        self.assertEqual(res["trust_label"], "QUARANTINED")
        self.assertGreaterEqual(res["scam_score"], 75)


class ConcurrentScanCacheAndDbTests(unittest.TestCase):
    def tearDown(self):
        connectors.clear_board_cache()

    def test_concurrent_scan_isolates_single_board_failure(self):
        fake_wl = [
            {"company_name": "GoodCo", "ats_type": "greenhouse", "board_slug": "goodco", "enabled": 1},
            {"company_name": "BrokenCo", "ats_type": "lever", "board_slug": "brokenco", "enabled": 1},
            {"company_name": "SRCo", "ats_type": "smartrecruiters", "board_slug": "srco", "enabled": 1},
        ]
        good_jobs = [
            {
                "source": "Greenhouse (GoodCo)",
                "company": "GoodCo",
                "role": "DevOps Intern",
                "location": "Bengaluru, India",
                "url": "https://boards.greenhouse.io/goodco/jobs/1",
                "track": "devops_cloud",
                "level": "intern",
                "freshness": "FRESH",
            }
        ]
        with mock.patch("llm.engine.is_offline_or_low_data", return_value=(False, "auto")), \
             mock.patch.object(connectors, "get_watchlist", return_value=fake_wl), \
             mock.patch.object(connectors, "fetch_greenhouse_board", return_value=good_jobs), \
             mock.patch.object(connectors, "fetch_lever_postings", side_effect=TimeoutError("board timed out")), \
             mock.patch.object(connectors, "fetch_smartrecruiters_board", return_value=[]), \
             mock.patch.object(connectors, "fetch_remotive_jobs", return_value=[]), \
             mock.patch.object(connectors, "fetch_remoteok_jobs", return_value=[]), \
             mock.patch.object(connectors, "fetch_arbeitnow_jobs", return_value=[]):
            res = connectors.scan_all_feeds(include_adzuna=False, force_refresh=True, max_workers=4)

        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["total_discovered"], 1)
        self.assertEqual(res["telemetry"]["boards_failed"], 1)
        self.assertEqual(res["telemetry"]["india_roles"], 1)
        self.assertEqual(res["telemetry"]["tech_intern_fresher"], 1)

    def test_board_cache_avoids_duplicate_http_and_force_refresh_bypasses(self):
        calls = {"count": 0}

        class FakeResp:
            status_code = 200

            @staticmethod
            def json():
                return {"jobs": [{"id": 1, "title": "Cloud Intern", "location": {"name": "Pune, India"}}]}

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url):
                calls["count"] += 1
                return FakeResp()

        connectors.clear_board_cache()
        with mock.patch("httpx.Client", FakeClient):
            connectors.fetch_greenhouse_board("cachedco", "CachedCo", force_refresh=False)
            connectors.fetch_greenhouse_board("cachedco", "CachedCo", force_refresh=False)
            self.assertEqual(calls["count"], 1)
            connectors.fetch_greenhouse_board("cachedco", "CachedCo", force_refresh=True)
            self.assertEqual(calls["count"], 2)

    def test_watchlist_crud_and_dismiss_persist_in_temp_db(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "jobs.db")
            with mock.patch.object(career_db, "get_db_path", return_value=db_path):
                career_db.init_db()
                career_db.add_watchlist_company("CustomSR", "smartrecruiters", "CustomSR")
                names = {r["company_name"] for r in career_db.get_watchlist()}
                self.assertIn("CustomSR", names)
                self.assertTrue(career_db.remove_watchlist_company(company_name="CustomSR"))
                self.assertNotIn("CustomSR", {r["company_name"] for r in career_db.get_watchlist()})

                jid = career_db.save_job({
                    "company": "Acme",
                    "role": "Cloud Intern",
                    "url": "https://boards.greenhouse.io/acme/jobs/77",
                    "location": "Bengaluru, India",
                    "scam_risk": "LOW_RISK",
                    "match_score": 82,
                    "track": "devops_cloud",
                    "level": "intern",
                    "freshness": "FRESH",
                    "age_days": 2,
                })
                self.assertEqual(len(career_db.list_jobs()), 1)
                self.assertTrue(career_db.dismiss_job(jid, dismissed=True))
                self.assertEqual(len(career_db.list_jobs()), 0)
                # Re-scan must preserve dismissed=1
                career_db.save_job({
                    "company": "Acme",
                    "role": "Cloud Intern",
                    "url": "https://boards.greenhouse.io/acme/jobs/77",
                    "match_score": 85,
                })
                self.assertEqual(len(career_db.list_jobs()), 0)
                self.assertEqual(len(career_db.list_jobs(include_dismissed=True)), 1)

    def test_validate_ats_slug_handles_smartrecruiters_total_found(self):
        class FakeResp:
            status_code = 200

            def __init__(self, payload):
                self._payload = payload

            def json(self):
                return self._payload

        class FakeClient:
            payload = {}

            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url):
                return FakeResp(self.payload)

        FakeClient.payload = {"totalFound": 0, "content": []}
        with mock.patch("httpx.Client", FakeClient):
            res_empty = connectors.validate_ats_slug("smartrecruiters", "NoSuchCompany")
        self.assertFalse(res_empty["ok"])
        self.assertEqual(res_empty["open_jobs"], 0)

        FakeClient.payload = {
            "totalFound": 2,
            "content": [
                {"name": "DevOps Intern", "location": {"city": "Chennai", "country": "in"}},
                {"name": "Backend Engineer", "location": {"city": "Bengaluru", "country": "in"}},
            ],
        }
        with mock.patch("httpx.Client", FakeClient):
            res_ok = connectors.validate_ats_slug("smartrecruiters", "Freshworks")
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["open_jobs"], 2)
        self.assertEqual(res_ok["india_jobs"], 2)


if __name__ == "__main__":
    unittest.main()
