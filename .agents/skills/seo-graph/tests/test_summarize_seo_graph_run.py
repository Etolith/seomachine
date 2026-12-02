import csv
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import summarize_seo_graph_run as summarize  # noqa: E402


def write_csv(path: Path, headers: list[str], rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)


class SummarizeSeoGraphRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.repo_root = Path(self.tempdir.name)
        (self.repo_root / ".agents" / "skills" / "seo-graph").mkdir(parents=True, exist_ok=True)
        self.research = self.repo_root / "research"
        self.research.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def _create_full_run(self, run_date: str) -> None:
        (self.research / f"seo-graph-report-{run_date}.md").write_text("# report\n", encoding="utf-8")
        write_csv(
            self.research / f"seo-graph-nodes-{run_date}.csv",
            ["node_id", "node_type", "page_type", "title"],
            [
                {"node_id": "page:/a", "node_type": "page", "page_type": "blog", "title": "A"},
                {"node_id": "page:/b", "node_type": "page", "page_type": "compare", "title": "B"},
                {"node_id": "cluster:one", "node_type": "cluster", "page_type": "", "title": "Cluster"},
            ],
        )
        write_csv(
            self.research / f"seo-graph-edges-{run_date}.csv",
            ["source", "target", "relation"],
            [
                {"source": "page:/a", "target": "page:/b", "relation": "internal_link"},
                {"source": "page:/b", "target": "cluster:one", "relation": "belongs_to_cluster"},
            ],
        )
        write_csv(
            self.research / f"seo-cannibalization-{run_date}.csv",
            ["risk", "recommended_action"],
            [
                {"risk": "high", "recommended_action": "Differentiate title"},
                {"risk": "medium", "recommended_action": "Differentiate title"},
            ],
        )
        write_csv(
            self.research / f"seo-canonical-conflicts-{run_date}.csv",
            ["severity", "suggested_action"],
            [
                {"severity": "high", "suggested_action": "redirect"},
                {"severity": "low", "suggested_action": "keep separate + retarget"},
            ],
        )
        write_csv(
            self.research / f"seo-anchor-relevance-{run_date}.csv",
            ["is_weak_anchor"],
            [
                {"is_weak_anchor": "True"},
                {"is_weak_anchor": "False"},
            ],
        )
        write_csv(
            self.research / f"seo-hub-link-opportunities-{run_date}.csv",
            ["priority"],
            [
                {"priority": "high"},
                {"priority": "medium"},
                {"priority": "high"},
            ],
        )
        write_csv(
            self.research / f"seo-serp-semantic-gap-{run_date}.csv",
            ["query", "dimension", "term", "gap_score", "priority", "confidence", "source", "query_volume"],
            [
                {
                    "query": "inventory planning practice",
                    "dimension": "topic",
                    "term": "daily output routine",
                    "gap_score": "0.42",
                    "priority": "high",
                    "confidence": "0.81",
                    "source": "jina-serp",
                    "query_volume": "1200",
                }
            ],
        )
        write_csv(
            self.research / f"seo-keyword-expansion-{run_date}.csv",
            [
                "candidate_term",
                "source",
                "semantic_score",
                "recommended_action",
                "confidence",
                "volume",
                "linked_pages",
            ],
            [
                {
                    "candidate_term": "inventory output methods",
                    "source": "entity | page_phrase",
                    "semantic_score": "0.91",
                    "recommended_action": "add_to_target_keywords",
                    "confidence": "0.83",
                    "volume": "700",
                    "linked_pages": "/blog/a",
                },
                {
                    "candidate_term": "inventory daily retrieval",
                    "source": "cluster_neighbor",
                    "semantic_score": "0.79",
                    "recommended_action": "test_internal_linking",
                    "confidence": "0.66",
                    "volume": "120",
                    "linked_pages": "/blog/b",
                },
            ],
        )
        write_csv(
            self.research / f"seo-dataforseo-enrichment-{run_date}.csv",
            ["query", "status", "source"],
            [
                {
                    "query": "inventory planning practice",
                    "status": "ok",
                    "source": "dataforseo",
                }
            ],
        )
        write_csv(
            self.research / f"seo-opportunities-{run_date}.csv",
            ["query", "term", "priority", "opportunity_score", "query_volume"],
            [
                {
                    "query": "inventory planning practice",
                    "term": "daily output routine",
                    "priority": "high",
                    "opportunity_score": "0.82",
                    "query_volume": "1200",
                }
            ],
        )

    def test_default_date_uses_latest_complete_run(self) -> None:
        self._create_full_run("2026-03-05")
        # Newer date exists but is incomplete and should not be selected by default.
        write_csv(
            self.research / "seo-graph-nodes-2026-03-06.csv",
            ["node_id", "node_type", "page_type"],
            [{"node_id": "page:/partial", "node_type": "page", "page_type": "blog"}],
        )

        dates_by_artifact = summarize.collect_dates_by_artifact(self.research)
        run_date = summarize.resolve_run_date(None, dates_by_artifact)

        self.assertEqual(run_date, "2026-03-05")

    def test_summary_contains_core_kpis(self) -> None:
        self._create_full_run("2026-03-05")
        paths = summarize.build_artifact_paths(self.research, "2026-03-05")
        content = summarize.summarize_run("2026-03-05", paths, top_n=5)

        self.assertIn("# SEO Graph Run Summary (2026-03-05)", content)
        self.assertIn("- Pages: 2", content)
        self.assertIn("- Nodes: 3", content)
        self.assertIn("- Edges: 2", content)
        self.assertIn("- Weak anchors: 1/2 (50.0%)", content)
        self.assertIn("inventory output methods", content)
        self.assertIn("daily output routine", content)

    def test_main_fails_with_actionable_message_when_artifacts_missing(self) -> None:
        self._create_full_run("2026-03-05")
        (self.research / "seo-canonical-conflicts-2026-03-05.csv").unlink()

        original_argv = sys.argv[:]
        sys.argv = [
            "summarize_seo_graph_run.py",
            "--repo-root",
            str(self.repo_root),
            "--date",
            "2026-03-05",
        ]
        try:
            with self.assertRaises(SystemExit) as exc:
                summarize.main()
        finally:
            sys.argv = original_argv

        message = str(exc.exception)
        self.assertIn("Missing required artifacts", message)
        self.assertIn("analyze_seo_graph.py --date 2026-03-05", message)


if __name__ == "__main__":
    unittest.main()
