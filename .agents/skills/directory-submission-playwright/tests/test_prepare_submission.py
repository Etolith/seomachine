import importlib.util
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location("directory_plan", Path(__file__).resolve().parents[1] / "scripts/prepare_submission.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class DirectoryPlanTests(unittest.TestCase):
    def test_detects_duplicate_without_changing_the_ledger(self):
        listing = {"directory_url": "https://directory.example/submit/", "product_url": "https://example.com/",
                   "fields": {"name": "Tool", "category": "Planning", "short_description": "Plan useful work."}}
        ledger = [{"directory_url": "https://directory.example/submit", "product_url": "https://example.com", "status": "pending_review"}]
        plan = MODULE.prepare(listing, ledger, Path.cwd())
        self.assertEqual(plan["status"], "duplicate_review_required")
        self.assertFalse(plan["external_action_performed"])
        self.assertEqual(ledger[0]["status"], "pending_review")

    def test_rejects_missing_product_facts_and_embedded_credentials(self):
        with self.assertRaises(ValueError):
            MODULE.prepare({"directory_url": "https://directory.example", "product_url": "https://example.com", "fields": {}}, [], Path.cwd())
        with self.assertRaises(ValueError):
            MODULE.canonical_url("https://user:password@example.com")

    def test_rejects_missing_assets(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError):
                MODULE.prepare({"directory_url": "https://directory.example", "product_url": "https://example.com",
                                "fields": {"name": "Tool", "category": "Planning", "short_description": "A plan."},
                                "assets": ["missing.png"]}, [], Path(temp))


if __name__ == "__main__":
    unittest.main()
