"""Portable CLI behavior and regression tests, with no paid or publishing calls."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SKILLS = Path(__file__).resolve().parents[1] / ".agents/skills"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, SKILLS / path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class ImagePortTests(unittest.TestCase):
    def test_prompts_and_paths_use_the_workspace_without_network_or_credentials(self):
        scripts = ["nano-banana-blog-image/scripts/generate_blog_image.sh",
                   "nano-banana-blog-image/scripts/generate_viseme_asset_image.sh",
                   "nano-banana-infographic-image/scripts/generate_infographic_image.sh",
                   "nano-banana-og-image/scripts/generate_og_image.sh"]
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            (workspace / "context").mkdir()
            (workspace / "context/style-guide.md").write_text("Use blue ink and geometric diagrams.")
            for script in scripts:
                with self.subTest(script=script):
                    result = subprocess.run(["bash", str(SKILLS / script), "--title", "Planning", "--headline", "Plan",
                                             "--subtitle", "A clear workflow", "--subject", "planning board", "--dry-run"],
                                            cwd=workspace, capture_output=True, text=True,
                                            env={**os.environ, "FAL_API_KEY": "", "SEO_IMAGE_OUTPUT_DIR": "custom/images"})
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(str(workspace / "custom/images/planning.jpg"), result.stdout)
                    self.assertIn("blue ink", result.stdout)
                    self.assertFalse((workspace / "custom").exists())

    def test_queue_download_and_existing_file_guard(self):
        if not __import__("shutil").which("jq"):
            self.skipTest("jq is required for the mocked queue integration")
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            bin_dir = workspace / "bin"
            bin_dir.mkdir()
            curl = bin_dir / "curl"
            curl.write_text('''#!/usr/bin/env python3
import json, sys
from pathlib import Path
a = sys.argv[1:]
if "-o" in a:
    Path(a[a.index("-o")+1]).write_bytes(b"mock-image")
elif "-X" in a:
    print(json.dumps({"status_url":"https://queue.fal.run/mock/status", "response_url":"https://queue.fal.run/mock/result"}))
elif any(v.endswith("/status") for v in a):
    print('{"status":"COMPLETED"}')
else:
    print('{"images":[{"url":"https://image.example/generated.jpg"}]}')
''')
            curl.chmod(0o755)
            env = {**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"], "FAL_API_KEY": "synthetic-test-key"}
            # Use the running interpreter for the stub, avoiding host Python variations.
            curl.write_text(curl.read_text().replace("#!/usr/bin/env python3", "#!" + sys.executable))
            for script in ["nano-banana-blog-image/scripts/generate_blog_image.sh",
                           "nano-banana-blog-image/scripts/generate_viseme_asset_image.sh",
                           "nano-banana-infographic-image/scripts/generate_infographic_image.sh",
                           "nano-banana-og-image/scripts/generate_og_image.sh"]:
                output = workspace / (Path(script).stem + ".jpg")
                cmd = ["bash", str(SKILLS / script), "--title", "Planning", "--headline", "Plan", "--subtitle", "Steps",
                       "--subject", "board", "--output", str(output), "--no-resize"]
                first = subprocess.run(cmd, cwd=workspace, env=env, capture_output=True, text=True)
                self.assertEqual(first.returncode, 0, first.stderr)
                self.assertEqual(output.read_bytes(), b"mock-image")
                self.assertNotEqual(subprocess.run(cmd, cwd=workspace, env=env, capture_output=True).returncode, 0)

    def test_batch_uses_explicit_manifest_and_handles_paths_with_spaces(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest = root / "batch.tsv"
            manifest.write_text("output/images/a cover.jpg\tPlanning\tPlan\tSteps\ta board\tTool\n")
            cmd = ["bash", str(SKILLS / "nano-banana-og-image/scripts/generate_og_images_batch.sh"),
                   "--manifest", str(manifest), "--dry-run", "--seed-offset", "7"]
            result = subprocess.run(cmd, cwd=root, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Processed 1 rows", result.stdout)
            self.assertFalse((root / "output").exists())


class ScrubPortTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load("ported_scrubber", "seo-machine/data_sources/modules/content_scrubber.py")

    def test_preserves_frontmatter_urls_and_code_while_cleaning_prose(self):
        metadata = '---\ntitle: "Leverage  this"\n---\n'
        link = '[Leverage](https://example.com/Leverage?A=B)'
        code = '```js\nconst a = "Leverage —  two";\n```'
        text = metadata + "Leverage clear examples. " + link + "\n" + code
        cleaned, stats = self.module.ContentScrubber().scrub(text)
        self.assertTrue(cleaned.startswith(metadata))
        self.assertIn(link, cleaned)
        self.assertIn(code, cleaned)
        self.assertIn("use clear examples", cleaned)
        self.assertEqual(stats["ai_phrases_replaced"], 1)

    def test_code_mode_does_not_change_executable_strings(self):
        text = 'const href = "https://example.com/Leverage";  const x = "a—b";'
        self.assertEqual(self.module.scrub_content(text, mode="code"), text)

    def test_link_guard_refuses_to_write_a_changed_target(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "article.md"
            source.write_text("[Read](https://example.com)")
            with patch.object(self.module, "scrub_content", return_value="[Read](https://other.example)"):
                with self.assertRaises(ValueError):
                    self.module.scrub_file(str(source))
            self.assertEqual(source.read_text(), "[Read](https://example.com)")


class ConversionLinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load("conversion_link_audit", "seo-graph/scripts/audit_conversion_links.py")

    def test_counts_distinct_contextual_links_and_proposes_missing_sources(self):
        nodes = [{"node_id": "page:"+p, "node_type": "page", "page_type": typ, "url_path": p, "title": "Inventory planning"}
                 for p, typ in [("/tools/planner", "intent"), ("/blog/one", "blog"), ("/blog/two", "blog"), ("/blog/low", "blog")]]
        link = {"source": "page:/blog/one", "target": "page:/tools/planner", "relation": "internal_link"}
        graph = {"nodes": nodes, "links": [link, link, {**link, "source": "page:/blog/two", "relation": "semantic_similarity"}]}
        rows = [{"keys": ["https://example.com/blog/one/"], "impressions": 500},
                {"page": "/blog/two", "impressions": 1000}, {"page": "/blog/low", "impressions": 5}]
        report = self.module.audit(graph, rows, ["/tools/planner", "/pricing"])
        target = report["targets"][0]
        self.assertEqual(target["contextual_inbound_pages"], 1)
        self.assertEqual(target["high_impression_inbound_pages"], 1)
        self.assertEqual(target["status"], "underlinked")
        self.assertEqual([x["source"] for x in target["recommended_sources"]], ["/blog/two"])
        self.assertEqual(report["targets"][1]["status"], "target_missing_from_graph")

    def test_empty_export_is_not_an_observed_zero(self):
        report = self.module.audit({"nodes": [], "links": []}, [], ["/pricing"])
        self.assertEqual(report["gsc_status"], "empty_export_no_traffic_conclusion")


class OutreachPortTests(unittest.TestCase):
    def test_paid_modes_require_dated_prices_and_offline_plans_need_no_keys(self):
        scripts = [("roundup-outreach/scripts/run_backlink_inventory.py", ["--target", "example.com"]),
                   ("roundup-outreach/scripts/run_unlinked_mention_audit.py", ["--brand", "Example", "--site-domain", "example.com"]),
                   ("seo-machine/scripts/run_competitor_top_pages.py", ["--competitor", "competitor.example"])]
        with tempfile.TemporaryDirectory() as temp:
            for script, args in scripts:
                cmd = [sys.executable, str(SKILLS / script), *args]
                preview = subprocess.run([*cmd, "--dry-run"], cwd=temp, capture_output=True, text=True)
                self.assertEqual(preview.returncode, 0, preview.stderr)
                self.assertEqual(json.loads(preview.stdout)["mode"], "dry_run")
                paid = subprocess.run([*cmd, "--enable-paid", "--budget-usd", "1"], cwd=temp, capture_output=True, text=True)
                self.assertNotEqual(paid.returncode, 0)
                self.assertIn("pricing", paid.stderr.lower())


class AggregatorPortTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SKILLS / "seo-machine/data_sources/modules"))
        cls.module = load("ported_data_aggregator", "seo-machine/data_sources/modules/data_aggregator.py")

    def test_missing_gsc_is_a_setup_error_and_never_a_successful_empty_result(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {}, clear=True), patch("os.getcwd", return_value=temp):
            aggregator = self.module.DataAggregator()
            self.assertIsNone(aggregator.gsc)
            self.assertEqual(aggregator.provider_status["gsc"]["status"], "unavailable")
            self.assertFalse(aggregator.dfs.paid_enabled)
            self.assertEqual(aggregator.generate_seo_opportunities()["errors"][0]["type"], "missing_gsc")
            self.assertEqual(aggregator.get_site_health()["errors"][0]["type"], "missing_gsc")

    def test_read_only_page_review_does_not_invoke_paid_rankings(self):
        aggregator = self.module.DataAggregator.__new__(self.module.DataAggregator)
        aggregator.ga = None
        aggregator.gsc = None
        aggregator.dfs = __import__("unittest.mock", fromlist=["Mock"]).Mock()
        report = aggregator.get_comprehensive_page_performance("/blog/guide")
        self.assertEqual(report["dataforseo"]["status"], "not_requested")
        self.assertEqual(aggregator.dfs.mock_calls, [])


class KnownRoutePortTests(unittest.TestCase):
    def test_workspace_routes_support_entity_owners_outside_markdown_content(self):
        sys.path.insert(0, str(SKILLS / "seo-graph/scripts"))
        module = load("ported_route_graph", "seo-graph/scripts/build_seo_graph.py")
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"SEO_GRAPH_SEMANTIC_MODE": "lexical"}):
            root = Path(temp)
            (root / "seo-graph.json").write_text(json.dumps({"known_routes": ["/about/"]}))
            module.configure_workspace(root)
            graph = module.nx.MultiDiGraph()
            graph.add_node("entity:registry:publisher")
            outputs = module.write_graph_outputs({
                "nodes_rows": [], "edges_rows": [], "graph": graph, "url_to_page": {},
                "entity_registry": [{"id": "publisher", "canonical_name": "Publisher", "canonical_owner": "/about"}],
            }, "2026-01-01", root / "output")
            import csv
            with outputs["entity_quality"].open() as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(rows[0]["owner_exists"], "True")
            self.assertNotIn("assign a valid canonical owner", rows[0]["priority_gap"])
            (root / "seo-graph.json").write_text(json.dumps({"known_routes": ["https://example.com"]}))
            with self.assertRaises(ValueError):
                module.configure_workspace(root)


if __name__ == "__main__":
    unittest.main()
