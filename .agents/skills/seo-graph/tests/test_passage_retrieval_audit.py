import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace


SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import run_passage_retrieval_audit as audit  # noqa: E402


class PassageRetrievalAuditTests(unittest.TestCase):
    def test_passages_preserve_ancestor_headings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            article = repo / "article.mdx"
            article.write_text(
                "---\ntitle: Inventory forecasting\n---\n"
                "## What is Inventory forecasting?\n\n"
                "Inventory forecasting is a planning method that estimates future stock requirements using demand history. "
                "It helps teams schedule purchases and maintain enough stock without filling the warehouse with excess units.\n\n"
                "### How should beginners start?\n\n"
                "Teams should review recent orders, check current stock and compare the results with their purchase schedule.\n",
                encoding="utf-8",
            )
            page = SimpleNamespace(
                file_path="article.mdx",
                url_path="/inventory-forecasting",
                title="Inventory forecasting",
            )

            passages = audit.parse_passages(repo, page, window_limit=100, overlap=10)

            self.assertGreaterEqual(len(passages), 2)
            self.assertTrue(any("What is Inventory forecasting?" in passage.heading_path for passage in passages))
            self.assertTrue(any("How should beginners start?" in passage.heading_path for passage in passages))

    def test_bm25_prefers_lexically_aligned_passage(self) -> None:
        passages = [
            SimpleNamespace(retrieval_text="Inventory forecasting stock level and demand feedback"),
            SimpleNamespace(retrieval_text="Apartment visits and rental guarantors in Paris"),
        ]

        scores = audit.bm25_scores("Inventory forecasting feedback", passages)

        self.assertGreater(scores[0], scores[1])
        self.assertEqual(scores[0], 1.0)

    def test_page_title_does_not_make_unrelated_subheading_contextual(self) -> None:
        passage = audit.Passage(
            passage_id="one",
            page_url="/best-way",
            page_title="Best Way to Learn Inventory",
            file_path="one.mdx",
            h2="Method 4: forecasting for forecasting",
            h3="",
            heading_path="Best Way to Learn Inventory > Method 4: forecasting for forecasting",
            body_text="Forecasting is useful for timing and forecasting.",
            retrieval_text="",
            token_count=8,
            chunk_index=0,
            has_table=False,
            has_list=False,
            has_citation=False,
        )

        coverage = audit.heading_query_coverage("best way to learn Inventory", passage)

        self.assertLess(coverage, 0.5)

    def test_extractability_rewards_direct_contextual_answer(self) -> None:
        strong = audit.Passage(
            passage_id="one",
            page_url="/one",
            page_title="Inventory allocation",
            file_path="one.mdx",
            h2="What is allocation in Inventory?",
            h3="",
            heading_path="Inventory allocation > What is allocation in Inventory?",
            body_text=(
                "Inventory allocation is the process of reserving available stock for specific orders or sales channels. "
                "For example, a warehouse can reserve ten units for a retailer before listing the remaining stock online. Unlike forecasting, allocation assigns existing stock "
                "to current orders and records reservations so the same unit is never promised twice."
            ),
            retrieval_text="",
            token_count=47,
            chunk_index=0,
            has_table=False,
            has_list=True,
            has_citation=True,
        )

        signals = audit.extractability_signals("what is allocation in Inventory", strong)

        self.assertTrue(signals["direct_answer"])
        self.assertTrue(signals["self_contained"])
        self.assertTrue(signals["contrast_present"])
        self.assertGreaterEqual(signals["extractability_score"], 0.75)

    def test_semantic_match_with_weak_answer_is_flagged(self) -> None:
        row = {
            "fanout_quality": "strong",
            "hybrid_retrieval_score": 0.7,
            "semantic_score": 0.72,
            "extractability_score": 0.2,
            "bm25_score": 0.8,
            "self_contained": False,
            "direct_answer": False,
        }

        status, _ = audit.recommendation(row)

        self.assertEqual(status, "semantic_match_weak_answer")

    def test_weak_serp_fragment_requires_validation(self) -> None:
        quality = audit.fanout_quality("inventory planning methods", "office curtains", "fanout")
        status, _ = audit.recommendation({"fanout_quality": quality})

        self.assertEqual(quality, "low")
        self.assertEqual(status, "validate_or_ignore_fanout")


if __name__ == "__main__":
    unittest.main()
