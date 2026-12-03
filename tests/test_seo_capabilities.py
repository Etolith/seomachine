import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / ".agents/skills/seo-machine/scripts"


class LocalSEOCapabilityTests(unittest.TestCase):
    def run_helper(self, workspace, name, *args):
        return subprocess.run([sys.executable, str(SCRIPTS / name), *args], cwd=workspace,
                              capture_output=True, text=True)

    def test_content_audit_is_local_and_preserves_existing_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "article.md").write_text("# Inventory allocation\n\n## What is inventory allocation?\n\n"
                "Inventory allocation is the process of reserving stock for specific orders. "
                "It helps teams fulfill each order without promising the same unit twice. "
                "For example, the warehouse can reserve ten units for a retailer before listing "
                "the remaining stock online. Unlike forecasting, allocation assigns existing stock to current needs.")
            args = ["article.md", "--keyword", "inventory allocation", "--output", "audit.json"]
            run = self.run_helper(root, "audit_content.py", *args)
            self.assertEqual(run.returncode, 0, run.stderr)
            report = json.loads((root / "audit.json").read_text())
            self.assertTrue(report["passage_readiness"]["strong"])
            self.assertFalse(report["ranking_or_citation_lift_established"])
            before = (root / "audit.json").read_bytes()
            self.assertNotEqual(self.run_helper(root, "audit_content.py", *args).returncode, 0)
            self.assertEqual((root / "audit.json").read_bytes(), before)

    def test_keyword_comparison_uses_supplied_files_and_keywords(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "article.mdx").write_text('---\ntitle: Inventory planning\ndescription: Stock allocation\n---\n# Inventory planning\n\n## Stock allocation\n\nAllocate existing stock carefully.')
            result = self.run_helper(root, "compare_keyword_targets.py", "--files", "article.mdx",
                                     "--keywords", "inventory planning", "stock allocation", "--json")
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = json.loads(result.stdout)[0]["results"]
            self.assertTrue(rows[0]["in_title"])
            self.assertFalse(rows[1]["in_title"])
            self.assertTrue(rows[1]["in_h2_h3"])

    def test_local_opportunities_respect_supplied_brand_terms_and_expose_competing_pages(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "gsc.json").write_text(json.dumps({"current_rows": [
                {"query": "inventory planning", "page": "https://example.com/a", "impressions": 600, "clicks": 5, "position": 8},
                {"query": "inventory planning", "page": "https://example.com/b", "impressions": 400, "clicks": 3, "position": 9},
                {"query": "Example Brand pricing", "page": "https://example.com/pricing", "impressions": 1000, "clicks": 20, "position": 6},
            ]}))
            result = self.run_helper(root, "score_seo_opportunities.py", "gsc.json", "--brand-term", "Example Brand")
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["paid_calls"], 0)
            row = report["opportunities"][0]
            self.assertEqual(row["query"], "inventory planning")
            self.assertTrue(row["cannibalization_signal"])
            self.assertEqual(len(row["competing_site_pages"]), 2)
            self.assertEqual(report["skipped"][0]["reason"], "branded_query")


if __name__ == "__main__":
    unittest.main()
