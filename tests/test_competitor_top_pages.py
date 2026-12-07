import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / ".agents/skills/seo-machine/scripts/run_competitor_top_pages.py"
SPEC = importlib.util.spec_from_file_location("run_competitor_top_pages", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class CompetitorTopPagesTests(unittest.TestCase):
    def test_clean_page_preserves_etv_and_ranking_distribution(self):
        inventory = [{"title": "Inventory planning guide", "path": "guide.mdx", "tokens": {"inventory", "planning", "guide"}}]
        item = {
            "page_address": "https://example.com/blog/inventory-planning-guide",
            "metrics": {"organic": {
                "etv": 1234.5,
                "count": 88,
                "pos_1": 3,
                "pos_2_3": 5,
                "pos_4_10": 10,
                "pos_11_20": 20,
                "estimated_paid_traffic_cost": 321.0,
            }},
        }

        row = MODULE.clean_page("example.com", item, inventory)

        self.assertEqual(row["estimated_organic_traffic"], 1234.5)
        self.assertEqual(row["ranking_keywords"], 88)
        self.assertEqual(row["pos_1"], 3)
        self.assertEqual(row["gap_status"], "covered")
        self.assertEqual(row["closest_site_page"], "guide.mdx")

    def test_captured_share_is_scoped_per_competitor(self):
        rows = [
            {"competitor": "a.com", "estimated_organic_traffic": 75.0},
            {"competitor": "a.com", "estimated_organic_traffic": 25.0},
            {"competitor": "b.com", "estimated_organic_traffic": 50.0},
        ]

        MODULE.add_captured_shares(rows)

        self.assertEqual(rows[0]["captured_traffic_share"], 0.75)
        self.assertEqual(rows[1]["captured_traffic_share"], 0.25)
        self.assertEqual(rows[2]["captured_traffic_share"], 1.0)

    def test_dedupes_normalized_urls_and_keeps_highest_estimate(self):
        rows = [
            {"competitor": "example.com", "page_url": "https://www.example.com/guide/", "estimated_organic_traffic": 10},
            {"competitor": "example.com", "page_url": "https://example.com/guide", "estimated_organic_traffic": 20},
            {"competitor": "other.com", "page_url": "https://other.com/guide", "estimated_organic_traffic": 30},
        ]

        result = MODULE.dedupe_pages(rows)

        self.assertEqual(len(result), 2)
        self.assertEqual(
            next(row["estimated_organic_traffic"] for row in result if row["competitor"] == "example.com"),
            20,
        )

    def test_artifacts_label_estimates_and_emit_csv(self):
        report = {
            "captured_at": "2026-08-14T00:00:00+00:00",
            "settings": {"location_code": 2840, "language_code": "en"},
            "costs": {"actual_cost_usd": 0.0},
            "errors": [],
            "pages": [{
                "competitor": "example.com", "page_url": "https://example.com/guide",
                "page_type": "other", "estimated_organic_traffic": 10.0,
                "captured_traffic_share": 1.0, "ranking_keywords": 2, "pos_1": 0,
                "pos_2_3": 1, "pos_4_10": 1, "pos_11_20": 0,
                "estimated_paid_traffic_cost": 1.0, "is_new": 0, "is_up": 0,
                "is_down": 0, "is_lost": 0, "gap_status": "unmapped",
                "closest_site_page": None, "overlap_score": 0.0,
            }],
        }
        with tempfile.TemporaryDirectory() as temp:
            artifacts = MODULE.write_artifacts(report, "report", Path(temp))
            markdown = Path(artifacts["markdown"]).read_text(encoding="utf-8")
            self.assertIn("estimated organic traffic", markdown.lower())
            self.assertTrue(Path(artifacts["csv"]).is_file())


if __name__ == "__main__":
    unittest.main()
