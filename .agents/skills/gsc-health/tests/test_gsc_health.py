from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[4]
SCRIPT_DIR = ROOT / ".agents" / "skills" / "gsc-health" / "scripts"
MODULE_DIR = ROOT / ".agents" / "skills" / "seo-machine" / "data_sources" / "modules"
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(MODULE_DIR))

from google_search_console import GoogleSearchConsole
from gsc_health_lib import (
    SCHEMA_VERSION,
    build_findings,
    classify_url_type,
    compare_audits,
    load_environment,
    normalize_audit,
    reconcile_dashboard_snapshot,
    render_markdown,
    summarize_indexing,
    validate_environment,
)


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200):
        self.body = body
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self) -> bytes:
        return self.body


def bare_gsc(submitted: list[dict]) -> GoogleSearchConsole:
    client = GoogleSearchConsole.__new__(GoogleSearchConsole)
    client.site_url = "https://example.com/"
    client.list_sitemaps = lambda: submitted
    client._robots_sitemap_urls = lambda: {
        "url": "https://example.com/robots.txt",
        "reachable": True,
        "sitemaps": ["https://example.com/sitemap.xml"],
    }
    return client


class SitemapFaultToleranceTests(unittest.TestCase):
    def test_submitted_404_does_not_abort_valid_sitemap(self):
        client = bare_gsc([
            {"path": "https://example.com/sitemap.xml", "errors": 0, "warnings": 0, "contents": []},
            {"path": "https://example.com/news-sitemap.xml", "errors": 2, "warnings": 0, "contents": []},
        ])
        valid_xml = b"""<?xml version='1.0'?><urlset xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'><url><loc>https://example.com/page</loc></url></urlset>"""

        def urlopen(request, timeout=30):
            url = request.full_url
            if url.endswith("news-sitemap.xml"):
                raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
            return FakeResponse(valid_xml)

        with patch("google_search_console.urllib.request.urlopen", side_effect=urlopen):
            result = client.discover_sitemap_urls(max_urls=20)

        self.assertEqual(result["urls"], ["https://example.com/page"])
        self.assertEqual(len(result["failures"]), 1)
        self.assertEqual(result["failures"][0]["http_status"], 404)
        news = next(row for row in result["sitemaps"] if row["url"].endswith("news-sitemap.xml"))
        self.assertTrue(news["submitted_in_gsc"])
        self.assertFalse(news["advertised_in_robots"])
        self.assertFalse(news["reachable"])
        self.assertEqual(news["gsc_errors"], 2)

    def test_malformed_sitemap_is_recorded_while_other_sitemap_succeeds(self):
        client = bare_gsc([
            {"path": "https://example.com/sitemap.xml", "errors": 0, "warnings": 0, "contents": []},
            {"path": "https://example.com/bad.xml", "errors": 1, "warnings": 0, "contents": []},
        ])
        valid_xml = b"<urlset><url><loc>https://example.com/good</loc></url></urlset>"

        def urlopen(request, timeout=30):
            if request.full_url.endswith("bad.xml"):
                return FakeResponse(b"<urlset><url>")
            return FakeResponse(valid_xml)

        with patch("google_search_console.urllib.request.urlopen", side_effect=urlopen):
            result = client.discover_sitemap_urls(max_urls=20)

        self.assertEqual(result["urls"], ["https://example.com/good"])
        self.assertEqual(result["failures"][0]["error_type"], "malformed_xml")


