import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

MODULE = Path(__file__).resolve().parents[1] / ".agents/skills/seo-machine/data_sources/modules/dataforseo_audit.py"
spec = importlib.util.spec_from_file_location("budgeted_dataforseo", MODULE)
client_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client_module)


class BudgetedDataForSEOTests(unittest.TestCase):
    def test_missing_credentials_are_reported_without_request_or_empty_success(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            session = Mock()
            client = client_module.DataForSEO(repo_root=Path(directory), session=session)
            result = client.keyword_ideas(["inventory planning"])
            self.assertFalse(result["ok"])
            self.assertEqual(result["errors"][0]["type"], "missing_credentials")
            session.post.assert_not_called()
            self.assertEqual(client.actual_cost_usd, 0)

    def test_paid_enablement_does_not_override_zero_allowance(self):
        env = {"DATAFORSEO_PAID_ENABLED": "true"}
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, env, clear=True):
            session = Mock()
            client = client_module.DataForSEO(login="synthetic", password="synthetic", repo_root=Path(directory),
                session=session, allow_paid=True, budget_usd=0, pricing_as_of="2026-01-01",
                pricing_estimates={"keyword_ideas": .1})
            result = client.keyword_ideas(["inventory planning"])
            self.assertFalse(result["ok"])
            self.assertIn(result["errors"][0]["type"], {"budget_exhausted", "paid_disabled"})
            session.post.assert_not_called()

    def test_unknown_plan_prices_are_unavailable(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            client = client_module.DataForSEO(repo_root=Path(directory), budget_usd=10, session=Mock())
            plan = client.estimate_plan([{"endpoint": "keyword_ideas", "pricing_key": "keyword_ideas", "requests": 1, "units": 1}])
            self.assertFalse(plan["within_budget"])
            self.assertIn("keyword_ideas", plan["missing_price_keys"])


if __name__ == "__main__":
    unittest.main()
