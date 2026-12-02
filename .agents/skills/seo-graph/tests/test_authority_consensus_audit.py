import sys
import unittest
from pathlib import Path
from types import SimpleNamespace


SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import run_authority_consensus_audit as audit  # noqa: E402


class AuthorityConsensusAuditTests(unittest.TestCase):
    def setUp(self):
        self.previous_domain = audit.build.SITE_DOMAIN
        audit.build.SITE_DOMAIN = "example.com"

    def tearDown(self):
        audit.build.SITE_DOMAIN = self.previous_domain

    def test_consensus_requires_independent_domains(self) -> None:
        result = {
            "organic_results": [
                {
                    "domain": "alpha.example",
                    "url": "https://alpha.example/one",
                    "title": "Inventory stock level guide",
                    "description": "Use a Inventory stock level guide for forecasting.",
                },
                {
                    "domain": "alpha.example",
                    "url": "https://alpha.example/two",
                    "title": "Inventory stock level guide and examples",
                    "description": "More examples from the same publisher.",
                },
                {
                    "domain": "beta.example",
                    "url": "https://beta.example/guide",
                    "title": "Inventory stock level guide",
                    "description": "A visual forecasting lesson.",
                },
            ]
        }

        rows = audit.consensus_terms(result)
        stock = next(row for row in rows if row["term"] == "inventory stock level guide")

        self.assertEqual(stock["supporting_domain_count"], 2)
        self.assertEqual(stock["serp_domain_count"], 2)
        self.assertEqual(stock["domain_consensus"], 1.0)

    def test_consensus_removes_search_snippet_boilerplate(self) -> None:
        result = {
            "organic_results": [
                {"domain": "alpha.example", "url": "https://alpha.example/a", "title": "Inventory forecasting", "description": "What is forecasting? Read more"},
                {"domain": "beta.example", "url": "https://beta.example/b", "title": "Inventory forecasting", "description": "What is forecasting? Read more"},
            ]
        }

        terms = {row["term"] for row in audit.consensus_terms(result)}

        self.assertNotIn("read more", terms)
        self.assertIn("what is forecasting", terms)

    def test_owner_selection_prefers_exact_canonical_intent_page(self) -> None:
        pages = [
            SimpleNamespace(
                title="Best Inventory Forecasting Apps in 2026",
                url_path="/blog/guides/best-inventory-forecasting-apps-2026",
                page_type="blog",
            ),
            SimpleNamespace(
                title="Inventory Forecasting App & Checker",
                url_path="/inventory-forecasting-app",
                page_type="intent",
            ),
        ]
        original = audit.analyze.weighted_semantic_similarity_for_page
        audit.analyze.weighted_semantic_similarity_for_page = lambda query, page, semantic_weights: (
            0.75 if page.page_type == "blog" else 0.72
        )
        try:
            owner, relevance, _, _, status, _ = audit.choose_owner("inventory forecasting app", pages, {})
        finally:
            audit.analyze.weighted_semantic_similarity_for_page = original

        self.assertEqual(owner.url_path, "/inventory-forecasting-app")
        self.assertEqual(relevance, 0.72)
        self.assertIn(status, {"strong", "contested"})

    def test_spam_backlinks_are_excluded_from_external_authority(self) -> None:
        page = SimpleNamespace(
            url_path="/blog/guides/inventory-stock-guide",
            title="Inventory stock forecasting guide",
            matched_keywords=["inventory stock forecasting"],
        )
        backlinks = [
            {
                "domain_from": "research.example",
                "url_from": "https://research.example/inventory-resources",
                "url_to": "https://example.com/blog/guides/inventory-stock-guide",
                "anchor": "Inventory stock forecasting guide",
                "domain_from_rank": 620,
            },
            {
                "domain_from": "links.example",
                "url_from": "https://links.example/buy-backlinks",
                "url_to": "https://example.com/blog/guides/inventory-stock-guide",
                "anchor": "buy backlinks rank first page",
                "domain_from_rank": 900,
            },
        ]

        score, direct_domains, root_domains, spam_count = audit.external_authority_for_page(page, backlinks)

        self.assertGreater(score, 0)
        self.assertEqual(direct_domains, 1)
        self.assertEqual(root_domains, 0)
        self.assertEqual(spam_count, 1)

    def test_external_topical_map_keeps_query_domain_term_edges(self) -> None:
        audit_rows = [{
            "query": "inventory forecasting",
            "owner_url": "/blog/guides/forecasting",
            "owner_title": "Inventory forecasting",
            "topical_relevance_score": 0.9,
        }]
        term_rows = [{
            "query": "inventory forecasting",
            "owner_url": "/blog/guides/forecasting",
            "term": "stock level",
            "domain_consensus": 0.7,
            "owner_covers_term": True,
        }]
        serp_results = [{
            "keyword": "inventory forecasting",
            "organic_results": [{
                "organic_rank": 1,
                "domain": "alpha.example",
                "url": "https://alpha.example/inventory-forecasting",
                "title": "Inventory stock level",
                "description": "A stock level guide",
            }],
        }]

        graph, edges = audit.build_external_topical_map(audit_rows, term_rows, serp_results)
        relations = {row["relation"] for row in edges}

        self.assertIn("owned_by", relations)
        self.assertIn("ranks_for", relations)
        self.assertIn("published_by", relations)
        self.assertIn("covers", relations)
        self.assertTrue(any(attrs.get("node_type") == "domain" for _, attrs in graph.nodes(data=True)))


if __name__ == "__main__":
    unittest.main()
