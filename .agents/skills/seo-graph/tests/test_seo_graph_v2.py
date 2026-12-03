import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


import analyze_seo_graph as analyze  # noqa: E402
from build_seo_graph import (  # noqa: E402
    KeywordEntry,
    _entity_id_from_fields,
    load_entity_registry,
    strip_mdx_noise,
)


def lexical_similarity(text_a: str, text_b: str) -> float:
    left = set(analyze.normalize_topic(text_a).split())
    right = set(analyze.normalize_topic(text_b).split())
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


class FakeScorer:
    def similarity(self, text_a: str, text_b: str) -> float:
        return lexical_similarity(text_a, text_b)

    def similarities(self, query_text: str, candidate_texts):
        return [self.similarity(query_text, candidate) for candidate in candidate_texts]


class SeoGraphV2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_get_semantic_scorer = analyze.get_semantic_scorer
        self._orig_semantic_similarity = analyze.semantic_similarity
        self._orig_best_semantic_similarity = analyze.best_semantic_similarity
        self._orig_weighted_page_similarity = analyze.weighted_semantic_similarity_for_page

        analyze.get_semantic_scorer = lambda: FakeScorer()
        analyze.semantic_similarity = lexical_similarity
        analyze.best_semantic_similarity = lambda query, candidates: max(
            [lexical_similarity(query, candidate) for candidate in candidates] or [0.0]
        )
        analyze.weighted_semantic_similarity_for_page = (
            lambda query, page, semantic_weights=None: lexical_similarity(
                query,
                f"{page.title} {page.description} {page.url_path} {getattr(page, 'body_text', '')}",
            )
        )

    def tearDown(self) -> None:
        analyze.get_semantic_scorer = self._orig_get_semantic_scorer
        analyze.semantic_similarity = self._orig_semantic_similarity
        analyze.best_semantic_similarity = self._orig_best_semantic_similarity
        analyze.weighted_semantic_similarity_for_page = self._orig_weighted_page_similarity

    def test_strip_mdx_noise_removes_components_and_code(self) -> None:
        raw = """
# Heading
import Something from "./x";

<HighlightBox type=\"tip\">Useful tip</HighlightBox>

`inline_code`

```ts
const secret = true
```

[practice planning inventory](/blog/path)
"""
        cleaned = strip_mdx_noise(raw, max_tokens=12)
        lowered = cleaned.lower()

        self.assertNotIn("highlightbox", lowered)
        self.assertNotIn("inline_code", lowered)
        self.assertNotIn("secret", lowered)
        self.assertIn("practice planning inventory", lowered)
        self.assertLessEqual(len(cleaned.split()), 12)

    def test_entity_registry_separates_named_entities_and_concepts(self) -> None:
        import tempfile, json
        import build_seo_graph as build
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "context").mkdir()
            (workspace / "context/entity-registry.json").write_text(json.dumps({"entities": [
                {"id": "example-product", "canonical_name": "Example Product", "category": "named_entity"},
                {"id": "inventory-allocation", "canonical_name": "Inventory Allocation", "category": "concept"},
            ]}))
            try:
                build.configure_workspace(workspace)
                entries = load_entity_registry()
                self.assertEqual(len(entries), 2)
                self.assertEqual({entry["category"] for entry in entries}, {"named_entity", "concept"})
            finally:
                build.CONFIG_ROOT = None
                build.load_entity_registry.cache_clear()
                build.get_entity_kb_aliases.cache_clear()

    def test_registry_id_is_stable_without_wikidata(self) -> None:
        self.assertEqual(
            _entity_id_from_fields("Inventory allocation", "", "inventory-allocation"),
            "entity:registry:inventory-allocation",
        )

    def test_keyword_expansion_dedupes_and_filters_noise(self) -> None:
        page = SimpleNamespace(
            page_type="blog",
            title="Inventory planning practice methods",
            description="Daily planning inventory routine for readers",
            url_path="/blog/inventory-planning-practice-methods",
            body_text=(
                "Practice planning Inventory daily with short methods. "
                "Planning Inventory practice methods build confidence. "
                "Site app comparison and duolingo review should be ignored."
            ),
            matched_keywords=["inventory planning practice", "planning inventory methods"],
            matched_clusters=["Planning Practice"],
            entities=[
                {"name": "Site"},
                {"name": "Duolingo"},
                {"name": "Inventory planning"},
            ],
            competitor="duolingo",
        )
        dataset = {
            "pages": [page],
            "keywords": [
                KeywordEntry(term="inventory planning practice", volume=1200, source="target-keywords"),
                KeywordEntry(term="inventory forecasting app", volume=900, source="target-keywords"),
            ],
            "clusters": {
                "Planning Practice": {"inventory planning practice", "planning inventory methods"}
            },
            "semantic_weights": {
                "title": 0.34,
                "description": 0.2,
                "url_path": 0.14,
                "body": 0.32,
            },
        }

        df = analyze.build_keyword_expansion_candidates(
            dataset,
            semantic_weights=dataset["semantic_weights"],
            max_candidates_per_page=20,
            max_candidates_per_cluster=10,
            similarity_threshold=0.1,
            dedupe_threshold=0.7,
        )

        self.assertFalse(df.empty)
        self.assertTrue(
            {
                "candidate_term",
                "source",
                "seed_term",
                "semantic_score",
                "intent",
                "volume",
                "confidence",
                "recommended_action",
            }.issubset(set(df.columns))
        )

        candidates = df["candidate_term"].tolist()
        self.assertEqual(len(candidates), len(set(candidates)))
        self.assertFalse(any("site" in candidate for candidate in candidates))

    def test_keyword_expansion_scoring_is_deterministic(self) -> None:
        page = SimpleNamespace(
            page_type="blog",
            title="Inventory forecasting exercises",
            description="Forecasting methods and planning exercises",
            url_path="/blog/inventory-forecasting-exercises",
            body_text=(
                "Inventory forecasting practice with planning methods and forecasting. "
                "Forecasting practice for Inventory readers using daily routines."
            ),
            matched_keywords=["inventory forecasting practice"],
            matched_clusters=["Forecasting"],
            entities=[{"name": "Inventory planning"}],
            competitor="",
        )
        dataset = {
            "pages": [page],
            "keywords": [
                KeywordEntry(term="inventory forecasting practice", volume=1000, source="target-keywords"),
                KeywordEntry(term="inventory planning methods", volume=700, source="target-keywords"),
            ],
            "clusters": {
                "Forecasting": {"inventory forecasting practice", "inventory planning methods"}
            },
            "semantic_weights": {
                "title": 0.34,
                "description": 0.2,
                "url_path": 0.14,
                "body": 0.32,
            },
        }

        first = analyze.build_keyword_expansion_candidates(
            dataset,
            semantic_weights=dataset["semantic_weights"],
            max_candidates_per_page=12,
            max_candidates_per_cluster=8,
            similarity_threshold=0.1,
            dedupe_threshold=0.7,
        )
        second = analyze.build_keyword_expansion_candidates(
            dataset,
            semantic_weights=dataset["semantic_weights"],
            max_candidates_per_page=12,
            max_candidates_per_cluster=8,
            similarity_threshold=0.1,
            dedupe_threshold=0.7,
        )

        self.assertEqual(
            first[["candidate_term", "confidence", "semantic_score"]].to_dict(orient="records"),
            second[["candidate_term", "confidence", "semantic_score"]].to_dict(orient="records"),
        )

    def test_dataforseo_enrichment_disabled_emits_status_rows(self) -> None:
        dataset = {
            "pages": [],
            "keywords": [
                KeywordEntry(term="inventory forecasting practice", volume=1000, source="target-keywords"),
                KeywordEntry(term="inventory planning methods", volume=700, source="target-keywords"),
            ],
            "clusters": {"Forecasting": {"inventory forecasting practice"}},
        }

        df = analyze.build_dataforseo_enrichment(
            dataset,
            repo_root=Path.cwd(),
            enabled=False,
            query_limit=2,
            location_code=2840,
            result_limit=5,
        )

        rows = df.to_dict(orient="records")
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["status"] == "disabled" for row in rows))
        self.assertTrue(all(row["source"] == "disabled" for row in rows))

    def test_opportunity_queue_uses_dataforseo_metrics(self) -> None:
        serp_gap = analyze.pd.DataFrame(
            [
                {
                    "query": "inventory forecasting practice",
                    "dimension": "topic",
                    "term": "daily methods",
                    "gap_score": 0.72,
                    "priority": "high",
                    "confidence": 0.81,
                    "query_volume": 600,
                },
                {
                    "query": "inventory forecasting routine",
                    "dimension": "topic",
                    "term": "morning routine",
                    "gap_score": 0.52,
                    "priority": "high",
                    "confidence": 0.73,
                    "query_volume": 250,
                },
            ]
        )
        enrichment = analyze.pd.DataFrame(
            [
                {
                    "query": "inventory forecasting practice",
                    "normalized_query": "inventory forecasting practice",
                    "search_volume": 1900,
                    "cpc": 2.4,
                    "competition": 0.18,
                    "status": "ok",
                    "source": "dataforseo",
                },
                {
                    "query": "inventory forecasting routine",
                    "normalized_query": "inventory forecasting routine",
                    "search_volume": 350,
                    "cpc": 0.0,
                    "competition": 0.76,
                    "status": "ok",
                    "source": "dataforseo",
                },
            ]
        )

        df = analyze.build_opportunity_queue(
            serp_gap=serp_gap,
            dataforseo_enrichment=enrichment,
        )

        rows = df.to_dict(orient="records")
        self.assertEqual(rows[0]["query"], "inventory forecasting practice")
        self.assertGreater(rows[0]["opportunity_score"], rows[1]["opportunity_score"])
        self.assertEqual(rows[0]["dfs_search_volume"], 1900)
        self.assertEqual(rows[0]["dfs_status"], "ok")


if __name__ == "__main__":
    unittest.main()
