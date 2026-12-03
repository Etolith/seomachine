import importlib.util
import json
from datetime import date
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/run_ctr_analysis.py"
spec = importlib.util.spec_from_file_location("ctr_analysis", SCRIPT)
ctr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ctr)


class CTRAnalysisTests(unittest.TestCase):
    def analyze(self, workspace, updates=None, posthog=None, sessions=20):
        if updates:
            (workspace / "content-updates.json").write_text(json.dumps(updates))
        pages = {
            "/guide": {"url": "https://example.com/guide", "clicks": 20, "impressions": 1000, "ctr": .02, "position": 7},
            "/baseline": {"url": "https://example.com/baseline", "clicks": 100, "impressions": 1000, "ctr": .10, "position": 7},
        }
        ga = {"/guide": {"sessions": sessions, "engagement_rate": .7,
                         "average_session_duration_seconds": 60, "key_events": 0}}
        return ctr.analyze(workspace, pages, {}, ga, [],
                           posthog or {"status": "unavailable", "by_path": {}},
                           date(2026, 1, 1), date(2026, 1, 28),
                           SimpleNamespace(min_impressions=50, max_position=20, days=28))

    def test_recent_update_changes_recommendation_without_changing_observed_ctr(self):
        with tempfile.TemporaryDirectory() as directory:
            report = self.analyze(Path(directory), updates={"/guide": "2026-01-20"})
            guide = next(row for row in report["opportunities"] if row["path"] == "/guide")
            self.assertEqual(guide["recommended_action"], "monitor_recent_change")
            self.assertEqual(guide["ctr"], .02)
            self.assertAlmostEqual(guide["modeled_additional_clicks_at_site_median"], 40)

    def test_tracking_anomaly_takes_priority_over_metadata_edit(self):
        with tempfile.TemporaryDirectory() as directory:
            report = self.analyze(Path(directory), sessions=100)
            guide = next(row for row in report["opportunities"] if row["path"] == "/guide")
            self.assertEqual(guide["recommended_action"], "audit_tracking_before_ctr_action")
            self.assertEqual(len(report["tracking_anomalies"]), 1)

    def test_unconfigured_posthog_is_unavailable_without_a_request(self):
        with patch.dict("os.environ", {}, clear=True), patch.object(ctr.urllib.request, "urlopen") as fetch:
            result = ctr.fetch_posthog(date(2026, 1, 1), date(2026, 1, 28))
            self.assertEqual(result["status"], "unavailable")
            fetch.assert_not_called()

    def test_custom_conversion_events_contribute_to_priority(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(ctr, "CONVERSION_EVENTS", {"order_completed"}):
            root = Path(directory)
            without = self.analyze(root)
            with_conversion = self.analyze(root, posthog={"status": "available", "by_path": {
                "/guide": {"cta_sessions": 10, "order_completed_sessions": 5}}})
            base = next(row for row in without["opportunities"] if row["path"] == "/guide")
            converted = next(row for row in with_conversion["opportunities"] if row["path"] == "/guide")
            self.assertAlmostEqual(converted["priority_score"], base["priority_score"] * 1.5)


if __name__ == "__main__":
    unittest.main()