class EnvironmentTests(unittest.TestCase):
    def test_root_env_wins_and_relative_credentials_resolve_from_root(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = root / "config"
            config.mkdir(parents=True)
            credentials = root / "secrets" / "gsc.json"
            credentials.parent.mkdir()
            credentials.write_text("{}", encoding="utf-8")
            (root / ".env").write_text(
                "GSC_SITE_URL=https://root.example/\nGSC_CREDENTIALS_PATH=secrets/gsc.json\n",
                encoding="utf-8",
            )
            (config / ".env").write_text(
                "GSC_SITE_URL=https://config.example/\nSECRET_SHOULD_NOT_PRINT=value\n",
                encoding="utf-8",
            )
            environ: dict[str, str] = {}
            load_environment(root, environ)
            validation = validate_environment(root, environ)

        self.assertEqual(environ["GSC_SITE_URL"], "https://root.example/")
        self.assertTrue(validation["ok"])
        self.assertTrue(validation["credentials_file_readable"])


class InspectionResilienceTests(unittest.TestCase):
    def test_transient_failure_retries_with_bounded_attempts(self):
        client = GoogleSearchConsole.__new__(GoogleSearchConsole)
        attempts = {"count": 0}

        def inspect(url):
            attempts["count"] += 1
            if attempts["count"] < 3:
                raise urllib.error.URLError("temporary")
            return {"url": url, "index_status": "PASS"}

        client.inspect_url = inspect
        result = client._inspect_url_with_retry(
            "https://example.com/page", max_retries=2, backoff_seconds=0
        )
        self.assertEqual(result["index_status"], "PASS")
        self.assertEqual(result["attempts"], 3)

    def test_batch_reuses_successful_same_window_results(self):
        client = GoogleSearchConsole.__new__(GoogleSearchConsole)
        calls = []
        progress = []

        def inspect_with_retry(url, max_retries=2, backoff_seconds=1.0):
            calls.append(url)
            return {"url": url, "index_status": "NEUTRAL", "coverage_state": "Discovered - currently not indexed"}

        client._inspect_url_with_retry = inspect_with_retry
        previous = {
            "https://example.com/indexed": {
                "url": "https://example.com/indexed",
                "index_status": "PASS",
                "coverage_state": "Submitted and indexed",
            }
        }
        result = client.inspect_urls_batch(
            ["https://example.com/indexed", "https://example.com/new"],
            previous_results=previous,
            progress_callback=lambda completed, total, errors, row: progress.append(
                (completed, total, errors, row["url"])
            ),
        )
        self.assertEqual(calls, ["https://example.com/new"])
        self.assertEqual(result["summary"]["resumed"], 1)
        self.assertEqual(result["summary"]["indexed"], 1)
        self.assertEqual(result["summary"]["not_indexed"], 1)
        self.assertEqual(progress, [(2, 2, 0, "https://example.com/new")])

    def test_quota_and_permission_errors_are_distinct(self):
        quota = GoogleSearchConsole.classify_inspection_error(Exception("quota exceeded"))
        permission = GoogleSearchConsole.classify_inspection_error(Exception("permission denied"))
        self.assertEqual(quota["error_type"], "quota_error")
        self.assertEqual(permission["error_type"], "permission_error")


class CompatibilityTests(unittest.TestCase):
    def test_url_types_separate_commercial_articles_and_archives(self):
        cases = {
            "https://example.com/compare/plan": "commercial_comparison",
            "https://example.com/blog/guides/article-slug": "article",
            "https://example.com/blog/en/tag/inventory": "tag_archive",
            "https://example.com/blog/en/series/example": "series_archive",
            "https://example.com/blog/es": "article",
        }
        self.assertEqual({url: classify_url_type(url) for url in cases}, cases)

    def test_indexing_summary_counts_exclusions_by_url_type(self):
        summary = summarize_indexing([
            {
                "url": "https://example.com/compare/plan",
                "index_status": "NEUTRAL",
                "coverage_state": "Crawled - currently not indexed",
            },
            {
                "url": "https://example.com/blog/en/tag/inventory",
                "index_status": "NEUTRAL",
                "coverage_state": "Crawled - currently not indexed",
            },
        ])
        self.assertEqual(summary["excluded_by_url_type"]["commercial_comparison"], 1)
        self.assertEqual(summary["excluded_by_url_type"]["tag_archive"], 1)

    def test_dashboard_reconciliation_keeps_all_known_totals_separate(self):
        dashboard = {
            "page_indexing": {
                "primary_sitemap": {"discovered": 154, "indexed": 127, "not_indexed": 27},
                "all_known": {"indexed": 128, "not_indexed": 175},
            }
        }
        reconciled = reconcile_dashboard_snapshot(
            dashboard,
            {"report_scope": "primary_sitemap_url_inspection", "summary": {"total": 20, "indexed": 18, "not_indexed": 2}},
        )
        self.assertFalse(reconciled["scope_reconciliation"]["like_for_like_complete"])
        self.assertIsNone(reconciled["scope_reconciliation"]["differences_when_complete"]["indexed"])
        self.assertEqual(reconciled["all_known_context"]["comparison_policy"], "context_only_not_compared_to_primary_sitemap")

    def test_legacy_issues_are_read_and_compared(self):
        previous = {
            "run_at_utc": "2026-03-06T00:00:00Z",
            "issues": [
                {
                    "url": "https://example.com/pricing",
                    "type": "not_indexed",
                    "coverage_state": "URL is unknown to Google",
                }
            ],
        }
        current = {
            "schema_version": SCHEMA_VERSION,
            "run_at_utc": "2026-08-09T00:00:00Z",
            "sections": {
                "indexing": {
                    "records": [
                        {
                            "url": "https://example.com/pricing",
                            "index_status": "PASS",
                            "coverage_state": "Submitted and indexed",
                        }
                    ]
                }
            },
        }
        comparison = compare_audits(previous, current)
        self.assertEqual(comparison["newly_indexed"], ["https://example.com/pricing"])
        self.assertEqual(normalize_audit(previous)["schema_version"], "legacy")

    def test_report_generation_includes_required_sections(self):
        audit = {
            "schema_version": SCHEMA_VERSION,
            "run_at_utc": "2026-08-09T00:00:00Z",
            "site_url": "https://example.com/",
            "status": "complete",
            "sections": {
                "sitemaps": [],
                "indexing": {"summary": {"total": 0, "indexed": 0, "not_indexed": 0, "errors": 0}, "records": [], "reason_counts": {}},
                "content_decay": [],
                "cannibalization": [],
                "https": {},
                "core_web_vitals": {},
                "devices": [],
                "countries": [],
                "merchant_listings": {},
                "product_snippets": {},
            },
            "findings": [],
            "limitations": ["Test limitation"],
        }
        report = render_markdown(audit)
        for heading in (
            "## Executive health summary",
            "## Sitemap status",
            "## Sitemap URL Inspection results",
            "## Core Web Vitals",
            "## Audit limitations",
            "## Prioritized recommendations",
        ):
            self.assertIn(heading, report)

    def test_cwv_status_changes_are_compared(self):
        previous = {
            "sections": {
                "core_web_vitals": {
                    "lab_fallback_results": [
                        {
                            "url": "https://example.com/",
                            "strategy": "mobile",
                            "cwv_status": "good/unknown/good",
                        }
                    ]
                }
            }
        }
        current = {
            "sections": {
                "core_web_vitals": {
                    "lab_fallback_results": [
                        {
                            "url": "https://example.com/",
                            "strategy": "mobile",
                            "cwv_status": "needs-improvement/unknown/good",
                        }
                    ]
                }
            }
        }
        comparison = compare_audits(previous, current)
        self.assertEqual(len(comparison["cwv_regressions"]), 1)
        self.assertEqual(comparison["cwv_regressions"][0]["metric"], "lcp")

    def test_persistent_exclusions_are_highlighted(self):
        row = {
            "url": "https://example.com/blog/guides/pillar",
            "index_status": "NEUTRAL",
            "coverage_state": "Crawled - currently not indexed",
        }
        previous = {"run_at_utc": "2026-01-01T00:00:00Z", "records": [row]}
        current = {"run_at_utc": "2026-08-09T00:00:00Z", "records": [row]}
        comparison = compare_audits(previous, current)
        self.assertEqual(len(comparison["persistent_exclusions"]), 1)
        self.assertEqual(comparison["persistent_exclusions"][0]["url_type"], "article")

    def test_dashboard_field_cwv_suppresses_lab_only_warning_and_flags_coverage(self):
        audit = {
            "sections": {
                "indexing": {"records": [], "summary": {"total": 20, "indexed": 18, "not_indexed": 2}},
                "sitemaps": [],
                "content_decay": [],
                "cannibalization": [],
                "core_web_vitals": {
                    "lab_fallback_results": [
                        {"url": "https://example.com/", "strategy": "mobile", "cwv_status": "needs-improvement/unknown/good"}
                    ]
                },
                "dashboard": reconcile_dashboard_snapshot(
                    {
                        "data_updated": {"page_indexing": "2026-08-09"},
                        "page_indexing": {
                            "primary_sitemap": {"discovered": 154, "indexed": 127, "not_indexed": 27},
                            "all_known": {"indexed": 128, "not_indexed": 175},
                        },
                        "core_web_vitals": {
                            "mobile": {"good": 54, "needs_improvement": 0, "poor": 0},
                            "desktop": {"good": 54, "needs_improvement": 0, "poor": 0},
                        },
                    },
                    {"report_scope": "primary_sitemap_url_inspection", "summary": {"total": 20}},
                ),
            },
            "comparison": {},
        }
        titles = [item["title"] for item in build_findings(audit)]
        self.assertIn("Primary-sitemap exclusions reported by the dashboard", titles)
        self.assertNotIn("Core Web Vitals need improvement", titles)

    def test_dashboard_url_type_breakdown_prioritizes_commercial_pages(self):
        dashboard = reconcile_dashboard_snapshot(
            {
                "page_indexing": {
                    "primary_sitemap": {
                        "discovered": 154,
                        "indexed": 127,
                        "not_indexed": 27,
                        "excluded_url_types": {
                            "commercial_comparison": 2,
                            "article": 17,
                            "tag_archive": 6,
                            "series_archive": 1,
                            "section_index": 1,
                        },
                        "priority_urls": [
                            "https://example.com/compare/plan",
                            "https://example.com/blog/guides/pillar",
                        ],
                        "persistent_exclusions": [
                            {
                                "url": "https://example.com/blog/guides/pillar",
                                "reason": "Crawled - currently not indexed",
                                "observed_since_at_least": "2026-01-01",
                            }
                        ],
                    },
                    "all_known": {},
                }
            },
            {"report_scope": "primary_sitemap_url_inspection", "summary": {"total": 20}},
        )
        findings = build_findings({
            "sections": {
                "indexing": {"records": []},
                "sitemaps": [],
                "dashboard": dashboard,
                "content_decay": [],
                "cannibalization": [],
                "core_web_vitals": {},
            },
            "comparison": {},
        })
        by_title = {item["title"]: item for item in findings}
        commercial = by_title["Commercial comparison pages are crawled but not indexed"]
        self.assertEqual(commercial["severity"], "P1")
        self.assertEqual(commercial["affected_urls"], ["https://example.com/compare/plan"])
        self.assertEqual(by_title["Dashboard confirms a material article-indexing backlog"]["severity"], "P1")
        self.assertEqual(by_title["Archive and section-index pages need an indexing decision"]["severity"], "P1")
        self.assertEqual(
            by_title["Persistent sitemap exclusions"]["affected_urls"],
            ["https://example.com/blog/guides/pillar"],
        )

    def test_large_low_ctr_query_opportunity_includes_page_owner(self):
        audit = {
            "sections": {
                "indexing": {"records": []},
                "sitemaps": [],
                "dashboard": {
                    "page_indexing": {"primary_sitemap": {}},
                    "low_ctr_opportunities": {
                        "queries": [
                            {
                                "query": "example query",
                                "page": "https://example.com/blog/example",
                                "clicks": 20,
                                "impressions": 12000,
                                "ctr_percent": 0.2,
                                "position": 7.0,
                            }
                        ]
                    },
                },
                "content_decay": [],
                "cannibalization": [],
                "core_web_vitals": {},
            },
            "comparison": {},
        }
        by_title = {item["title"]: item for item in build_findings(audit)}
        finding = by_title["Large high-impression, low-CTR opportunities"]
        self.assertEqual(finding["severity"], "P2")
        self.assertEqual(finding["affected_urls"], ["https://example.com/blog/example"])


if __name__ == "__main__":
    unittest.main()
