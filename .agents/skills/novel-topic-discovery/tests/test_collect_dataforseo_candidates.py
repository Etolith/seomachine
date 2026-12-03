import argparse
import importlib.util
import sys
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "collect_dataforseo_candidates.py"
SPEC = importlib.util.spec_from_file_location("collect_dataforseo_candidates", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class DataForSEOCollectorTests(unittest.TestCase):
    def test_keyword_data_item_normalizes_to_candidate_schema(self):
        row = MODULE.normalize_item({
            "keyword_data": {
                "keyword": "Inventory stock planning",
                "keyword_info": {
                    "search_volume": 880,
                    "search_volume_trend": {"yearly": 22},
                },
                "search_intent_info": {"main_intent": "informational"},
            },
            "provenance": {
                "source": "dataforseo",
                "request_timestamp": "2026-08-14T10:00:00+00:00",
            },
        }, "keyword_ideas")
        self.assertEqual(row["candidate"], "inventory stock planning")
        self.assertEqual(row["search_volume"], 880)
        self.assertEqual(row["growth_pct"], 22)
        self.assertEqual(row["search_intent"], "informational")
        self.assertEqual(row["source"], "dataforseo:keyword_ideas")

    def test_default_plan_counts_endpoint_specific_live_requests(self):
        args = argparse.Namespace(
            ideas_limit=100, suggestion_seeds=1, suggestions_limit=50,
            related_seeds=1, related_limit=50, serp_count=10,
        )
        plan = MODULE.plan(args, ["planned inventory", "inventory forecasting"])
        requests = {row["endpoint"]: row["requests"] for row in plan}
        self.assertEqual(requests["keyword_ideas"], 1)
        self.assertEqual(requests["keyword_suggestions"], 1)
        self.assertEqual(requests["related_keywords"], 1)
        self.assertEqual(requests["serp_live_advanced"], 10)

    def test_serp_weakness_is_labeled_as_a_bounded_heuristic(self):
        result = {
            "organic_results": [
                {"page_type": "community_discussion"},
                {"page_type": "video"},
                {"page_type": "instructional_article"},
            ],
            "dominant_top_five_page_type": "mixed_intent",
        }
        self.assertEqual(MODULE.serp_weakness(result), 0.65)

    def test_serp_selection_deduplicates_intent_families(self):
        rows = [{"candidate": "inventory forecasting guide"},
                {"candidate": "guide to inventory forecasting"},
                {"candidate": "warehouse barcode scanner"}]
        self.assertEqual(MODULE.select_diverse_serp_keywords(rows, 10),
                         ["inventory forecasting guide", "warehouse barcode scanner"])
        self.assertEqual(MODULE.select_diverse_serp_keywords(rows, 0), [])

    def test_provisional_score_uses_supplied_seed_terms(self):
        before = set(MODULE.SEED_TERMS)
        try:
            MODULE.SEED_TERMS.clear()
            MODULE.SEED_TERMS.update({"inventory", "forecasting"})
            related = {"keyword": "inventory forecasting guide", "keyword_info": {"search_volume": 100}}
            unrelated = {"keyword": "office chairs", "keyword_info": {"search_volume": 100}}
            self.assertGreater(MODULE.provisional_score(related), MODULE.provisional_score(unrelated))
        finally:
            MODULE.SEED_TERMS.clear()
            MODULE.SEED_TERMS.update(before)


if __name__ == "__main__":
    unittest.main()
