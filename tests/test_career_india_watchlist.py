"""Offline unit tests for India career watchlist seeding, India/APAC location filtering, Adzuna defaults, and Career UI counts."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from career import connectors as career_connectors  # noqa: E402
from career import db as career_db  # noqa: E402


class LocationClassificationTests(unittest.TestCase):
    def test_india_location_accepts_cities_and_rejects_foreign_regions(self):
        accepted = [
            "India",
            "Bengaluru, India",
            "Bangalore",
            "Hyderabad",
            "Chennai",
            "Pune",
            "Mumbai",
            "Gurugram",
            "Gurgaon",
            "Noida",
            "Delhi NCR",
            "Kolkata",
            "Remote - India",
            "Hybrid - Bengaluru",
        ]
        for loc in accepted:
            with self.subTest(accepted=loc):
                self.assertTrue(career_connectors.is_india_location({"location": loc, "role": "Software Engineer"}))
                self.assertEqual(career_connectors.classify_location_scope({"location": loc}), "india")

        rejected = [
            "Remote - United States",
            "Remote - US",
            "Home based - EMEA",
            "New York, NY",
            "Indianapolis, IN",
        ]
        for loc in rejected:
            with self.subTest(rejected=loc):
                self.assertFalse(career_connectors.is_india_location({"location": loc, "role": "Software Engineer"}))

    def test_worldwide_and_apac_remote_classification(self):
        accepted = [
            {"role": "Cloud Engineer", "location": "Home based - Worldwide"},
            {"role": "DevOps Engineer", "location": "Remote - Global"},
            {"role": "Platform Intern", "location": "Anywhere"},
            {"role": "SRE", "location": "APAC"},
            {"role": "Support Engineer", "location": "Remote - Asia Pacific"},
        ]
        for job in accepted:
            with self.subTest(accepted=job):
                self.assertTrue(career_connectors.is_worldwide_or_apac_remote(job))

        rejected = [
            {"role": "Software Engineer", "location": "Home based - Americas"},
            {"role": "DevOps", "location": "Remote - US"},
            {"role": "DevOps", "location": "Remote - United States"},
            {"role": "SRE", "location": "Home based - EMEA"},
            {"role": "Enterprise Sales Engineer - France", "location": "Worldwide"},
        ]
        for job in rejected:
            with self.subTest(rejected=job):
                self.assertFalse(career_connectors.is_worldwide_or_apac_remote(job))

    def test_frontend_career_js_filter_parity_via_node(self):
        career_js = (PROJECT_ROOT / "web" / "career.js").read_text(encoding="utf-8")
        self.assertIn("job.status === \"Ignored_Scam\"", career_js)
        self.assertIn("setBadge(\"india\", indiaCount)", career_js)
        self.assertIn("setBadge(\"worldwide-remote\", worldwideCount)", career_js)

        node_script = r"""
        const fs = require('fs');
        const code = fs.readFileSync('web/career.js', 'utf8');
        const matchIndia = code.match(/const INDIA_ONLY_REGEX = (\/.*?\/i);/);
        const matchWorld = code.match(/const WORLDWIDE_REMOTE_INDICATOR_REGEX = (\/.*?\/i);/);
        const matchReject = code.match(/const NON_INDIA_REGION_RESTRICTION_REGEX = (\/.*?\/i);/);
        if (!matchIndia || !matchWorld || !matchReject) throw new Error('Missing regexes in web/career.js');
        const INDIA = eval(matchIndia[1]);
        const WORLD = eval(matchWorld[1]);
        const REJECT = eval(matchReject[1]);
        const isIndia = (j) => INDIA.test(`${j.location || ''} ${j.role || ''}`);
        const isWorld = (j) => {
          const l = (j.location || '').toLowerCase();
          const r = (j.role || '').toLowerCase();
          const c = `${l} ${r}`.trim();
          if (!WORLD.test(c)) return false;
          if (INDIA.test(c)) return true;
          return !(REJECT.test(l) || REJECT.test(r));
        };
        if (!isIndia({location: 'Hybrid - Bengaluru'})) throw new Error('Bengaluru failed');
        if (!isIndia({location: 'Remote - India'})) throw new Error('Remote - India failed');
        if (isIndia({location: 'Remote - United States'})) throw new Error('US matched India');
        if (isIndia({location: 'Home based - EMEA'})) throw new Error('EMEA matched India');
        if (!isWorld({location: 'Home based - Worldwide'})) throw new Error('Worldwide failed');
        if (!isWorld({location: 'APAC'})) throw new Error('APAC failed');
        if (isWorld({location: 'Home based - Americas'})) throw new Error('Americas matched Worldwide');
        if (isWorld({location: 'Remote - US'})) throw new Error('Remote - US matched Worldwide');
        console.log('OK');
        """
        proc = subprocess.run(["node", "-e", node_script], cwd=str(PROJECT_ROOT), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)


class WatchlistMigrationAndAdzunaTests(unittest.TestCase):
    def test_watchlist_migration_appends_india_companies_idempotently(self):
        legacy_count = len(career_db.DEFAULT_WATCHLIST_COMPANIES) - len(career_db.INDIA_HIRING_WATCHLIST_COMPANIES)
        self.assertGreaterEqual(legacy_count, 50)
        legacy_companies = career_db.DEFAULT_WATCHLIST_COMPANIES[:legacy_count]

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "jobs.db")
            conn = sqlite3.connect(db_path)
            conn.execute("""
                CREATE TABLE watchlist_companies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    company_name TEXT UNIQUE,
                    ats_type TEXT,
                    board_slug TEXT,
                    enabled INTEGER DEFAULT 1
                );
            """)
            for name, ats, slug in legacy_companies:
                conn.execute(
                    "INSERT INTO watchlist_companies (company_name, ats_type, board_slug, enabled) VALUES (?, ?, ?, 1)",
                    (name, ats, slug),
                )
            conn.commit()
            conn.close()

            with mock.patch.object(career_db, "get_db_path", return_value=db_path):
                career_db.init_db()
                first_wl = career_db.get_watchlist()
                self.assertEqual(len(first_wl), len(career_db.DEFAULT_WATCHLIST_COMPANIES))

                names = {row["company_name"] for row in first_wl}
                for india_name in ("Razorpay", "Paytm", "Meesho", "CRED", "Databricks", "Zscaler", "Groww"):
                    self.assertIn(india_name, names)

                # Idempotent second pass inserts 0 duplicate companies
                inserted_again = career_db.seed_default_watchlist()
                self.assertEqual(inserted_again, 0)
                second_wl = career_db.get_watchlist()
                self.assertEqual(len(second_wl), len(first_wl))

    def test_adzuna_defaults_to_india_country_when_unset(self):
        seen_urls = []

        class FakeResp:
            status_code = 200

            @staticmethod
            def json():
                return {
                    "results": [
                        {
                            "title": "DevOps Intern",
                            "company": {"display_name": "Acme India"},
                            "location": {"display_name": "Bengaluru, India"},
                            "redirect_url": "https://example.com/job/1",
                            "description": "Linux Python Docker",
                        }
                    ]
                }

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url, params=None):
                seen_urls.append(url)
                return FakeResp()

        env_updates = {"ADZUNA_APP_ID": "test_id", "ADZUNA_APP_KEY": "test_key"}
        with mock.patch.dict(os.environ, env_updates, clear=False), \
             mock.patch("httpx.Client", FakeClient):
            os.environ.pop("ADZUNA_COUNTRY", None)
            res = career_connectors.fetch_adzuna_india_jobs()

        self.assertEqual(seen_urls, ["https://api.adzuna.com/v1/api/jobs/in/search/1"])
        self.assertEqual(len(res.get("jobs", [])), 1)
        self.assertEqual(res["jobs"][0]["source"], "Adzuna India")

    def test_index_html_contains_live_location_count_badges(self):
        html = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="count-india"', html)
        self.assertIn('id="count-worldwide-remote"', html)


if __name__ == "__main__":
    unittest.main()
