import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import run_embedding_cluster_audit as audit


class EmbeddingClusterAuditTests(unittest.TestCase):
    def test_detects_article_and_h2_overlap_while_respecting_ignore_collection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            blog_dir = root / "blog"
            compare_dir = root / "compare"
            blog_dir.mkdir()
            compare_dir.mkdir()

            shared_body = (
                "Daily speaking drills build automatic recall when you practice short realistic phrases "
                "aloud, record yourself, compare timing against native rhythm, and repeat one sound fix "
                "across five focused minutes before moving to the next conversational scenario. " * 2
            )
            (blog_dir / "speaking-guide.mdx").write_text(
                f"---\ntitle: Complete Speaking Practice Guide\nslug: speaking-guide\n---\n\n"
                f"## Daily Routine\n\n{shared_body}\n",
                encoding="utf-8",
            )
            (blog_dir / "daily-routine.mdx").write_text(
                f"---\ntitle: Daily Speaking Practice Routine\nslug: daily-routine\n---\n\n"
                f"## Five Minute Routine\n\n{shared_body}\n",
                encoding="utf-8",
            )
            (blog_dir / "pricing-faq.mdx").write_text(
                "---\ntitle: Billing Invoice Guide\nslug: pricing-faq\n---\n\n"
                "## Receipts and Taxes\n\nDownload monthly PDF invoices and manage VAT numbers from billing settings. " * 6,
                encoding="utf-8",
            )

            compare_template = (
                "## Who should choose our platform\n\n"
                "Choose our platform if you want structured practice loops, instant scoring, and clear daily drills. " * 5
            )
            (compare_dir / "alpha.mdx").write_text(
                f"---\ntitle: Alpha vs Platform\nslug: alpha\n---\n\n{compare_template}\n",
                encoding="utf-8",
            )
            (compare_dir / "beta.mdx").write_text(
                f"---\ntitle: Beta vs Platform\nslug: beta\n---\n\n{compare_template}\n",
                encoding="utf-8",
            )

            report = audit.run_audit(
                content_specs=[("blog", blog_dir), ("compare", compare_dir)],
                provider="hash",
                cache_dir=root / "cache",
                ignore_same_collections=["compare"],
                article_overlap_threshold=0.65,
                section_overlap_threshold=0.70,
            )

            self.assertEqual(report["article_count"], 5)
            overlap_pairs = {(r["a_slug"], r["b_slug"]) for r in report["article_overlaps"]}
            self.assertIn(("daily-routine", "speaking-guide"), overlap_pairs)
            self.assertNotIn(("alpha", "beta"), overlap_pairs)

            sec_pairs = {(r["a_slug"], r["b_slug"]) for r in report["section_overlaps"]}
            self.assertIn(("daily-routine", "speaking-guide"), sec_pairs)
            self.assertNotIn(("alpha", "beta"), sec_pairs)

            # Confirm cache file was written and reused cleanly
            cache_files = list((root / "cache").glob("vectors_hash_*.json.gz"))
            self.assertEqual(len(cache_files), 1)

    def test_clusters_competitor_keywords_and_surfaces_whitespace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            blog_dir = root / "blog"
            blog_dir.mkdir()
            (blog_dir / "speaking-guide.mdx").write_text(
                "---\ntitle: Speaking Practice Routine\nslug: speaking-guide\n---\n\n"
                "## Practice Speaking\n\nRecord phrases aloud and fix vowel pronunciation mistakes daily. " * 5,
                encoding="utf-8",
            )
            kw_file = root / "competitors.json"
            kw_file.write_text(
                json.dumps(
                    [
                        {"keyword": "quantum database migration guide", "volume": 2000, "kd": 10, "cpc": 5.0, "competitor": "rival.example"},
                        {"keyword": "quantum database migration checklist", "volume": 1200, "kd": 12, "cpc": 4.0, "competitor": "rival.example"},
                        {"keyword": "speaking practice routine", "volume": 800, "kd": 5, "cpc": 3.0, "competitor": "rival.example"},
                    ]
                ),
                encoding="utf-8",
            )

            report = audit.run_audit(
                content_specs=[("blog", blog_dir)],
                competitor_paths=[kw_file],
                provider="hash",
                cache_dir=root / "cache",
                cluster_threshold=0.50,
                covered_threshold=0.50,
                adjacent_threshold=0.25,
            )

            self.assertEqual(report["competitor_keyword_count"], 3)
            missing_leads = [c["lead_keyword"] for c in report["whitespace"]["missing"]]
            self.assertIn("quantum database migration guide", missing_leads)
            # Confirm cluster merged the two quantum database variants
            q_cluster = next(c for c in report["whitespace"]["missing"] if c["lead_keyword"] == "quantum database migration guide")
            self.assertEqual(q_cluster["size"], 2)
            self.assertEqual(q_cluster["total_volume"], 3200)


if __name__ == "__main__":
    unittest.main()
