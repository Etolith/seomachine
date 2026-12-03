"""Exercise graph helpers from an unrelated workspace using real dependencies."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import build_seo_graph as build


class PortableGraphTests(unittest.TestCase):
    def test_domain_matching_rejects_lookalikes_and_configuration_resets(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "seo-graph.json").write_text(json.dumps({"site_domain": "example.com"}))
            try:
                build.configure_workspace(workspace)
                self.assertEqual(build.normalize_internal_link("https://example.com/guide?x=1"), "/guide")
                self.assertIsNone(build.normalize_internal_link("https://example.com.evil.test/guide"))
                self.assertIsNone(build.normalize_internal_link("https://other.example/guide"))
                self.assertEqual(build.normalize_internal_link("/guide#section"), "/guide")
                (workspace / "seo-graph.json").unlink()
                build.configure_workspace(workspace)
                self.assertIsNone(build.normalize_internal_link("https://example.com/guide"))
            finally:
                build.CONFIG_ROOT = None
                build.SITE_DOMAIN = ""
                build.load_entity_registry.cache_clear()
                build.get_entity_kb_aliases.cache_clear()

    def test_model_failure_blocks_unless_lexical_mode_was_explicit(self):
        import nlp_semantics as nlp
        with patch.dict(os.environ, {"SEO_GRAPH_SEMANTIC_MODE": "embeddings"}), patch.object(nlp, "get_embedding_model", side_effect=RuntimeError("not installed")):
            with self.assertRaisesRegex(RuntimeError, "Embedding model unavailable"):
                nlp.SemanticScorer()

    def test_all_local_graph_helpers_run_outside_install_without_registry(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "docs").mkdir()
            (workspace / "context").mkdir()
            (workspace / "seo-graph.json").write_text(json.dumps({
                "site_domain": "example.com",
                "content": [{"glob": "docs/*.md", "strip_prefix": "docs", "url_prefix": "/blog", "page_type": "blog"}],
            }))
            body = ("## What is inventory planning?\n\nInventory planning is a method for estimating stock requirements. "
                    "It helps teams schedule purchases based on observed demand. For example, a warehouse can review recent "
                    "orders before reserving units for deliveries. Unlike a fixed purchase schedule, this method adjusts quantities "
                    "when customer demand changes.\n\n")
            for slug, other in [("planning", "forecasting"), ("forecasting", "planning")]:
                (workspace / f"docs/{slug}.md").write_text(f"---\ntitle: Inventory planning {slug}\n---\n{body}[Related guide](/blog/{other})\n")
            (workspace / "context/target-keywords.md").write_text("## Keywords\n- inventory planning\n\n### Cluster Inventory\n- inventory planning\n")
            (workspace / "sitecustomize.py").write_text("import socket\ndef blocked(*a, **k):\n    raise AssertionError('Network calls forbidden in local smoke test')\nsocket.socket.connect = blocked\n")
            env = {**os.environ, "SEO_GRAPH_SEMANTIC_MODE": "lexical", "PYTHONPATH": str(workspace)}
            commands = [
                ("build_seo_graph.py", ["--write-json"]),
                ("analyze_seo_graph.py", ["--diagnose-cannibalization"]),
                ("summarize_seo_graph_run.py", []),
                ("simulate_cannibalization_whatif.py", ["--url-path", "/blog/planning", "--title", "Stock allocation handbook"]),
                ("render_seo_graph_html.py", []),
                ("run_authority_consensus_audit.py", ["--query", "inventory planning", "--dry-run", "--budget-usd", "0.10"]),
                ("run_passage_retrieval_audit.py", ["--query", "inventory planning", "--owner", "inventory planning=/blog/planning"]),
            ]
            for script, args in commands:
                result = subprocess.run([sys.executable, str(SCRIPTS / script), *args], cwd=workspace,
                                        env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, f"{script}: {result.stderr}")
            research = workspace / "research"
            self.assertTrue(list(research.glob("seo-cannibalization-*.csv")))
            self.assertTrue(list(research.glob("seo-graph-*.html")))
            evidence = json.loads(next(research.glob("seo-passage-retrieval-evidence-*.json")).read_text())
            self.assertEqual(evidence["semantic_mode"], "lexical")
            self.assertEqual(evidence["configuration"]["reranker_mode"], "heuristic_proxy")
            self.assertFalse((workspace / "context/entity-registry.json").exists())
            self.assertFalse((workspace / "topics/used.md").exists())


if __name__ == "__main__":
    unittest.main()
