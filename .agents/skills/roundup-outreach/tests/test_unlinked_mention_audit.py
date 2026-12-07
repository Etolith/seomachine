from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path


SCRIPT = Path(__file__).parents[1] / "scripts" / "run_unlinked_mention_audit.py"
SPEC = importlib.util.spec_from_file_location("run_unlinked_mention_audit", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(MODULE)


class UnlinkedMentionAuditTests(unittest.TestCase):
    def inspect(self, html: str):
        return MODULE.inspect_html(
            requested_url="https://publisher.example/best-inventory-apps/",
            final_url="https://publisher.example/best-inventory-apps/",
            html=html,
            brand="Example Brand",
            site_domain="example.com",
        )

    def test_three_plain_text_mentions_are_verified_unlinked(self):
        row = self.inspect("""
            <html><head><title>Best Inventory Apps</title>
            <meta name="author" content="Thierry">
            <meta property="article:published_time" content="2026-05-02"></head>
            <body><table><tr><td>Example Brand</td></tr></table>
            <p>Example Brand is useful for pronunciation.</p>
            <p>Choose Example Brand or Pimsleur.</p></body></html>
        """)
        self.assertEqual(row["status"], "unlinked_brand_mention")
        self.assertEqual(row["brand_mention_count"], 3)
        self.assertEqual(row["target_link_count"], 0)
        self.assertEqual(row["author"], "Thierry")
        self.assertEqual(row["published"], "2026-05-02")

    def test_any_direct_canonical_link_makes_page_already_linked(self):
        row = self.inspect("""
            <html><body><p>Example Brand is useful.</p>
            <a href="https://example.com/inventory-pronunciation-app">Learn more</a></body></html>
        """)
        self.assertEqual(row["status"], "linked_to_target")
        self.assertEqual(row["target_link_count"], 1)

    def test_social_company_tag_is_an_indirect_link(self):
        row = self.inspect("""
            <html><body><a href="https://linkedin.com/company/example-brand">Example Brand</a></body></html>
        """)
        self.assertEqual(row["status"], "indirect_brand_link")
        self.assertTrue(row["manual_review"])

    def test_tracking_redirect_is_not_assumed_to_be_a_direct_link(self):
        row = self.inspect("""
            <html><body><p>Example Brand is useful.</p>
            <a href="https://publisher.example/go?url=https%3A%2F%2Fexample.com">Visit</a></body></html>
        """)
        self.assertEqual(row["status"], "possible_tracking_link")
        self.assertEqual(row["target_link_count"], 0)
        self.assertTrue(row["manual_review"])

    def test_configured_query_plan_is_deep_and_costed(self):
        broad, context = MODULE.build_queries("Example Brand", ["review", "software"])
        self.assertEqual(broad, '"Example Brand"')
        self.assertIn('"Example Brand" software', context)
        estimate = MODULE.estimated_serp_cost(1, 100) + MODULE.estimated_serp_cost(len(context), 20)
        self.assertAlmostEqual(estimate, 0.028)


if __name__ == "__main__":
    unittest.main()
