import argparse
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location("cwv_local", Path(__file__).resolve().parents[1] / "scripts/run_cwv_local.py")
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class LocalCWVTests(unittest.TestCase):
    def test_missing_inp_cannot_establish_a_full_pass(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "lighthouse.json"
            path.write_text(json.dumps({"audits": {"largest-contentful-paint": {"numericValue": 1200},
                                                    "cumulative-layout-shift": {"numericValue": 0.02}}}))
            result = MODULE.parse_lighthouse_json(path, "https://example.com", "mobile", 5)
            self.assertIsNone(result.metrics.inp_ms)
            self.assertEqual(result.pass_fail, "INCOMPLETE")
            self.assertEqual(result.cwv_status["inp"], "unknown")

    def test_validates_deduplicates_and_preserves_url_order(self):
        args = argparse.Namespace(urls=["https://example.com", "https://example.com"], urls_file=None)
        self.assertEqual(MODULE.read_urls(args), ["https://example.com"])
        args.urls = ["example.com"]
        with self.assertRaises(MODULE.CWVLocalError):
            MODULE.read_urls(args)

    def test_metric_thresholds_and_strategy_validation(self):
        self.assertEqual(MODULE.classify_cwv("lcp", 2500), "good")
        self.assertEqual(MODULE.classify_cwv("cls", 0.3), "poor")
        self.assertEqual(MODULE.parse_strategies("desktop,mobile,mobile"), ["mobile", "desktop"])
        with self.assertRaises(MODULE.CWVLocalError):
            MODULE.parse_strategies("tablet")


if __name__ == "__main__":
    unittest.main()
