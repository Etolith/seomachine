import argparse
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_novel_topic_discovery.py"
SPEC = importlib.util.spec_from_file_location("novel_topic_discovery", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class NovelTopicDiscoveryTests(unittest.TestCase):
    def test_similarity_merges_accent_and_punctuation_variants(self):
        left = MODULE.Candidate("Café stock: reorder levels", "search-demand", sources=["gsc"])
        right = MODULE.Candidate("Cafe stock reorder levels", "audience", sources=["reddit"])
        merged, decisions = MODULE.merge_candidates([left, right])
        self.assertEqual(len(merged), 1)
        self.assertEqual(len(decisions), 1)
        self.assertEqual(set(merged[0].tracks), {"search-demand", "audience"})
        self.assertEqual(set(merged[0].sources), {"gsc", "reddit"})

    def test_distinct_phrase_pages_do_not_merge(self):
        left = MODULE.Candidate("Warehouse barcode scanners", "search-demand", sources=["gsc"])
        right = MODULE.Candidate("Warehouse packing materials", "search-demand", sources=["gsc"])
        merged, _ = MODULE.merge_candidates([left, right])
        self.assertEqual(len(merged), 2)

    def test_gsc_variants_with_same_owner_merge(self):
        left = MODULE.Candidate(
            "inventory reorder point", "search-demand", sources=["gsc"],
            owning_pages=["https://example.com/blog/guides/reorder-point"],
        )
        right = MODULE.Candidate(
            "warehouse restock level", "search-demand", sources=["gsc"],
            owning_pages=["https://example.com/blog/guides/reorder-point"],
        )
        merged, _ = MODULE.merge_candidates([left, right])
        self.assertEqual(len(merged), 1)

    def test_inventory_overlap_creates_hold_for_duplicate(self):
        candidate = MODULE.Candidate(
            "Inventory reorder point rules",
            "search-demand",
            sources=["gsc"],
            dimensions={
                "serp_weakness": 0.8,
                "business_relevance": 0.9,
                "distinctiveness": 0.3,
                "first_party_evidence": 0.3,
                "visual_potential": 0.8,
                "social_potential": 0.5,
                "conversion_proximity": 0.8,
                "cluster_scalability": 0.6,
            },
        )
        inventory = [MODULE.InventoryItem("Inventory Reorder Point Rules", "existing.mdx", "published")]
        MODULE.score_candidates([candidate], inventory)
        self.assertGreaterEqual(candidate.overlap_similarity, 0.99)
        self.assertNotEqual(candidate.priority, "P1")
        output = MODULE.candidate_dict(candidate)
        self.assertEqual(output["recommended_action"], "strengthen-existing-owner")
        self.assertEqual(output["recommended_format"], "content-refresh")
        self.assertIsNone(output["pseo_pilot"])

    def test_raw_dataforseo_keyword_item_is_adapted_with_provenance(self):
        record = {
            "keyword_data": {
                "keyword": "how to forecast seasonal warehouse demand",
                "keyword_info": {
                    "search_volume": 720,
                    "search_volume_trend": {"yearly": 25},
                },
                "search_intent_info": {"main_intent": "informational"},
            },
            "provenance": {
                "source": "dataforseo",
                "endpoint": "/v3/dataforseo_labs/google/keyword_ideas/live",
                "request_timestamp": "2026-08-14T10:00:00+00:00",
                "location_code": 2840,
                "language_code": "en",
            },
        }
        candidate = MODULE.adapt_record(record, "search-demand", "ideas.json")
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate.search_volume, 720)
        self.assertEqual(candidate.growth_pct, 25)
        self.assertEqual(candidate.search_intent, "informational")
        self.assertEqual(candidate.provenance[0]["source"], "dataforseo")

    def test_unknown_evidence_does_not_receive_optimistic_defaults(self):
        candidate = MODULE.adapt_record(
            {"candidate": "Inventory forecasting checker"}, "proprietary", "synthetic.json"
        )
        MODULE.score_candidates([candidate], [])
        self.assertEqual(candidate.dimensions["distinctiveness"], 0)
        self.assertEqual(candidate.dimensions["first_party_evidence"], 0)
        self.assertEqual(candidate.dimension_statuses["distinctiveness"], "unknown")
        self.assertFalse(candidate.novelty_gate_passed)
        self.assertNotIn(candidate.priority, {"P1", "P2"})

    def test_single_dated_search_source_is_medium_not_high_confidence(self):
        candidate = MODULE.adapt_record({
            "candidate": "Inventory forecasting checker",
            "search_volume": 1000,
            "search_intent": "informational",
            "collected_at": "2026-08-14",
        }, "search-demand", "overview.json")
        MODULE.score_candidates([candidate], [])
        self.assertEqual(candidate.evidence_confidence_label, "medium")
        self.assertEqual(candidate.evidence_confidence, 0.6)

    def test_runner_writes_report_and_preview_without_queue_mutation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "topics").mkdir()
            queue = root / "topics" / "queue.md"
            used = root / "topics" / "used.md"
            queue.write_text("# Queue\n", encoding="utf-8")
            used.write_text("", encoding="utf-8")
            source = root / "candidates.json"
            source.write_text(json.dumps({"candidates": [{
                "candidate": "Inventory allocation decision tree",
                "track": "proprietary",
                "source": "corpus",
                "search_volume": 1200,
                "serp_weakness": 0.8,
                "business_relevance": 1,
                "distinctiveness": 0.9,
                "first_party_evidence": 0.9,
                "visual_potential": 1,
                "conversion_proximity": 0.9
            }]}), encoding="utf-8")
            original_queue = queue.read_text(encoding="utf-8")
            args = argparse.Namespace(
                source=[f"proprietary={source}"], repo_root=root, queue_file=Path("topics/queue.md"),
                used_file=Path("topics/used.md"), output_dir=Path("research"), report_date="2026-08-11",
                max_candidates=50, min_score=0, queue_preview_limit=10,
            )
            paths = MODULE.run(args)
            self.assertTrue(all(path.exists() for path in paths.values()))
            self.assertEqual(queue.read_text(encoding="utf-8"), original_queue)
            report = json.loads(paths["json"].read_text(encoding="utf-8"))
            self.assertEqual(report["mode"], "local-scoring")
            self.assertEqual(report["candidates"][0]["recommended_format"], "interactive-tool")


if __name__ == "__main__":
    unittest.main()
