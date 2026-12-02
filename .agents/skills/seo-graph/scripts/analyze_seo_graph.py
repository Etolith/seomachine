#!/usr/bin/env python3
"""Analyze SEO graph and generate report + cannibalization outputs."""

from __future__ import annotations

import argparse
import importlib
import math
import itertools
import re
import shutil
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlparse
from urllib.request import Request, urlopen

def _missing_dependency(pkg: str, import_name: str | None = None) -> None:
    dep = import_name or pkg
    raise SystemExit(
        f"Missing dependency '{dep}'. Install skill deps with: "
        f"pip install -r {Path(__file__).resolve().parents[1] / 'requirements.txt'}"
    )


try:
    import networkx as nx
except ImportError:
    _missing_dependency("networkx")

try:
    import pandas as pd
except ImportError:
    _missing_dependency("pandas")

import build_seo_graph as build
from build_seo_graph import (
    DEFAULT_SEMANTIC_BODY_MAX_TOKENS,
    DEFAULT_SEMANTIC_WEIGHTS,
    build_dataset,
    extract_entities_for_page,
    find_repo_root,
    get_semantic_scorer,
    normalize_semantic_weights,
    normalize_topic,
    semantic_fields_for_page,
    weighted_page_similarity,
    weighted_query_similarity,
    write_graph_outputs,
)

DATE_TOKEN_RE = re.compile(r"(20\d{2}-\d{2}-\d{2})")
KEYWORD_MATCH_THRESHOLD = 0.56
TOPIC_MATCH_THRESHOLD = 0.52
PAIR_SEMANTIC_THRESHOLD = 0.69
PAIR_MIN_SCORE = 0.52
CROSS_INTENT_SEMANTIC_THRESHOLD = 0.78
CROSS_INTENT_KEYWORD_THRESHOLD = 0.38
COMPARE_CROSS_TYPE_SEMANTIC_THRESHOLD = 0.82
COMPARE_CROSS_TYPE_KEYWORD_THRESHOLD = 0.5
COMPARE_CROSS_COMPETITOR_SEMANTIC_THRESHOLD = 0.9
COMPARE_CROSS_COMPETITOR_KEYWORD_THRESHOLD = 0.62
NOISY_ENTITY_TERM_RE = re.compile(r"^(?:[a-z]{0,2}\d{1,4})(?:\s+[a-z]{0,2}\d{1,4})*$", re.I)
SEO_GRAPH_ARTIFACT_GLOBS = (
    "seo-graph-report-*.md",
    "seo-graph-nodes-*.csv",
    "seo-graph-edges-*.csv",
    "seo-cannibalization-*.csv",
    "seo-canonical-conflicts-*.csv",
    "seo-anchor-relevance-*.csv",
    "seo-hub-link-opportunities-*.csv",
    "seo-serp-semantic-gap-*.csv",
    "seo-dataforseo-enrichment-*.csv",
    "seo-keyword-expansion-*.csv",
    "seo-opportunities-*.csv",
    "seo-graph-*.gexf",
    "seo-graph-*.html",
    "seo-graph-*.json",
)

GENERIC_ANCHOR_TEXT = {
    "click here",
    "read more",
    "learn more",
    "here",
    "this",
    "this article",
    "more",
    "details",
    "visit",
    "source",
}

GENERIC_ENTITY_TERMS = set()

EXPANSION_DEFAULT_MAX_CANDIDATES_PER_PAGE = 12
EXPANSION_DEFAULT_MAX_CANDIDATES_PER_CLUSTER = 8
EXPANSION_DEFAULT_SIMILARITY_THRESHOLD = 0.46
EXPANSION_DEFAULT_DEDUPE_THRESHOLD = 0.88
EXPANSION_MIN_CONFIDENCE = 0.5
DATAFORSEO_DEFAULT_QUERY_LIMIT = 8
RUN_BUDGET_USD = 0.0
RUN_MAX_REQUESTS = 8
RUN_PRICING_DATE = None
RUN_SERP_UNIT_PRICE = None
DATAFORSEO_DEFAULT_LOCATION_CODE = 2840
EXPANSION_TOKEN_RE = re.compile(r"[a-z][a-z0-9']+")
EXPANSION_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "how",
    "in",
    "into",
    "is",
    "it",
    "of",
    "on",
    "or",
    "that",
    "the",
    "to",
    "with",
    "your",
    "you",
    "this",
    "these",
    "those",
    "our",
    "their",
    "his",
    "her",
    "its",
    "can",
    "will",
    "just",
    "than",
    "then",
    "about",
    "over",
    "under",
    "more",
    "most",
    "very",
    "also",
    "using",
    "use",
    "used",
    "via",
    "free",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analyze SEO graph artifacts and produce reports.")
    parser.add_argument("--config", type=Path, help="Workspace graph JSON configuration")
    parser.add_argument("--repo-root", type=Path, default=None, help="Override repository root path")
    parser.add_argument("--keyword-csv", type=Path, default=None, help="Optional keyword planner CSV export")
    parser.add_argument("--date", dest="report_date", default=None, help="Output date suffix (YYYY-MM-DD)")
    parser.add_argument(
        "--focus",
        choices=["all", "blog", "compare", "intent", "visual"],
        default="all",
        help="Filter reporting scope by page type",
    )
    parser.add_argument(
        "--no-archive",
        action="store_true",
        help="Skip archive hygiene for research, drafts, and rewrites outputs.",
    )
    parser.add_argument(
        "--diagnose-cannibalization",
        action="store_true",
        help="Print a pair-level diagnosis of cannibalization keyword overlap and field triggers.",
    )
    parser.add_argument(
        "--diagnose-limit",
        type=int,
        default=10,
        help="Maximum number of diagnosed cannibalization pairs to print/write.",
    )
    parser.add_argument(
        "--diagnose-url",
        action="append",
        default=[],
        help="Optional URL-path substring filter for diagnosis rows (repeatable).",
    )
    parser.add_argument(
        "--diagnose-output",
        type=Path,
        default=None,
        help="Optional path to write diagnosis markdown output. Prints to stdout when omitted.",
    )
    parser.add_argument(
        "--diagnose-field-contributions",
        action="store_true",
        help="Include title/description/url/body contribution scores in diagnose output.",
    )
    parser.add_argument(
        "--semantic-title-weight",
        type=float,
        default=DEFAULT_SEMANTIC_WEIGHTS["title"],
        help="Relative title weight in semantic scoring.",
    )
    parser.add_argument(
        "--semantic-description-weight",
        type=float,
        default=DEFAULT_SEMANTIC_WEIGHTS["description"],
        help="Relative description weight in semantic scoring.",
    )
    parser.add_argument(
        "--semantic-url-weight",
        type=float,
        default=DEFAULT_SEMANTIC_WEIGHTS["url_path"],
        help="Relative URL-path weight in semantic scoring.",
    )
    parser.add_argument(
        "--semantic-body-weight",
        type=float,
        default=DEFAULT_SEMANTIC_WEIGHTS["body"],
        help="Relative body-text weight in semantic scoring.",
    )
    parser.add_argument(
        "--semantic-body-max-tokens",
        type=int,
        default=DEFAULT_SEMANTIC_BODY_MAX_TOKENS,
        help="Maximum tokens kept from sanitized MDX body text per page.",
    )
    parser.add_argument(
        "--disable-keyword-expansion",
        action="store_true",
        help="Disable keyword expansion artifact generation.",
    )
    parser.add_argument(
        "--expansion-max-candidates-per-page",
        type=int,
        default=EXPANSION_DEFAULT_MAX_CANDIDATES_PER_PAGE,
        help="Max keyword expansion candidates retained per page.",
    )
    parser.add_argument(
        "--expansion-max-candidates-per-cluster",
        type=int,
        default=EXPANSION_DEFAULT_MAX_CANDIDATES_PER_CLUSTER,
        help="Max keyword expansion candidates retained per cluster.",
    )
    parser.add_argument(
        "--expansion-semantic-threshold",
        type=float,
        default=EXPANSION_DEFAULT_SIMILARITY_THRESHOLD,
        help="Minimum weighted semantic score for a keyword expansion candidate.",
    )
    parser.add_argument(
        "--expansion-dedupe-threshold",
        type=float,
        default=EXPANSION_DEFAULT_DEDUPE_THRESHOLD,
        help="Embedding threshold used to merge near-duplicate candidate terms.",
    )
    parser.add_argument(
        "--expansion-query-csv",
        type=Path,
        default=None,
        help="Optional query CSV (GSC/SEO export) used as additional expansion seed input.",
    )
    parser.add_argument(
        "--serp-query-limit",
        type=int,
        default=8,
        help="Number of target queries to use for SERP semantic-gap analysis.",
    )
    parser.add_argument(
        "--serp-result-limit",
        type=int,
        default=6,
        help="Top competitor results per query when fetching SERP snapshots.",
    )
    parser.add_argument(
        "--serp-timeout-seconds",
        type=int,
        default=18,
        help="Network timeout for SERP snapshot fetch calls.",
    )
    parser.add_argument(
        "--no-serp-fetch",
        action="store_true", default=True,
        help="Disable live SERP fetch and use local compare metadata fallback only.",
    )
    parser.add_argument(
        "--enable-dataforseo",
        action="store_true",
        help="Enable optional DataForSEO query enrichment for scoring and monitoring artifacts.",
    )
    parser.add_argument(
        "--dataforseo-query-limit",
        type=int,
        default=DATAFORSEO_DEFAULT_QUERY_LIMIT,
        help="Number of top SEO graph queries to enrich via DataForSEO when enabled.",
    )
    parser.add_argument(
        "--dataforseo-location-code",
        type=int,
        default=DATAFORSEO_DEFAULT_LOCATION_CODE,
        help="DataForSEO location code for enrichment requests (2840 = USA).",
    )
    parser.add_argument("--allow-live-serp-fetch", dest="no_serp_fetch", action="store_false", help="Opt in to live SERP snapshots")
    parser.add_argument("--archive", dest="no_archive", action="store_false", help="Opt in to archiving older graph artifacts within workspace research/")
    parser.add_argument("--budget-usd", type=float, default=0.0)
    parser.add_argument("--max-requests", type=int, default=8)
    parser.add_argument("--pricing-as-of")
    parser.add_argument("--serp-unit-price-usd", type=float)
    return parser.parse_args()


def extract_date_token(path: Path) -> str | None:
    match = DATE_TOKEN_RE.search(path.name)
    return match.group(1) if match else None


def move_file_to_archive(source: Path, archive_dir: Path) -> Path:
    archive_dir.mkdir(parents=True, exist_ok=True)
    destination = archive_dir / source.name
    counter = 1

    while destination.exists():
        destination = archive_dir / f"{source.stem}-{counter}{source.suffix}"
        counter += 1

    shutil.move(str(source), str(destination))
    return destination


def archive_stale_seo_graph_artifacts(repo_root: Path, keep_date: str) -> list[Path]:
    research_dir = repo_root / "research"
    archive_root = research_dir / "archive"
    moved_paths: list[Path] = []

    if not research_dir.exists():
        return moved_paths

    for pattern in SEO_GRAPH_ARTIFACT_GLOBS:
        for artifact in sorted(research_dir.glob(pattern)):
            if not artifact.is_file():
                continue
            artifact_date = extract_date_token(artifact)
            if not artifact_date or artifact_date == keep_date:
                continue
            destination = move_file_to_archive(
                artifact,
                archive_root / f"seo-graph-{artifact_date}",
            )
            moved_paths.append(destination)

    return moved_paths


def archive_stale_markdown_outputs(
    base_dir: Path,
    keep_date: str,
) -> list[Path]:
    moved_paths: list[Path] = []

    if not base_dir.exists():
        return moved_paths

    for item in sorted(base_dir.iterdir()):
        if not item.is_file():
            continue
        if item.name == ".gitkeep" or item.suffix.lower() not in {".md", ".mdx"}:
            continue

        item_date = extract_date_token(item)
        if not item_date or item_date == keep_date:
            continue

        destination = move_file_to_archive(item, base_dir / "archive" / item_date)
        moved_paths.append(destination)

    return moved_paths


def classify_intent(page_type: str, title: str, url_path: str) -> str:
    lower = f"{title} {url_path}".lower()
    if page_type == "compare" or "/compare/" in lower:
        match = re.search(r"/compare/([^/\s?#]+)", lower)
        competitor = match.group(1).strip() if match else ""
        # Branded compare URLs have distinct SERP intent per competitor.
        if competitor:
            return f"comparison:{competitor}"
        return "comparison"
    if " vs " in lower:
        return "comparison"
    if any(token in lower for token in ("guide", "how", "tips", "mistake", "routine", "practice")):
        return "informational"
    return "mixed"


def normalized_entities_from_mentions(
    mentions: list[dict[str, Any]],
    *,
    strong_only: bool = False,
) -> set[str]:
    normalized_terms: set[str] = set()
    for mention in mentions:
        normalized = normalize_topic(str(mention.get("name", "")))
        if not normalized:
            continue
        if len(normalized) <= 3:
            continue
        if NOISY_ENTITY_TERM_RE.fullmatch(normalized):
            continue
        if any(char.isdigit() for char in normalized):
            alpha_tokens = [token for token in normalized.split() if re.search(r"[a-z]", token)]
            if len(alpha_tokens) <= 1:
                continue
            if len(normalized.split()) <= 3:
                continue
        if strong_only:
            has_disambiguation = bool(
                str(mention.get("wikidata_id", "")).strip()
                or str(mention.get("same_as", "")).strip()
            )
            evidence = str(mention.get("evidence", ""))
            trusted_source = evidence.startswith("dictionary:") or evidence.startswith("frontmatter:")
            token_count = len([token for token in normalized.split() if token])
            if token_count > 4:
                continue
            if not has_disambiguation and not trusted_source:
                continue
        normalized_terms.add(normalized)
    return normalized_terms


def build_entity_context(dataset: dict[str, Any]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for page in dataset["pages"]:
        for entity_term in normalized_entities_from_mentions(page.entities):
            counts[entity_term] = counts.get(entity_term, 0) + 1
    return {
        "doc_freq": counts,
        "page_count": max(1, len(dataset["pages"])),
    }


def is_non_discriminative_entity(term: str, entity_context: dict[str, Any]) -> bool:
    if term in GENERIC_ENTITY_TERMS:
        return True
    doc_freq = int(entity_context.get("doc_freq", {}).get(term, 0))
    page_count = int(entity_context.get("page_count", 1))
    return (doc_freq / max(1, page_count)) >= 0.45


def scored_entity_terms_for_page(
    page: Any,
    entity_context: dict[str, Any],
    *,
    strong_only: bool = False,
) -> set[str]:
    terms = normalized_entities_from_mentions(page.entities, strong_only=strong_only)
    return {
        term
        for term in terms
        if not is_non_discriminative_entity(term, entity_context)
    }


def semantic_similarity(text_a: str, text_b: str) -> float:
    return get_semantic_scorer().similarity(text_a, text_b)


def best_semantic_similarity(query: str, candidates: list[str]) -> float:
    if not candidates:
        return 0.0
    scores = get_semantic_scorer().similarities(query, candidates)
    return max(scores) if scores else 0.0


def build_page_graph(dataset: dict[str, Any]) -> nx.DiGraph:
    page_graph = nx.DiGraph()

    for page in dataset["pages"]:
        page_graph.add_node(
            page.node_id,
            title=page.title,
            url_path=page.url_path,
            page_type=page.page_type,
        )

    for source, target, attrs in dataset["graph"].edges(data=True):
        relation = attrs.get("relation")
        if relation != "internal_link":
            continue
        if source not in page_graph or target not in page_graph:
            continue
        weight = float(attrs.get("weight", 1.0))
        existing = page_graph.get_edge_data(source, target, default={}).get("weight", 0.0)
        page_graph.add_edge(source, target, weight=existing + weight)

    return page_graph


def compute_page_metrics(dataset: dict[str, Any], page_graph: nx.DiGraph) -> pd.DataFrame:
    pagerank = nx.pagerank(page_graph, weight="weight") if page_graph.number_of_nodes() else {}

    rows: list[dict[str, Any]] = []
    for page in dataset["pages"]:
        in_degree = page_graph.in_degree(page.node_id)
        out_degree = page_graph.out_degree(page.node_id)
        total_degree = in_degree + out_degree
        rows.append(
            {
                "node_id": page.node_id,
                "page_type": page.page_type,
                "title": page.title,
                "url_path": page.url_path,
                "in_degree": in_degree,
                "out_degree": out_degree,
                "total_degree": total_degree,
                "pagerank": pagerank.get(page.node_id, 0.0),
                "intent": classify_intent(page.page_type, page.title, page.url_path),
                "keywords": ", ".join(page.matched_keywords),
                "clusters": ", ".join(page.matched_clusters),
            }
        )

    metrics = pd.DataFrame(rows)
    metrics.sort_values(["pagerank", "in_degree", "out_degree"], ascending=False, inplace=True)
    return metrics


def find_orphans_and_weak_nodes(page_graph: nx.DiGraph, metrics: pd.DataFrame) -> pd.DataFrame:
    if page_graph.number_of_nodes() == 0:
        return pd.DataFrame()

    component_sizes: dict[str, int] = {}
    for component in nx.weakly_connected_components(page_graph):
        size = len(component)
        for node_id in component:
            component_sizes[node_id] = size

    annotated = metrics.copy()
    annotated["component_size"] = annotated["node_id"].map(component_sizes).fillna(1).astype(int)
    annotated["is_orphan"] = (annotated["in_degree"] == 0) & (annotated["out_degree"] == 0)
    annotated["is_link_gap"] = (annotated["in_degree"] == 0) | (annotated["out_degree"] == 0)
    annotated["is_weak"] = (
        annotated["is_orphan"]
        | annotated["is_link_gap"]
        | (annotated["component_size"] <= 2)
        | (annotated["total_degree"] <= 1)
    )

    gaps = annotated[annotated["is_weak"]].copy()
    gaps.sort_values(
        ["is_orphan", "is_link_gap", "in_degree", "out_degree", "pagerank"],
        ascending=[False, False, True, True, False],
        inplace=True,
    )
    return gaps


def cluster_coverage(dataset: dict[str, Any]) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    all_clusters: set[str] = set(dataset["clusters"].keys())

    for page in dataset["pages"]:
        for cluster_name in page.matched_clusters:
            all_clusters.add(cluster_name)
            rows.append(
                {
                    "cluster": cluster_name,
                    "page_type": page.page_type,
                    "url_path": page.url_path,
                }
            )

    if not rows:
        return pd.DataFrame(
            columns=["cluster", "blog_pages", "compare_pages", "intent_pages", "visual_pages", "total_pages"]
        )

    frame = pd.DataFrame(rows).drop_duplicates()
    grouped = (
        frame.groupby(["cluster", "page_type"]) ["url_path"].nunique().reset_index(name="page_count")
    )

    pivot = grouped.pivot(index="cluster", columns="page_type", values="page_count").fillna(0)
    pivot = pivot.reindex(columns=["blog", "compare", "intent", "visual"], fill_value=0)
    pivot["blog_pages"] = pivot.get("blog", 0).astype(int)
    pivot["compare_pages"] = pivot.get("compare", 0).astype(int)
    pivot["intent_pages"] = pivot.get("intent", 0).astype(int)
    pivot["visual_pages"] = pivot.get("visual", 0).astype(int)
    pivot["total_pages"] = (
        pivot["blog_pages"] + pivot["compare_pages"] + pivot["intent_pages"] + pivot["visual_pages"]
    )

    coverage = pivot[["blog_pages", "compare_pages", "intent_pages", "visual_pages", "total_pages"]].reset_index()

    missing_clusters = sorted(all_clusters - set(coverage["cluster"].tolist()))
    if missing_clusters:
        missing_rows = pd.DataFrame(
            {
                "cluster": missing_clusters,
                "blog_pages": [0] * len(missing_clusters),
                "compare_pages": [0] * len(missing_clusters),
                "intent_pages": [0] * len(missing_clusters),
                "visual_pages": [0] * len(missing_clusters),
                "total_pages": [0] * len(missing_clusters),
            }
        )
        coverage = pd.concat([coverage, missing_rows], ignore_index=True)

    coverage.sort_values(["total_pages", "cluster"], ascending=[True, True], inplace=True)
    return coverage


def find_missing_reciprocals(dataset: dict[str, Any]) -> pd.DataFrame:
    url_to_page = dataset["url_to_page"]
    compare_pages = [page for page in dataset["pages"] if page.page_type == "compare"]

    rows: list[dict[str, Any]] = []
    for compare_page in compare_pages:
        compare_links = set(compare_page.links)
        supporting = list(compare_page.related_posts)

        if not supporting:
            supporting = [url for url in dataset["internal_links_map"] if url.startswith("/blog/")][:3]

        missing_from_compare = [url for url in supporting if url not in compare_links]

        missing_backlinks: list[str] = []
        existing_backlinks: list[str] = []
        for blog_url in supporting:
            blog_page = url_to_page.get(blog_url)
            if blog_page is None:
                continue
            if compare_page.url_path in set(blog_page.links):
                existing_backlinks.append(blog_url)
            else:
                missing_backlinks.append(blog_url)

        rows.append(
            {
                "compare_url": compare_page.url_path,
                "compare_title": compare_page.title,
                "competitor": compare_page.competitor,
                "supporting_blogs": " | ".join(supporting),
                "missing_from_compare": " | ".join(missing_from_compare),
                "missing_backlinks": " | ".join(missing_backlinks),
                "existing_backlinks": " | ".join(existing_backlinks),
            }
        )

    return pd.DataFrame(rows)


def recommendation_for_compare_row(
    row: pd.Series,
    url_to_page: dict[str, Any],
) -> str:
    compare_url = row["compare_url"]
    competitor = row.get("competitor", "").strip() or "competitor"

    missing_backlinks = [item.strip() for item in str(row.get("missing_backlinks", "")).split("|") if item.strip()]
    if missing_backlinks:
        blog_url = missing_backlinks[0]
        blog_title = url_to_page.get(blog_url).title if url_to_page.get(blog_url) else blog_url
        return (
            f"Add a backlink in '{blog_title}' ({blog_url}) pointing to {compare_url} "
            f"with anchor 'Site vs {competitor}'."
        )

    missing_from_compare = [item.strip() for item in str(row.get("missing_from_compare", "")).split("|") if item.strip()]
    if missing_from_compare:
        blog_url = missing_from_compare[0]
        blog_title = url_to_page.get(blog_url).title if url_to_page.get(blog_url) else blog_url
        return f"Add a supporting link from {compare_url} to '{blog_title}' ({blog_url}) in the related resources section."

    supporting = [item.strip() for item in str(row.get("supporting_blogs", "")).split("|") if item.strip()]
    if supporting:
        blog_url = supporting[0]
        blog_title = url_to_page.get(blog_url).title if url_to_page.get(blog_url) else blog_url
        return f"Add a second contextual link from '{blog_title}' ({blog_url}) to {compare_url} near the feature-comparison table."

    return f"Add a contextual blog backlink to {compare_url} from the highest-authority relevant guide page."


def detect_cannibalization(
    dataset: dict[str, Any],
    focus: str = "all",
    *,
    semantic_weights: dict[str, float] | None = None,
) -> pd.DataFrame:
    pages = dataset["pages"]
    if focus in {"blog", "compare", "intent"}:
        pages = [page for page in pages if page.page_type == focus]
    entity_context = build_entity_context(dataset)
    resolved_weights = semantic_weights or dataset.get("semantic_weights") or DEFAULT_SEMANTIC_WEIGHTS

    pair_rows: list[dict[str, Any]] = []

    for left, right in itertools.combinations(pages, 2):
        left_keywords = {normalize_topic(item) for item in left.matched_keywords}
        right_keywords = {normalize_topic(item) for item in right.matched_keywords}
        shared_keywords = sorted(left_keywords & right_keywords)
        left_entities = scored_entity_terms_for_page(left, entity_context, strong_only=True)
        right_entities = scored_entity_terms_for_page(right, entity_context, strong_only=True)
        shared_entities = sorted(left_entities & right_entities)
        same_series = bool(
            getattr(left, "series", "").strip()
            and getattr(right, "series", "").strip()
            and getattr(left, "series", "").strip() == getattr(right, "series", "").strip()
        )

        union_count = len(left_keywords | right_keywords)
        keyword_overlap = (len(shared_keywords) / union_count) if union_count else 0.0
        entity_union_count = len(left_entities | right_entities)
        entity_overlap = (len(shared_entities) / entity_union_count) if entity_union_count else 0.0

        title_similarity = semantic_similarity(left.title, right.title)
        slug_similarity = semantic_similarity(
            left.slug.replace("-", " "),
            right.slug.replace("-", " "),
        )
        semantic_similarity_score, semantic_raw_fields, semantic_weighted_fields = weighted_page_similarity(
            left,
            right,
            weights=resolved_weights,
        )

        left_intent = classify_intent(left.page_type, left.title, left.url_path)
        right_intent = classify_intent(right.page_type, right.title, right.url_path)
        same_intent = left_intent == right_intent

        semantic_overlap = max(
            semantic_similarity_score,
            title_similarity * 0.65 + slug_similarity * 0.35,
        )
        score = (
            semantic_overlap * 0.58
            + keyword_overlap * 0.24
            + entity_overlap * 0.18
        )
        if same_series:
            score *= 0.82

        both_compare = left.page_type == "compare" and right.page_type == "compare"
        involves_compare = left.page_type == "compare" or right.page_type == "compare"
        if both_compare and not same_intent:
            # Different competitor compare pages usually map to distinct branded intent.
            if not (
                semantic_overlap >= COMPARE_CROSS_COMPETITOR_SEMANTIC_THRESHOLD
                and keyword_overlap >= COMPARE_CROSS_COMPETITOR_KEYWORD_THRESHOLD
                and title_similarity >= 0.86
            ):
                continue
        if involves_compare and not both_compare and left.page_type != right.page_type:
            # Compare-vs-blog/intent overlap is noisy unless the pair is genuinely near-duplicate.
            if not same_intent:
                continue
            if not (
                semantic_overlap >= COMPARE_CROSS_TYPE_SEMANTIC_THRESHOLD
                and keyword_overlap >= COMPARE_CROSS_TYPE_KEYWORD_THRESHOLD
            ):
                continue

        if same_intent:
            is_probable = (
                (semantic_overlap >= PAIR_SEMANTIC_THRESHOLD and (keyword_overlap >= 0.16 or entity_overlap >= 0.12))
                or (semantic_overlap >= 0.76 and keyword_overlap >= 0.3)
                or (keyword_overlap >= 0.45 and semantic_overlap >= 0.6)
                or (entity_overlap >= 0.36 and semantic_overlap >= 0.62)
            )
        else:
            is_probable = (
                semantic_overlap >= CROSS_INTENT_SEMANTIC_THRESHOLD
                and keyword_overlap >= CROSS_INTENT_KEYWORD_THRESHOLD
                and (title_similarity >= 0.72 or entity_overlap >= 0.24)
            )

        if same_series:
            is_probable = (
                semantic_overlap >= 0.84
                and keyword_overlap >= 0.52
                and (title_similarity >= 0.8 or entity_overlap >= 0.26)
            )

        if not is_probable or score < PAIR_MIN_SCORE:
            continue

        risk = "high" if score >= 0.8 else "medium"
        reason = []
        if same_intent:
            reason.append(f"shared intent ({left_intent})")
        if same_series:
            reason.append(f"same series ({getattr(left, 'series', '').strip()})")
        if semantic_overlap >= PAIR_SEMANTIC_THRESHOLD:
            reason.append(f"semantic similarity {semantic_overlap:.2f}")
        if title_similarity >= 0.68:
            reason.append(f"title similarity {title_similarity:.2f}")
        if keyword_overlap >= 0.24:
            reason.append(f"keyword overlap {keyword_overlap:.2f}")
        if entity_overlap >= 0.24:
            reason.append(f"entity overlap {entity_overlap:.2f}")

        pair_rows.append(
            {
                "page_a": left.url_path,
                "page_b": right.url_path,
                "title_a": left.title,
                "title_b": right.title,
                "page_type_a": left.page_type,
                "page_type_b": right.page_type,
                "intent_a": left_intent,
                "intent_b": right_intent,
                "semantic_similarity": round(semantic_overlap, 4),
                "title_similarity": round(title_similarity, 4),
                "keyword_overlap": round(keyword_overlap, 4),
                "entity_overlap": round(entity_overlap, 4),
                "shared_keywords": " | ".join(shared_keywords[:8]),
                "shared_entities": " | ".join(shared_entities[:8]),
                "same_series": same_series,
                "series_name": getattr(left, "series", "").strip() if same_series else "",
                "risk": risk,
                "score": round(score, 4),
                "reason": "; ".join(reason),
                "recommended_action": (
                    "Differentiate target query, update title/H1, and tighten internal-link anchors"
                    f" around entities: {', '.join(shared_entities[:3]) or 'n/a'}."
                ),
                "semantic_title_raw": round(float(semantic_raw_fields.get("title", 0.0)), 4),
                "semantic_description_raw": round(float(semantic_raw_fields.get("description", 0.0)), 4),
                "semantic_url_raw": round(float(semantic_raw_fields.get("url_path", 0.0)), 4),
                "semantic_body_raw": round(float(semantic_raw_fields.get("body", 0.0)), 4),
                "semantic_title_weighted": round(float(semantic_weighted_fields.get("title", 0.0)), 4),
                "semantic_description_weighted": round(float(semantic_weighted_fields.get("description", 0.0)), 4),
                "semantic_url_weighted": round(float(semantic_weighted_fields.get("url_path", 0.0)), 4),
                "semantic_body_weighted": round(float(semantic_weighted_fields.get("body", 0.0)), 4),
            }
        )

    if not pair_rows:
        return pd.DataFrame(
            columns=[
                "group_id",
                "page_a",
                "page_b",
                "title_a",
                "title_b",
                "page_type_a",
                "page_type_b",
                "intent_a",
                "intent_b",
                "semantic_similarity",
                "title_similarity",
                "keyword_overlap",
                "entity_overlap",
                "shared_keywords",
                "shared_entities",
                "same_series",
                "series_name",
                "risk",
                "score",
                "reason",
                "recommended_action",
                "semantic_title_raw",
                "semantic_description_raw",
                "semantic_url_raw",
                "semantic_body_raw",
                "semantic_title_weighted",
                "semantic_description_weighted",
                "semantic_url_weighted",
                "semantic_body_weighted",
            ]
        )

    pairs_df = pd.DataFrame(pair_rows)

    graph = nx.Graph()
    for row in pair_rows:
        graph.add_edge(row["page_a"], row["page_b"])

    group_map: dict[str, int] = {}
    group_id = 1
    for component in nx.connected_components(graph):
        if len(component) < 2:
            continue
        for page in component:
            group_map[page] = group_id
        group_id += 1

    def pick_group_id(row: pd.Series) -> int:
        return group_map.get(row["page_a"], group_map.get(row["page_b"], 0))

    pairs_df["group_id"] = pairs_df.apply(pick_group_id, axis=1)
    pairs_df.sort_values(["group_id", "score", "risk"], ascending=[True, False, True], inplace=True)

    columns = [
        "group_id",
        "page_a",
        "page_b",
        "title_a",
        "title_b",
        "page_type_a",
        "page_type_b",
        "intent_a",
        "intent_b",
        "semantic_similarity",
        "title_similarity",
        "keyword_overlap",
        "entity_overlap",
        "shared_keywords",
        "shared_entities",
        "same_series",
        "series_name",
        "risk",
        "score",
        "reason",
        "recommended_action",
        "semantic_title_raw",
        "semantic_description_raw",
        "semantic_url_raw",
        "semantic_body_raw",
        "semantic_title_weighted",
        "semantic_description_weighted",
        "semantic_url_weighted",
        "semantic_body_weighted",
    ]
    return pairs_df[columns]


def normalized_keyword_set(terms: list[str]) -> set[str]:
    return {normalize_topic(term) for term in terms if normalize_topic(term)}


def keyword_hits_field(normalized_keyword: str, field_text: str) -> bool:
    haystack = normalize_topic(field_text)
    if not normalized_keyword or not haystack:
        return False
    if normalized_keyword in haystack:
        return True
    return semantic_similarity(normalized_keyword, field_text) >= KEYWORD_MATCH_THRESHOLD


def keyword_field_triggers(page: Any, keyword_set: set[str]) -> dict[str, list[str]]:
    field_texts = {
        "title": str(page.title or ""),
        "description": str(page.description or ""),
        "url_path": str(page.url_path or ""),
        "body": str(getattr(page, "body_text", "") or "")[:5000],
    }
    trigger_map: dict[str, list[str]] = {}

    for keyword in sorted(keyword_set):
        matched_fields = [
            field_name
            for field_name, field_text in field_texts.items()
            if keyword_hits_field(keyword, field_text)
        ]
        # Combined fields may match even when no single field clears threshold.
        if not matched_fields:
            matched_fields = ["combined_text_only"]
        trigger_map[keyword] = matched_fields

    return trigger_map


def format_keyword_list(keywords: set[str]) -> str:
    if not keywords:
        return "_none_"
    return ", ".join(f"`{item}`" for item in sorted(keywords))


def format_cannibalization_diagnostics(
    dataset: dict[str, Any],
    cannibalization: pd.DataFrame,
    *,
    limit: int = 10,
    url_filters: list[str] | None = None,
    include_field_contributions: bool = False,
) -> str:
    if cannibalization.empty:
        return "# Cannibalization Diagnosis\n\n_No cannibalization rows found._"

    frame = cannibalization.copy()
    filters = [item.strip() for item in (url_filters or []) if item and item.strip()]
    if filters:
        mask = frame.apply(
            lambda row: any(token in str(row["page_a"]) or token in str(row["page_b"]) for token in filters),
            axis=1,
        )
        frame = frame[mask]
        if frame.empty:
            return (
                "# Cannibalization Diagnosis\n\n"
                f"_No rows matched diagnose-url filters: {', '.join(filters)}._"
            )

    frame.sort_values(["score", "keyword_overlap", "title_similarity"], ascending=False, inplace=True)
    scoped = frame.head(max(1, int(limit)))

    lines: list[str] = [
        "# Cannibalization Diagnosis",
        "",
        f"- Diagnosed pairs: {len(scoped)} (from {len(frame)} filtered rows; {len(cannibalization)} total rows)",
        "",
    ]

    for idx, row in enumerate(scoped.to_dict(orient="records"), start=1):
        page_a_url = str(row["page_a"])
        page_b_url = str(row["page_b"])
        page_a = dataset["url_to_page"].get(page_a_url)
        page_b = dataset["url_to_page"].get(page_b_url)

        if page_a is None or page_b is None:
            lines.extend(
                [
                    f"## Pair {idx}",
                    f"- page_a: `{page_a_url}`",
                    f"- page_b: `{page_b_url}`",
                    "- diagnosis: missing page metadata in dataset",
                    "",
                ]
            )
            continue

        a_keywords = normalized_keyword_set(page_a.matched_keywords)
        b_keywords = normalized_keyword_set(page_b.matched_keywords)
        shared = sorted(a_keywords & b_keywords)
        only_a = a_keywords - b_keywords
        only_b = b_keywords - a_keywords

        trigger_a = keyword_field_triggers(page_a, a_keywords)
        trigger_b = keyword_field_triggers(page_b, b_keywords)

        lines.extend(
            [
                f"## Pair {idx}: `{page_a_url}` <-> `{page_b_url}`",
                (
                    f"- risk: `{row['risk']}` | score: `{row['score']}` | "
                    f"title_similarity: `{row['title_similarity']}` | keyword_overlap: `{row['keyword_overlap']}`"
                ),
                f"- page_a keywords ({len(a_keywords)}): {format_keyword_list(a_keywords)}",
                f"- page_b keywords ({len(b_keywords)}): {format_keyword_list(b_keywords)}",
                f"- shared keywords ({len(shared)}): {format_keyword_list(set(shared))}",
                f"- page_a-only keywords ({len(only_a)}): {format_keyword_list(only_a)}",
                f"- page_b-only keywords ({len(only_b)}): {format_keyword_list(only_b)}",
                "",
            ]
        )

        if include_field_contributions:
            lines.extend(
                [
                    "| field | raw_similarity | weighted_contribution |",
                    "| --- | --- | --- |",
                    f"| `title` | `{row.get('semantic_title_raw', 0.0)}` | `{row.get('semantic_title_weighted', 0.0)}` |",
                    f"| `description` | `{row.get('semantic_description_raw', 0.0)}` | `{row.get('semantic_description_weighted', 0.0)}` |",
                    f"| `url_path` | `{row.get('semantic_url_raw', 0.0)}` | `{row.get('semantic_url_weighted', 0.0)}` |",
                    f"| `body` | `{row.get('semantic_body_raw', 0.0)}` | `{row.get('semantic_body_weighted', 0.0)}` |",
                    "",
                ]
            )

        if shared:
            lines.extend(
                [
                    "| shared_keyword | page_a_fields | page_b_fields |",
                    "| --- | --- | --- |",
                ]
            )
            for keyword in shared:
                a_fields = ", ".join(trigger_a.get(keyword, ["combined_text_only"]))
                b_fields = ", ".join(trigger_b.get(keyword, ["combined_text_only"]))
                lines.append(f"| `{keyword}` | `{a_fields}` | `{b_fields}` |")
            lines.append("")

    return "\n".join(lines)


def is_generic_anchor(anchor_text: str) -> bool:
    normalized = normalize_topic(anchor_text)
    if not normalized:
        return True
    return normalized in GENERIC_ANCHOR_TEXT


def semantic_text_for_page(page: Any) -> str:
    fields = semantic_fields_for_page(page)
    entity_names = " ".join(item.get("name", "") for item in getattr(page, "entities", []) if item.get("name"))
    return " ".join(
        [
            fields.get("title", ""),
            fields.get("description", ""),
            fields.get("url_path", ""),
            fields.get("body", ""),
            " ".join(getattr(page, "matched_keywords", [])),
            " ".join(getattr(page, "matched_clusters", [])),
            entity_names,
        ]
    )


def weighted_semantic_similarity_for_page(
    query_text: str,
    page: Any,
    *,
    semantic_weights: dict[str, float] | None = None,
) -> float:
    fields = semantic_fields_for_page(page)
    score, _, _ = weighted_query_similarity(
        query_text,
        fields,
        weights=semantic_weights or DEFAULT_SEMANTIC_WEIGHTS,
    )
    return float(score)


def suggest_anchor_text(source_page: Any, target_page: Any, current_anchor: str) -> str:
    if target_page.page_type == "compare":
        competitor = str(getattr(target_page, "competitor", "") or "").strip()
        if not competitor:
            match = re.search(r"/compare/([^/\s?#]+)", str(target_page.url_path))
            if match:
                competitor = match.group(1).replace("-", " ").replace(".", "").strip().title()
        if competitor:
            return f"{competitor} vs Site"
        return "Site app comparison"

    if target_page.matched_keywords:
        candidate = target_page.matched_keywords[0]
        if len(candidate.split()) >= 2:
            return candidate

    for entity in target_page.entities:
        entity_name = str(entity.get("name", "")).strip()
        if entity_name and normalize_topic(entity_name) != normalize_topic(current_anchor):
            return f"{entity_name} guide"

    cleaned_title = re.sub(r"\s+", " ", str(target_page.title or "")).strip()
    if cleaned_title:
        words = cleaned_title.split()
        clipped = " ".join(words[:8])
        if normalize_topic(clipped) != normalize_topic(current_anchor):
            return clipped

    return f"{source_page.page_type} to {target_page.page_type} guide"


def analyze_anchor_relevance(
    dataset: dict[str, Any],
    metrics: pd.DataFrame,
    *,
    semantic_weights: dict[str, float] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    rows: list[dict[str, Any]] = []
    entity_context = build_entity_context(dataset)

    for anchor_row in dataset.get("internal_anchor_rows", []):
        source_url = str(anchor_row.get("source_url", ""))
        target_url = str(anchor_row.get("target_url", ""))
        source_page = dataset["url_to_page"].get(source_url)
        target_page = dataset["url_to_page"].get(target_url)
        if source_page is None or target_page is None:
            continue

        anchor_text = str(anchor_row.get("anchor_text", "")).strip()
        normalized_anchor = normalize_topic(anchor_text)

        relevance_score = weighted_semantic_similarity_for_page(
            anchor_text,
            target_page,
            semantic_weights=semantic_weights,
        )
        token_count = len([item for item in normalized_anchor.split() if item])
        descriptiveness = min(1.0, token_count / 5.0)
        generic = is_generic_anchor(anchor_text)
        if generic:
            descriptiveness *= 0.35

        anchor_quality = round(0.75 * relevance_score + 0.25 * descriptiveness, 4)
        weak_anchor = generic or anchor_quality < 0.52

        source_keywords = {normalize_topic(item) for item in source_page.matched_keywords}
        target_keywords = {normalize_topic(item) for item in target_page.matched_keywords}
        source_entities = scored_entity_terms_for_page(source_page, entity_context)
        target_entities = scored_entity_terms_for_page(target_page, entity_context)

        shared_keywords = sorted((source_keywords & target_keywords) - {""})
        shared_entities = sorted((source_entities & target_entities) - {""})

        rows.append(
            {
                "source_url": source_url,
                "target_url": target_url,
                "anchor_text": anchor_text,
                "source_type": str(anchor_row.get("source_type", "")),
                "anchor_quality_score": anchor_quality,
                "semantic_relevance_score": round(relevance_score, 4),
                "descriptiveness_score": round(descriptiveness, 4),
                "is_generic": generic,
                "is_weak_anchor": weak_anchor,
                "suggested_anchor": suggest_anchor_text(source_page, target_page, anchor_text) if weak_anchor else "",
                "shared_keywords": " | ".join(shared_keywords[:6]),
                "shared_entities": " | ".join(shared_entities[:6]),
                "target_title": target_page.title,
                "target_intent": classify_intent(target_page.page_type, target_page.title, target_page.url_path),
            }
        )

    if rows:
        anchor_df = pd.DataFrame(rows).sort_values(
            ["is_weak_anchor", "anchor_quality_score"],
            ascending=[False, True],
        )
    else:
        anchor_df = pd.DataFrame(
            columns=[
                "source_url",
                "target_url",
                "anchor_text",
                "source_type",
                "anchor_quality_score",
                "semantic_relevance_score",
                "descriptiveness_score",
                "is_generic",
                "is_weak_anchor",
                "suggested_anchor",
                "shared_keywords",
                "shared_entities",
                "target_title",
                "target_intent",
            ]
        )

    pagerank_map = {
        row["url_path"]: float(row["pagerank"])
        for row in metrics.to_dict(orient="records")
    }

    cluster_to_pages: dict[str, list[Any]] = {}
    for page in dataset["pages"]:
        for cluster_name in page.matched_clusters:
            cluster_to_pages.setdefault(cluster_name, []).append(page)

    hub_rows: list[dict[str, Any]] = []
    for cluster_name, pages in cluster_to_pages.items():
        deduped = {page.url_path: page for page in pages}
        page_list = list(deduped.values())
        if len(page_list) < 3:
            continue

        hub_page = max(page_list, key=lambda item: pagerank_map.get(item.url_path, 0.0))
        hub_keywords = {normalize_topic(item) for item in hub_page.matched_keywords}
        hub_entities = scored_entity_terms_for_page(hub_page, entity_context)

        for page in page_list:
            if page.url_path == hub_page.url_path:
                continue
            if hub_page.url_path in set(page.links):
                continue

            page_keywords = {normalize_topic(item) for item in page.matched_keywords}
            page_entities = scored_entity_terms_for_page(page, entity_context)
            shared_keywords = sorted((page_keywords & hub_keywords) - {""})
            shared_entities = sorted((page_entities & hub_entities) - {""})
            if not shared_keywords and not shared_entities:
                continue

            priority = "high" if len(shared_keywords) + len(shared_entities) >= 2 else "medium"
            recommended_anchor = shared_keywords[0] if shared_keywords else hub_page.title.split(" | ")[0]

            hub_rows.append(
                {
                    "cluster": cluster_name,
                    "source_url": page.url_path,
                    "hub_url": hub_page.url_path,
                    "hub_title": hub_page.title,
                    "shared_keywords": " | ".join(shared_keywords[:4]),
                    "shared_entities": " | ".join(shared_entities[:4]),
                    "priority": priority,
                    "recommended_anchor": recommended_anchor,
                    "evidence": (
                        f"pagerank_hub={pagerank_map.get(hub_page.url_path, 0.0):.6f}; "
                        f"shared_keywords={len(shared_keywords)}; shared_entities={len(shared_entities)}"
                    ),
                }
            )

    if hub_rows:
        hub_df = pd.DataFrame(hub_rows).sort_values(
            ["priority", "cluster", "source_url"],
            ascending=[True, True, True],
        )
    else:
        hub_df = pd.DataFrame(
            columns=[
                "cluster",
                "source_url",
                "hub_url",
                "hub_title",
                "shared_keywords",
                "shared_entities",
                "priority",
                "recommended_anchor",
                "evidence",
            ]
        )

    return anchor_df, hub_df


def detect_canonical_conflicts(
    dataset: dict[str, Any],
    cannibalization: pd.DataFrame,
    metrics: pd.DataFrame,
) -> pd.DataFrame:
    if cannibalization.empty:
        return pd.DataFrame(
            columns=[
                "page_a",
                "page_b",
                "intent_a",
                "intent_b",
                "semantic_overlap",
                "title_similarity",
                "keyword_overlap",
                "entity_overlap",
                "severity",
                "severity_score",
                "suggested_action",
                "canonical_target",
                "rationale",
            ]
        )

    authority_map = {
        row["url_path"]: float(row["pagerank"])
        for row in metrics.to_dict(orient="records")
    }

    rows: list[dict[str, Any]] = []
    for item in cannibalization.to_dict(orient="records"):
        page_a = str(item["page_a"])
        page_b = str(item["page_b"])
        title_similarity = float(item.get("title_similarity", 0.0))
        keyword_overlap = float(item.get("keyword_overlap", 0.0))
        entity_overlap = float(item.get("entity_overlap", 0.0))
        pair_semantic_similarity = float(item.get("semantic_similarity", 0.0))
        semantic_overlap = round(
            0.55 * pair_semantic_similarity
            + 0.2 * keyword_overlap
            + 0.15 * entity_overlap
            + 0.1 * title_similarity,
            4,
        )
        if semantic_overlap < 0.5 and pair_semantic_similarity < 0.64:
            continue

        intent_a = str(item.get("intent_a", ""))
        intent_b = str(item.get("intent_b", ""))
        same_intent = intent_a == intent_b
        is_compare_a = "/compare/" in page_a
        is_compare_b = "/compare/" in page_b
        both_compare = is_compare_a and is_compare_b
        involves_compare = is_compare_a or is_compare_b
        authority_a = authority_map.get(page_a, 0.0)
        authority_b = authority_map.get(page_b, 0.0)

        if authority_a >= authority_b:
            canonical_target = page_a
            weaker = page_b
            stronger_score = authority_a
            weaker_score = authority_b
        else:
            canonical_target = page_b
            weaker = page_a
            stronger_score = authority_b
            weaker_score = authority_a

        overlap_high = semantic_overlap >= 0.82 and pair_semantic_similarity >= 0.8
        overlap_medium = (
            semantic_overlap >= 0.68
            and same_intent
            and pair_semantic_similarity >= 0.7
            and keyword_overlap >= 0.32
        )
        authority_ratio = (weaker_score / stronger_score) if stronger_score > 0 else 0.0

        if both_compare and not same_intent:
            suggested_action = "keep separate + retarget"
            rationale = "Different competitor comparison pages target distinct branded intent."
        elif involves_compare and not same_intent:
            suggested_action = "keep separate + retarget"
            rationale = "Cross-template compare overlap is expected; keep pages separate and sharpen positioning."
        elif overlap_high and authority_ratio <= 0.62:
            suggested_action = "redirect"
            rationale = (
                f"High semantic duplication with weaker authority page ({weaker}) likely splitting signals."
            )
        elif overlap_high:
            suggested_action = "merge"
            rationale = "Near-duplicate pair with comparable authority; consolidate best sections into one URL."
        elif overlap_medium:
            suggested_action = "canonicalize"
            rationale = "Same-intent overlap is material; use canonical targeting to consolidate indexing signals."
        else:
            suggested_action = "keep separate + retarget"
            rationale = "Partial overlap only; keep both URLs but sharpen intent and entity focus."

        severity_score = round(
            min(
                100.0,
                semantic_overlap * 70
                + pair_semantic_similarity * 15
                + (15 if same_intent else 0),
            ),
            2,
        )
        if severity_score >= 78:
            severity = "high"
        elif severity_score >= 60:
            severity = "medium"
        else:
            severity = "low"

        shared_keywords = str(item.get("shared_keywords", "")).strip() or "none"
        shared_entities = str(item.get("shared_entities", "")).strip() or "none"

        rows.append(
            {
                "page_a": page_a,
                "page_b": page_b,
                "intent_a": intent_a,
                "intent_b": intent_b,
                "semantic_overlap": semantic_overlap,
                "title_similarity": title_similarity,
                "keyword_overlap": keyword_overlap,
                "entity_overlap": entity_overlap,
                "severity": severity,
                "severity_score": severity_score,
                "suggested_action": suggested_action,
                "canonical_target": canonical_target,
                "rationale": (
                    f"{rationale} Shared keywords: {shared_keywords}. Shared entities: {shared_entities}."
                ),
            }
        )

    if not rows:
        return pd.DataFrame(
            columns=[
                "page_a",
                "page_b",
                "intent_a",
                "intent_b",
                "semantic_overlap",
                "title_similarity",
                "keyword_overlap",
                "entity_overlap",
                "severity",
                "severity_score",
                "suggested_action",
                "canonical_target",
                "rationale",
            ]
        )

    return pd.DataFrame(rows).sort_values(
        ["severity_score", "semantic_overlap", "title_similarity"],
        ascending=[False, False, False],
    )


def fetch_serp_snapshot_via_jina(
    query: str,
    *,
    limit: int = 6,
    timeout_seconds: int = 18,
) -> tuple[list[dict[str, str]], str]:
    encoded = quote_plus(query)
    google_url = f"http://www.google.com/search?q={encoded}&hl=en&gl=us&num=10&pws=0"
    jina_url = f"https://r.jina.ai/{google_url}"
    req = Request(jina_url, headers={"User-Agent": "site-seo-graph/2.0"})

    try:
        raw = urlopen(req, timeout=max(4, timeout_seconds)).read().decode("utf-8", errors="ignore")
    except Exception as exc:
        return [], str(exc)

    pattern = re.compile(r"^\[###\s+(.+?)\]\((https?://[^)\s]+)\)\s*$", re.MULTILINE)
    matches = pattern.findall(raw)
    rows: list[dict[str, str]] = []
    for title, href in matches[: max(1, int(limit))]:
        parsed = urlparse(href)
        domain = parsed.netloc.lower().replace("www.", "")
        rows.append(
            {
                "title": re.sub(r"\s+", " ", title).strip(),
                "url": href,
                "domain": domain,
            }
        )
    return rows, ""


def select_serp_queries(dataset: dict[str, Any], query_limit: int) -> list[dict[str, Any]]:
    ordered = sorted(
        dataset["keywords"],
        key=lambda item: (item.volume or 0, len(item.term)),
        reverse=True,
    )

    selected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in ordered:
        normalized = normalize_topic(entry.term)
        if not normalized or normalized in seen:
            continue
        if len(normalized.split()) < 2:
            continue
        seen.add(normalized)
        selected.append({"query": entry.term, "volume": entry.volume or 0})
        if len(selected) >= max(1, query_limit):
            break

    if len(selected) < max(1, query_limit):
        for cluster_name in sorted(dataset["clusters"].keys()):
            normalized = normalize_topic(cluster_name)
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            selected.append({"query": cluster_name, "volume": 0})
            if len(selected) >= max(1, query_limit):
                break

    return selected[: max(1, query_limit)]


def text_contains_semantic_term(term: str, text: str) -> bool:
    normalized_term = normalize_topic(term)
    normalized_text = normalize_topic(text)
    if not normalized_term or not normalized_text:
        return False
    if normalized_term in normalized_text:
        return True
    return semantic_similarity(term, text) >= TOPIC_MATCH_THRESHOLD


def build_serp_semantic_gap_heatmap(
    dataset: dict[str, Any],
    *,
    serp_query_limit: int = 8,
    serp_result_limit: int = 6,
    serp_timeout_seconds: int = 18,
    allow_live_serp_fetch: bool = True,
    semantic_weights: dict[str, float] | None = None,
) -> pd.DataFrame:
    query_rows = select_serp_queries(dataset, serp_query_limit)
    compare_pages = [page for page in dataset["pages"] if page.page_type == "compare"]
    entity_context = build_entity_context(dataset)
    results: list[dict[str, Any]] = []

    for query_row in query_rows:
        query = str(query_row["query"])
        query_norm = normalize_topic(query)
        query_volume = int(query_row.get("volume") or 0)

        site_pages = [
            page
            for page in dataset["pages"]
            if (
                query_norm in normalize_topic(f"{page.title} {page.description}")
                or best_semantic_similarity(query, list(page.matched_keywords)) >= 0.5
                or weighted_semantic_similarity_for_page(
                    query,
                    page,
                    semantic_weights=semantic_weights,
                ) >= 0.44
            )
        ]
        if not site_pages:
            scored_pages = sorted(
                dataset["pages"],
                key=lambda page: weighted_semantic_similarity_for_page(
                    query,
                    page,
                    semantic_weights=semantic_weights,
                ),
                reverse=True,
            )
            site_pages = scored_pages[: max(3, min(12, len(scored_pages)))]

        serp_rows: list[dict[str, str]] = []
        fetch_error = ""
        source = "local-compare-fallback"
        if allow_live_serp_fetch:
            serp_rows, fetch_error = fetch_serp_snapshot_via_jina(
                query,
                limit=serp_result_limit,
                timeout_seconds=serp_timeout_seconds,
            )
            if serp_rows:
                source = "jina-serp"

        competitor_docs: list[dict[str, str]] = []
        if serp_rows:
            competitor_docs = [
                item
                for item in serp_rows
                if build.SITE_DOMAIN != str(item.get("domain", ""))
            ]
        if not competitor_docs:
            competitor_docs = [
                {
                    "title": page.title,
                    "description": page.description,
                    "url": page.url_path,
                    "domain": normalize_topic(page.competitor or page.slug).replace(" ", "-"),
                }
                for page in compare_pages
            ][: max(1, serp_result_limit)]

        def is_valid_topic_term(term: str) -> bool:
            normalized = normalize_topic(term)
            if not normalized:
                return False
            if " vs " in normalized and "site" in normalized:
                return False
            token_count = len([token for token in normalized.split() if token])
            if token_count < 2 or token_count > 6:
                return False
            return True

        topic_terms = {query}
        for page in site_pages:
            topic_terms.update(item for item in page.matched_keywords if item)
        topic_terms = {item for item in topic_terms if is_valid_topic_term(item)}

        site_entities: set[str] = set()
        for page in site_pages:
            site_entities.update(
                scored_entity_terms_for_page(page, entity_context, strong_only=True)
            )
        competitor_entities = set()
        for doc in competitor_docs:
            entities = extract_entities_for_page(
                title=doc.get("title", ""),
                description=doc.get("description", ""),
                url_path=doc.get("url", ""),
                competitor=doc.get("domain", ""),
            )
            candidate_terms = normalized_entities_from_mentions(entities, strong_only=True)
            for term in candidate_terms:
                if is_non_discriminative_entity(term, entity_context):
                    continue
                if " vs " in term:
                    continue
                competitor_entities.add(term)
        brand_terms = {

            *{
                normalize_topic(page.competitor)
                for page in compare_pages
                if getattr(page, "competitor", "")
            },
        }
        entity_terms = {
            item
            for item in (site_entities | competitor_entities)
            if (
                item
                and item not in brand_terms
                and item not in GENERIC_ENTITY_TERMS
                and " vs " not in item
            )
        }

        def site_topic_score(term: str) -> float:
            hits = 0
            for page in site_pages:
                semantic_text = semantic_text_for_page(page)
                if text_contains_semantic_term(term, semantic_text):
                    hits += 1
            return hits / max(1, len(site_pages))

        def competitor_topic_score(term: str) -> float:
            hits = 0
            for doc in competitor_docs:
                combined = f"{doc.get('title', '')} {doc.get('description', '')} {doc.get('url', '')}"
                if text_contains_semantic_term(term, combined):
                    hits += 1
            return hits / max(1, len(competitor_docs))

        term_rows: list[dict[str, Any]] = []
        for term in sorted(topic_terms):
            site_score = round(site_topic_score(term), 4)
            competitor_score = round(competitor_topic_score(term), 4)
            gap_score = round(competitor_score - site_score, 4)
            if gap_score <= 0.08:
                continue
            term_rows.append(
                {
                    "query": query,
                    "query_volume": query_volume,
                    "dimension": "topic",
                    "term": term,
                    "site_coverage": site_score,
                    "competitor_coverage": competitor_score,
                    "gap_score": gap_score,
                }
            )

        for term in sorted(entity_terms):
            site_score = round(
                sum(
                    1
                    for page in site_pages
                    if text_contains_semantic_term(
                        term,
                        " ".join(entity.get("name", "") for entity in page.entities),
                    )
                )
                / max(1, len(site_pages)),
                4,
            )
            competitor_score = round(competitor_topic_score(term), 4)
            gap_score = round(competitor_score - site_score, 4)
            if gap_score <= 0.08:
                continue
            term_rows.append(
                {
                    "query": query,
                    "query_volume": query_volume,
                    "dimension": "entity",
                    "term": term,
                    "site_coverage": site_score,
                    "competitor_coverage": competitor_score,
                    "gap_score": gap_score,
                }
            )

        term_rows.sort(key=lambda row: row["gap_score"], reverse=True)
        for row in term_rows[:14]:
            if row["gap_score"] >= 0.5 and query_volume >= 500:
                priority = "high"
            elif row["gap_score"] >= 0.3:
                priority = "medium"
            else:
                priority = "low"

            confidence = min(
                0.95,
                (0.28 if source == "jina-serp" else 0.18)
                + 0.4 * (len(competitor_docs) / max(1, serp_result_limit))
                + (0.16 if source == "jina-serp" else 0.04),
            )
            impact_note = (
                f"Volume≈{query_volume}; competitor coverage exceeds Site by {row['gap_score']:.2f}."
            )
            missing_section = (
                f"Add a '{row['term']}' subsection with practical drills and explicit internal links."
                if row["dimension"] == "topic"
                else f"Add entity-specific comparison coverage for '{row['term']}' with evidence."
            )
            sample_competitors = " | ".join(
                f"{doc.get('domain', '')}:{doc.get('title', '')[:70]}".strip(":")
                for doc in competitor_docs[:3]
            )
            sample_site = " | ".join(page.url_path for page in site_pages[:3])

            results.append(
                {
                    **row,
                    "priority": priority,
                    "confidence": round(confidence, 4),
                    "impact_note": impact_note,
                    "missing_section": missing_section,
                    "source": source,
                    "fetch_error": fetch_error,
                    "competitor_evidence": sample_competitors,
                    "site_evidence": sample_site,
                }
            )

    if not results:
        return pd.DataFrame(
            columns=[
                "query",
                "query_volume",
                "dimension",
                "term",
                "site_coverage",
                "competitor_coverage",
                "gap_score",
                "priority",
                "confidence",
                "impact_note",
                "missing_section",
                "source",
                "fetch_error",
                "competitor_evidence",
                "site_evidence",
            ]
        )

    return pd.DataFrame(results).sort_values(
        ["priority", "gap_score", "query_volume"],
        ascending=[True, False, False],
    )


def normalize_expansion_term(term: str) -> str:
    return normalize_topic(term)


def parse_volume(value: Any) -> int:
    digits = re.sub(r"[^\d]", "", str(value or ""))
    if not digits:
        return 0
    return int(digits)


def parse_float(value: Any) -> float:
    try:
        return float(str(value or "").strip())
    except (TypeError, ValueError):
        return 0.0


def load_dataforseo_client(repo_root: Path) -> tuple[Any | None, str]:
    repo_root_text = str(Path(__file__).resolve().parents[2] / "seo-machine/data_sources/modules")
    if repo_root_text not in sys.path:
        sys.path.insert(0, repo_root_text)

    try:
        dotenv = importlib.import_module("dotenv")
        load_dotenv = getattr(dotenv, "load_dotenv", None)
        if callable(load_dotenv):
            for env_path in (
                repo_root / ".env",
                repo_root / ".env.local",
                repo_root / "config" / ".env",
            ):
                if env_path.exists():
                    load_dotenv(env_path)
    except Exception:
        pass

    try:
        module = importlib.import_module("dataforseo_audit")
        client_cls = getattr(module, "DataForSEO")
        client = client_cls(repo_root=repo_root, allow_paid=True, budget_usd=RUN_BUDGET_USD,
                            max_requests=RUN_MAX_REQUESTS, pricing_as_of=RUN_PRICING_DATE,
                            pricing_estimates={"serp_live_advanced": RUN_SERP_UNIT_PRICE} if RUN_SERP_UNIT_PRICE is not None else {})
        if not client.paid_enabled:
            raise RuntimeError("DataForSEO setup blocked: credentials and DATAFORSEO_PAID_ENABLED=true are required")
        return client, ""
    except Exception as err:
        return None, str(err)


def classify_dataforseo_status(error: str) -> str:
    lowered = error.lower()
    if "credential" in lowered:
        return "missing_credentials"
    if "no module named" in lowered or "cannot import" in lowered:
        return "client_unavailable"
    return "error"


def build_dataforseo_enrichment(
    dataset: dict[str, Any],
    *,
    repo_root: Path,
    enabled: bool,
    query_limit: int,
    location_code: int,
    result_limit: int,
) -> pd.DataFrame:
    columns = [
        "query",
        "normalized_query",
        "local_volume",
        "search_volume",
        "cpc",
        "competition",
        "total_results",
        "feature_count",
        "features",
        "site_rank",
        "top_competitor_domains",
        "source",
        "status",
        "error",
    ]
    query_rows = select_serp_queries(dataset, max(1, int(query_limit)))
    if not query_rows:
        return pd.DataFrame(columns=columns)

    if not enabled:
        return pd.DataFrame(
            [
                {
                    "query": str(item["query"]),
                    "normalized_query": normalize_expansion_term(str(item["query"])),
                    "local_volume": int(item.get("volume") or 0),
                    "search_volume": 0,
                    "cpc": 0.0,
                    "competition": 0.0,
                    "total_results": 0,
                    "feature_count": 0,
                    "features": "",
                    "site_rank": 0,
                    "top_competitor_domains": "",
                    "source": "disabled",
                    "status": "disabled",
                    "error": "",
                }
                for item in query_rows
            ],
            columns=columns,
        )

    client, client_error = load_dataforseo_client(repo_root)
    if client is None:
        raise SystemExit(f"DataForSEO setup blocked: {client_error}")
    rows: list[dict[str, Any]] = []
    for item in query_rows:
        query = str(item["query"])
        local_volume = int(item.get("volume") or 0)
        row = {
            "query": query,
            "normalized_query": normalize_expansion_term(query),
            "local_volume": local_volume,
            "search_volume": 0,
            "cpc": 0.0,
            "competition": 0.0,
            "total_results": 0,
            "feature_count": 0,
            "features": "",
            "site_rank": 0,
            "top_competitor_domains": "",
            "source": "dataforseo",
            "status": "ok",
            "error": "",
        }
        try:
            response = client.get_serp_data(
                keyword=query,
                location_code=int(location_code),
                limit=max(1, int(result_limit)),
            )
            response_error = str(response.get("error", "") or response.get("errors") or "")
            source = str(response.get("source", "") or "dataforseo")
            organic_results = response.get("organic_results", []) or []
            competitor_domains: list[str] = []
            site_rank = 0
            for result in organic_results:
                domain = str(result.get("domain", "") or "").strip().lower()
                if not domain:
                    continue
                if build.SITE_DOMAIN == domain:
                    if not site_rank:
                        site_rank = int(result.get("position") or 0)
                    continue
                if domain not in competitor_domains:
                    competitor_domains.append(domain)

            row.update(
                {
                    "search_volume": int(response.get("search_volume") or 0),
                    "cpc": round(parse_float(response.get("cpc", 0.0)), 4),
                    "competition": round(parse_float(response.get("competition", 0.0)), 4),
                    "total_results": int(response.get("total_results") or 0),
                    "feature_count": len(response.get("features", []) or []),
                    "features": " | ".join(sorted(set(response.get("features", []) or [])))[:260],
                    "site_rank": site_rank,
                    "top_competitor_domains": " | ".join(competitor_domains[:5]),
                    "source": source,
                    "status": "error" if response_error else ("fallback" if source != "dataforseo" else "ok"),
                    "error": response_error,
                }
            )
        except Exception as err:
            row.update(
                {
                    "source": "dataforseo",
                    "status": classify_dataforseo_status(str(err)),
                    "error": str(err),
                }
            )
        rows.append(row)

    frame = pd.DataFrame(rows, columns=columns)
    frame.sort_values(
        ["status", "search_volume", "local_volume", "query"],
        ascending=[True, False, False, True],
        inplace=True,
    )
    frame.reset_index(drop=True, inplace=True)
    return frame


def build_opportunity_queue(
    *,
    serp_gap: pd.DataFrame,
    dataforseo_enrichment: pd.DataFrame | None = None,
) -> pd.DataFrame:
    columns = [
        "query",
        "term",
        "dimension",
        "priority",
        "opportunity_score",
        "gap_score",
        "confidence",
        "query_volume",
        "dfs_search_volume",
        "dfs_cpc",
        "dfs_competition",
        "dfs_status",
        "recommended_action",
        "evidence",
    ]
    if serp_gap.empty:
        return pd.DataFrame(columns=columns)

    enrichment_map: dict[str, dict[str, Any]] = {}
    if dataforseo_enrichment is not None and not dataforseo_enrichment.empty:
        for row in dataforseo_enrichment.to_dict(orient="records"):
            enrichment_map[str(row.get("normalized_query", "")).strip()] = dict(row)

    results: list[dict[str, Any]] = []
    for row in serp_gap.to_dict(orient="records"):
        query = str(row.get("query", "")).strip()
        normalized_query = normalize_expansion_term(query)
        enrichment = enrichment_map.get(normalized_query, {})

        local_volume = parse_volume(row.get("query_volume", 0))
        dfs_volume = parse_volume(enrichment.get("search_volume", 0))
        effective_volume = max(local_volume, dfs_volume)
        dfs_cpc = parse_float(enrichment.get("cpc", 0.0))
        dfs_competition = min(1.0, max(0.0, parse_float(enrichment.get("competition", 0.0))))
        gap_score = max(0.0, min(1.0, parse_float(row.get("gap_score", 0.0))))
        confidence = max(0.0, min(1.0, parse_float(row.get("confidence", 0.0))))
        upside_score = min(1.0, math.log10(effective_volume + 1) / 4.0) if effective_volume > 0 else 0.0
        monetization_score = min(1.0, dfs_cpc / 10.0) if dfs_cpc > 0 else 0.0
        headroom_score = 1.0 - dfs_competition if dfs_competition > 0 else 0.5
        opportunity_score = min(
            0.99,
            0.42 * gap_score
            + 0.24 * upside_score
            + 0.16 * headroom_score
            + 0.08 * monetization_score
            + 0.10 * confidence,
        )

        term = str(row.get("term", "")).strip()
        dimension = str(row.get("dimension", "")).strip()
        if dimension == "topic":
            recommended_action = f"Expand {query} with a '{term}' subsection and internal links."
        else:
            recommended_action = f"Add entity evidence for '{term}' in the {query} coverage cluster."

        evidence_parts = [
            f"gap={gap_score:.2f}",
            f"confidence={confidence:.2f}",
            f"volume={effective_volume}",
        ]
        dfs_status = str(enrichment.get("status", "") or "not_requested")
        if dfs_status not in {"", "disabled", "not_requested"}:
            evidence_parts.append(f"dfs={dfs_status}")
        if dfs_cpc > 0:
            evidence_parts.append(f"cpc={dfs_cpc:.2f}")
        if dfs_competition > 0:
            evidence_parts.append(f"competition={dfs_competition:.2f}")

        results.append(
            {
                "query": query,
                "term": term,
                "dimension": dimension,
                "priority": str(row.get("priority", "")).strip(),
                "opportunity_score": round(opportunity_score, 4),
                "gap_score": round(gap_score, 4),
                "confidence": round(confidence, 4),
                "query_volume": effective_volume,
                "dfs_search_volume": dfs_volume,
                "dfs_cpc": round(dfs_cpc, 4),
                "dfs_competition": round(dfs_competition, 4),
                "dfs_status": dfs_status,
                "recommended_action": recommended_action,
                "evidence": "; ".join(evidence_parts),
            }
        )

    frame = pd.DataFrame(results, columns=columns)
    frame.sort_values(
        ["priority", "opportunity_score", "gap_score", "query_volume", "query", "term"],
        ascending=[True, False, False, False, True, True],
        inplace=True,
    )
    frame.reset_index(drop=True, inplace=True)
    return frame


def infer_candidate_intent(term: str) -> str:
    normalized = normalize_expansion_term(term)
    if not normalized:
        return "informational"
    if " vs " in normalized or "compare" in normalized:
        return "comparison"
    if any(token in normalized for token in ("app", "apps", "tool", "software", "price", "pricing", "review")):
        return "transactional"
    return "informational"


def intent_fit_score(candidate_intent: str, page_intent: str) -> float:
    if candidate_intent == page_intent:
        return 1.0
    if candidate_intent == "comparison" and page_intent.startswith("comparison"):
        return 0.92
    if candidate_intent == "informational" and page_intent in {"informational", "mixed"}:
        return 0.86
    if candidate_intent == "transactional" and page_intent in {"mixed", "comparison"}:
        return 0.76
    return 0.6


def is_noise_expansion_term(term: str, *, brand_terms: set[str]) -> bool:
    normalized = normalize_expansion_term(term)
    if not normalized:
        return True
    if normalized in brand_terms:
        return True
    if normalized in GENERIC_ENTITY_TERMS:
        return True
    if len(normalized.split()) < 2:
        return True
    if len(normalized.split()) > 7:
        return True
    if re.search(r"\d{3,}", normalized):
        return True
    if NOISY_ENTITY_TERM_RE.fullmatch(normalized):
        return True
    alpha_tokens = [token for token in normalized.split() if token.isalpha()]
    if len(alpha_tokens) < 2:
        return True
    return False


def extract_phrase_candidates(text: str, *, limit: int) -> list[str]:
    tokens = [token for token in EXPANSION_TOKEN_RE.findall(str(text or "").lower()) if token]
    if len(tokens) < 2:
        return []
    counter: Counter[str] = Counter()
    for n in (2, 3, 4):
        if len(tokens) < n:
            continue
        for idx in range(0, len(tokens) - n + 1):
            window = tokens[idx : idx + n]
            if window[0] in EXPANSION_STOPWORDS or window[-1] in EXPANSION_STOPWORDS:
                continue
            stop_count = sum(1 for token in window if token in EXPANSION_STOPWORDS)
            if stop_count > max(1, n - 2):
                continue
            phrase = " ".join(window)
            if len(phrase) < 8:
                continue
            counter[phrase] += 1
    ranked = sorted(counter.items(), key=lambda item: (-item[1], len(item[0]), item[0]))
    return [term for term, _ in ranked[: max(1, int(limit))]]


def load_optional_query_seed_rows(path: Path | None) -> list[dict[str, Any]]:
    if path is None:
        return []
    if not path.exists():
        raise FileNotFoundError(f"Expansion query CSV not found: {path}")

    frame = pd.read_csv(path)
    if frame.empty:
        return []
    columns = {column.lower().strip(): column for column in frame.columns}

    query_col = None
    for candidate in ("query", "keyword", "search term", "term"):
        for lower_name, original_name in columns.items():
            if candidate in lower_name:
                query_col = original_name
                break
        if query_col:
            break
    if query_col is None:
        query_col = frame.columns[0]

    volume_col = None
    for candidate in ("search volume", "volume", "impressions", "clicks", "monthly"):
        for lower_name, original_name in columns.items():
            if candidate in lower_name:
                volume_col = original_name
                break
        if volume_col:
            break

    rows: list[dict[str, Any]] = []
    for _, item in frame.iterrows():
        raw_term = str(item.get(query_col, "")).strip()
        normalized = normalize_expansion_term(raw_term)
        if not normalized:
            continue
        volume = parse_volume(item.get(volume_col, 0)) if volume_col else 0
        rows.append({"term": normalized, "volume": volume, "source": "query_csv"})
    return rows


def action_priority(action: str) -> int:
    order = {
        "add_to_target_keywords": 0,
        "test_internal_linking": 1,
        "monitor_existing_keyword": 2,
        "human_review": 3,
    }
    return order.get(action, 99)


def determine_recommended_action(
    *,
    confidence: float,
    semantic_score: float,
    normalized_term: str,
    existing_keywords: set[str],
) -> str:
    if normalized_term in existing_keywords:
        return "monitor_existing_keyword"
    if confidence >= 0.74 and semantic_score >= 0.62:
        return "add_to_target_keywords"
    if confidence >= 0.6:
        return "test_internal_linking"
    return "human_review"


def build_keyword_expansion_candidates(
    dataset: dict[str, Any],
    *,
    semantic_weights: dict[str, float] | None = None,
    serp_gap: pd.DataFrame | None = None,
    optional_query_rows: list[dict[str, Any]] | None = None,
    max_candidates_per_page: int = EXPANSION_DEFAULT_MAX_CANDIDATES_PER_PAGE,
    max_candidates_per_cluster: int = EXPANSION_DEFAULT_MAX_CANDIDATES_PER_CLUSTER,
    similarity_threshold: float = EXPANSION_DEFAULT_SIMILARITY_THRESHOLD,
    dedupe_threshold: float = EXPANSION_DEFAULT_DEDUPE_THRESHOLD,
) -> pd.DataFrame:
    resolved_weights = semantic_weights or dataset.get("semantic_weights") or DEFAULT_SEMANTIC_WEIGHTS
    max_per_page = max(1, int(max_candidates_per_page))
    max_per_cluster = max(1, int(max_candidates_per_cluster))
    semantic_threshold = float(similarity_threshold)
    merge_threshold = float(dedupe_threshold)

    existing_keywords = {normalize_expansion_term(entry.term) for entry in dataset["keywords"]}
    keyword_terms = [entry.term for entry in dataset["keywords"] if normalize_expansion_term(entry.term)]
    volume_map: dict[str, int] = {
        normalize_expansion_term(entry.term): int(entry.volume or 0)
        for entry in dataset["keywords"]
    }

    if serp_gap is not None and not serp_gap.empty:
        for row in serp_gap.to_dict(orient="records"):
            query_term = normalize_expansion_term(str(row.get("query", "")))
            term = normalize_expansion_term(str(row.get("term", "")))
            query_volume = parse_volume(row.get("query_volume", 0))
            if query_term:
                volume_map[query_term] = max(volume_map.get(query_term, 0), query_volume)
            if term:
                volume_map[term] = max(volume_map.get(term, 0), query_volume)

    for row in optional_query_rows or []:
        term = normalize_expansion_term(str(row.get("term", "")))
        if not term:
            continue
        volume_map[term] = max(volume_map.get(term, 0), int(row.get("volume", 0)))

    brand_terms = {

        *{
            normalize_expansion_term(getattr(page, "competitor", ""))
            for page in dataset["pages"]
            if getattr(page, "competitor", "")
        },
    }
    brand_terms = {item for item in brand_terms if item}

    raw_rows: list[dict[str, Any]] = []
    scorer = get_semantic_scorer()

    def best_known_keyword_similarity(term: str) -> float:
        if not keyword_terms:
            return 0.0
        return best_semantic_similarity(term, keyword_terms)

    for page in dataset["pages"]:
        page_intent = classify_intent(page.page_type, page.title, page.url_path)
        field_texts = semantic_fields_for_page(page)

        candidates: list[tuple[str, str, str]] = []
        candidates.extend((str(term), "page_keyword", str(term)) for term in page.matched_keywords)
        candidates.extend(
            (str(entity.get("name", "")), "entity", str(entity.get("name", "")))
            for entity in getattr(page, "entities", [])
            if entity.get("name")
        )
        candidates.extend(
            (term, "page_phrase", page.title)
            for term in extract_phrase_candidates(field_texts.get("title", ""), limit=max_per_page * 2)
        )
        candidates.extend(
            (term, "page_phrase", page.description)
            for term in extract_phrase_candidates(field_texts.get("description", ""), limit=max_per_page * 2)
        )
        candidates.extend(
            (term, "body_phrase", page.url_path)
            for term in extract_phrase_candidates(field_texts.get("body", ""), limit=max_per_page * 4)
        )

        if serp_gap is not None and not serp_gap.empty:
            for row in serp_gap.to_dict(orient="records"):
                term = str(row.get("term", "")).strip()
                query = str(row.get("query", "")).strip()
                if not term and not query:
                    continue
                merged = normalize_expansion_term(f"{query} {term}")
                if not merged:
                    continue
                page_score = weighted_semantic_similarity_for_page(
                    merged,
                    page,
                    semantic_weights=resolved_weights,
                )
                if page_score < semantic_threshold:
                    continue
                candidates.append((merged, "serp_gap", query or term))

        seen_terms: set[str] = set()
        page_rows: list[dict[str, Any]] = []
        for candidate_term, source, seed_term in candidates:
            normalized = normalize_expansion_term(candidate_term)
            if normalized in seen_terms:
                continue
            seen_terms.add(normalized)
            if is_noise_expansion_term(normalized, brand_terms=brand_terms):
                continue

            semantic_score, _, _ = weighted_query_similarity(
                normalized,
                field_texts,
                weights=resolved_weights,
                scorer=scorer,
            )
            if semantic_score < semantic_threshold:
                continue

            best_existing_similarity = best_known_keyword_similarity(normalized)
            distinctiveness = max(0.0, 1.0 - best_existing_similarity)
            candidate_intent = infer_candidate_intent(normalized)
            fit_score = intent_fit_score(candidate_intent, page_intent)
            volume = int(volume_map.get(normalized, 0))
            demand_score = min(1.0, math.log10(volume + 1) / 4.0) if volume > 0 else 0.0
            confidence = min(
                0.99,
                0.52 * float(semantic_score)
                + 0.22 * float(distinctiveness)
                + 0.16 * float(fit_score)
                + 0.10 * float(demand_score),
            )
            if confidence < EXPANSION_MIN_CONFIDENCE:
                continue
            action = determine_recommended_action(
                confidence=confidence,
                semantic_score=float(semantic_score),
                normalized_term=normalized,
                existing_keywords=existing_keywords,
            )

            page_rows.append(
                {
                    "candidate_term": normalized,
                    "source": source,
                    "seed_term": normalize_expansion_term(seed_term) or normalized,
                    "semantic_score": round(float(semantic_score), 4),
                    "intent": candidate_intent,
                    "volume": int(volume),
                    "confidence": round(float(confidence), 4),
                    "recommended_action": action,
                    "distinctiveness": round(float(distinctiveness), 4),
                    "linked_pages": page.url_path,
                    "linked_clusters": " | ".join(page.matched_clusters[:4]),
                    "_normalized_term": normalized,
                }
            )

        page_rows.sort(
            key=lambda row: (-row["confidence"], -row["semantic_score"], row["candidate_term"]),
        )
        raw_rows.extend(page_rows[:max_per_page])

    cluster_to_pages: dict[str, list[Any]] = {}
    for page in dataset["pages"]:
        for cluster_name in page.matched_clusters:
            cluster_to_pages.setdefault(cluster_name, []).append(page)

    for cluster_name, pages in cluster_to_pages.items():
        centroid = f"{cluster_name} " + " ".join(sorted(dataset["clusters"].get(cluster_name, set())))
        pool: set[str] = set()
        for page in pages:
            pool.update(extract_phrase_candidates(getattr(page, "body_text", ""), limit=max_per_cluster * 4))
            pool.update(normalize_expansion_term(term) for term in page.matched_keywords)
            pool.update(normalize_expansion_term(entity.get("name", "")) for entity in page.entities if entity.get("name"))

        cluster_rows: list[dict[str, Any]] = []
        for term in sorted(pool):
            normalized = normalize_expansion_term(term)
            if is_noise_expansion_term(normalized, brand_terms=brand_terms):
                continue
            semantic_score = semantic_similarity(normalized, centroid)
            if semantic_score < semantic_threshold:
                continue
            best_existing_similarity = best_known_keyword_similarity(normalized)
            distinctiveness = max(0.0, 1.0 - best_existing_similarity)
            volume = int(volume_map.get(normalized, 0))
            demand_score = min(1.0, math.log10(volume + 1) / 4.0) if volume > 0 else 0.0
            confidence = min(
                0.99,
                0.56 * float(semantic_score)
                + 0.28 * float(distinctiveness)
                + 0.16 * float(demand_score),
            )
            if confidence < EXPANSION_MIN_CONFIDENCE:
                continue
            action = determine_recommended_action(
                confidence=confidence,
                semantic_score=float(semantic_score),
                normalized_term=normalized,
                existing_keywords=existing_keywords,
            )
            cluster_rows.append(
                {
                    "candidate_term": normalized,
                    "source": "cluster_neighbor",
                    "seed_term": normalize_expansion_term(cluster_name),
                    "semantic_score": round(float(semantic_score), 4),
                    "intent": "informational",
                    "volume": int(volume),
                    "confidence": round(float(confidence), 4),
                    "recommended_action": action,
                    "distinctiveness": round(float(distinctiveness), 4),
                    "linked_pages": " | ".join(page.url_path for page in pages[:4]),
                    "linked_clusters": cluster_name,
                    "_normalized_term": normalized,
                }
            )
        cluster_rows.sort(
            key=lambda row: (-row["confidence"], -row["semantic_score"], row["candidate_term"]),
        )
        raw_rows.extend(cluster_rows[:max_per_cluster])

    for row in optional_query_rows or []:
        normalized = normalize_expansion_term(str(row.get("term", "")))
        if is_noise_expansion_term(normalized, brand_terms=brand_terms):
            continue
        best_page = None
        best_page_score = 0.0
        for page in dataset["pages"]:
            score = weighted_semantic_similarity_for_page(
                normalized,
                page,
                semantic_weights=resolved_weights,
            )
            if score > best_page_score:
                best_page = page
                best_page_score = score
        if best_page is None or best_page_score < semantic_threshold:
            continue
        best_existing_similarity = best_known_keyword_similarity(normalized)
        distinctiveness = max(0.0, 1.0 - best_existing_similarity)
        volume = int(row.get("volume", 0))
        demand_score = min(1.0, math.log10(volume + 1) / 4.0) if volume > 0 else 0.0
        confidence = min(
            0.99,
            0.54 * float(best_page_score)
            + 0.2 * float(distinctiveness)
            + 0.16 * float(intent_fit_score(infer_candidate_intent(normalized), "mixed"))
            + 0.1 * float(demand_score),
        )
        if confidence < EXPANSION_MIN_CONFIDENCE:
            continue
        action = determine_recommended_action(
            confidence=confidence,
            semantic_score=float(best_page_score),
            normalized_term=normalized,
            existing_keywords=existing_keywords,
        )
        raw_rows.append(
            {
                "candidate_term": normalized,
                "source": "query_csv",
                "seed_term": normalized,
                "semantic_score": round(float(best_page_score), 4),
                "intent": infer_candidate_intent(normalized),
                "volume": volume,
                "confidence": round(float(confidence), 4),
                "recommended_action": action,
                "distinctiveness": round(float(distinctiveness), 4),
                "linked_pages": best_page.url_path,
                "linked_clusters": " | ".join(best_page.matched_clusters[:4]),
                "_normalized_term": normalized,
            }
        )

    if not raw_rows:
        return pd.DataFrame(
            columns=[
                "candidate_term",
                "source",
                "seed_term",
                "semantic_score",
                "intent",
                "volume",
                "confidence",
                "recommended_action",
                "linked_pages",
                "linked_clusters",
                "distinctiveness",
            ]
        )

    deduped_rows: list[dict[str, Any]] = []
    for row in sorted(
        raw_rows,
        key=lambda item: (-item["confidence"], -item["semantic_score"], item["candidate_term"]),
    ):
        normalized = str(row["_normalized_term"])
        merged_into = None
        for existing in deduped_rows:
            existing_term = str(existing["_normalized_term"])
            if normalized == existing_term:
                merged_into = existing
                break
            if semantic_similarity(normalized, existing_term) >= merge_threshold:
                merged_into = existing
                break

        if merged_into is None:
            payload = dict(row)
            payload["_sources"] = {str(row["source"])}
            payload["_seed_terms"] = {str(row["seed_term"])}
            payload["_linked_pages"] = {
                item.strip() for item in str(row.get("linked_pages", "")).split("|") if item.strip()
            }
            payload["_linked_clusters"] = {
                item.strip() for item in str(row.get("linked_clusters", "")).split("|") if item.strip()
            }
            deduped_rows.append(payload)
            continue

        merged_into["_sources"].add(str(row["source"]))
        merged_into["_seed_terms"].add(str(row["seed_term"]))
        merged_into["_linked_pages"].update(
            item.strip() for item in str(row.get("linked_pages", "")).split("|") if item.strip()
        )
        merged_into["_linked_clusters"].update(
            item.strip() for item in str(row.get("linked_clusters", "")).split("|") if item.strip()
        )
        merged_into["semantic_score"] = round(
            max(float(merged_into["semantic_score"]), float(row["semantic_score"])),
            4,
        )
        merged_into["confidence"] = round(
            max(float(merged_into["confidence"]), float(row["confidence"])),
            4,
        )
        merged_into["volume"] = max(int(merged_into["volume"]), int(row["volume"]))
        merged_into["distinctiveness"] = round(
            max(float(merged_into["distinctiveness"]), float(row["distinctiveness"])),
            4,
        )
        if action_priority(str(row["recommended_action"])) < action_priority(str(merged_into["recommended_action"])):
            merged_into["recommended_action"] = row["recommended_action"]

    final_rows: list[dict[str, Any]] = []
    for row in deduped_rows:
        final_rows.append(
            {
                "candidate_term": str(row["_normalized_term"]),
                "source": " | ".join(sorted(row["_sources"])),
                "seed_term": " | ".join(sorted(row["_seed_terms"]))[:240],
                "semantic_score": float(row["semantic_score"]),
                "intent": str(row["intent"]),
                "volume": int(row["volume"]),
                "confidence": float(row["confidence"]),
                "recommended_action": str(row["recommended_action"]),
                "linked_pages": " | ".join(sorted(row["_linked_pages"]))[:260],
                "linked_clusters": " | ".join(sorted(row["_linked_clusters"]))[:260],
                "distinctiveness": float(row["distinctiveness"]),
            }
        )

    frame = pd.DataFrame(final_rows)
    frame.sort_values(
        ["confidence", "semantic_score", "distinctiveness", "candidate_term"],
        ascending=[False, False, False, True],
        inplace=True,
    )
    frame.reset_index(drop=True, inplace=True)
    return frame


def prioritize_topics(
    dataset: dict[str, Any],
    coverage: pd.DataFrame,
    metrics: pd.DataFrame,
) -> list[dict[str, Any]]:
    checked_queue_topics = {
        normalize_topic(item["title"])
        for item in dataset["topics_queue"]
        if item.get("checked")
    }
    used_topics = set(dataset["topics_used"]) | checked_queue_topics

    queue_candidates = [
        item
        for item in dataset["topics_queue"]
        if not item.get("checked") and normalize_topic(item["title"]) not in used_topics
    ]

    underserved_clusters = coverage.sort_values(["total_pages", "cluster"], ascending=[True, True])["cluster"].tolist()
    cluster_priority = {cluster: max(0, 6 - idx) for idx, cluster in enumerate(underserved_clusters[:6])}

    orphan_terms = " ".join(
        metrics.sort_values(["total_degree", "pagerank"], ascending=[True, False])
        .head(8)["title"]
        .str.lower()
        .tolist()
    )

    keyword_terms = [entry.term.lower() for entry in dataset["keywords"]]

    scored: list[dict[str, Any]] = []
    for candidate in queue_candidates:
        topic = candidate["title"]
        due_date = str(candidate.get("due_date") or "")
        keyword_score = 0.0
        matched_keyword = ""

        for term in keyword_terms:
            score = semantic_similarity(term, topic)
            if score > keyword_score:
                keyword_score = score
                matched_keyword = term

        cluster_score = 0
        matched_cluster = ""
        for cluster_name, weight in cluster_priority.items():
            score = semantic_similarity(cluster_name, topic)
            if score >= 0.5:
                cluster_score = max(cluster_score, weight)
                matched_cluster = cluster_name

        gap_score = semantic_similarity(orphan_terms, topic)
        final_score = keyword_score + cluster_score * 0.2 + gap_score

        reasons = []
        if matched_cluster:
            reasons.append(f"under-covered cluster: {matched_cluster}")
        if matched_keyword:
            reasons.append(f"keyword match: {matched_keyword}")
        if not reasons:
            reasons.append("queue freshness and topical diversity")

        scored.append(
            {
                "topic": topic,
                "due_date": due_date,
                "score": round(final_score, 4),
                "reason": "; ".join(reasons),
            }
        )

    for item in scored:
        item["due_sort"] = item["due_date"] or "9999-12-31"
    scored.sort(key=lambda item: (-item["score"], item["due_sort"], item["topic"]))
    for item in scored:
        item.pop("due_sort", None)
    return scored[:10]


def markdown_table(df: pd.DataFrame, columns: list[str], limit: int = 20) -> str:
    if df.empty:
        return "_None found._"

    subset = df[columns].head(limit).copy()
    header = "| " + " | ".join(columns) + " |"
    divider = "| " + " | ".join(["---"] * len(columns)) + " |"
    lines = [header, divider]

    for row in subset.to_dict(orient="records"):
        values: list[str] = []
        for column in columns:
            value = row.get(column, "")
            if isinstance(value, float):
                text = f"{value:.6f}".rstrip("0").rstrip(".")
            elif value is None:
                text = ""
            else:
                text = str(value)
            text = text.replace("\n", " ").replace("|", "\\|")
            values.append(text)
        lines.append("| " + " | ".join(values) + " |")

    return "\n".join(lines)


def write_report(
    *,
    report_path: Path,
    dataset: dict[str, Any],
    metrics: pd.DataFrame,
    gaps: pd.DataFrame,
    coverage: pd.DataFrame,
    reciprocals: pd.DataFrame,
    cannibalization: pd.DataFrame,
    canonical_conflicts: pd.DataFrame,
    anchor_relevance: pd.DataFrame,
    hub_opportunities: pd.DataFrame,
    serp_gap: pd.DataFrame,
    dataforseo_enrichment: pd.DataFrame,
    keyword_expansion: pd.DataFrame,
    opportunities: pd.DataFrame,
    next_topics: list[dict[str, Any]],
    focus: str,
    report_date: str,
) -> None:
    page_count = len(dataset["pages"])
    compare_count = sum(1 for page in dataset["pages"] if page.page_type == "compare")
    blog_count = sum(1 for page in dataset["pages"] if page.page_type == "blog")
    intent_count = sum(1 for page in dataset["pages"] if page.page_type == "intent")
    visual_count = sum(1 for page in dataset["pages"] if page.page_type == "visual")
    planned_count = len(dataset.get("planned_topics", []))

    if focus in {"blog", "compare", "intent", "visual"}:
        metrics_scope = metrics[metrics["page_type"] == focus]
        gaps_scope = gaps[gaps["page_type"] == focus] if not gaps.empty else gaps
    else:
        metrics_scope = metrics
        gaps_scope = gaps

    reciprocal_rows = []
    for _, row in reciprocals.iterrows():
        reciprocal_rows.append(
            {
                "compare_url": row["compare_url"],
                "missing_backlinks": row["missing_backlinks"] or "-",
                "missing_from_compare": row["missing_from_compare"] or "-",
                "recommendation": recommendation_for_compare_row(row, dataset["url_to_page"]),
            }
        )

    reciprocal_df = pd.DataFrame(reciprocal_rows)
    planned_rows = [
        {
            "due_date": item.get("due_date", ""),
            "topic": item.get("title", ""),
            "clusters": ", ".join(item.get("matched_clusters", [])),
            "keywords": ", ".join(item.get("matched_keywords", [])),
        }
        for item in dataset.get("planned_topics", [])
    ]
    planned_df = pd.DataFrame(planned_rows)

    topic_lines = [
        (
            f"{idx}. {item['topic']}"
            f"{f' ({item['due_date']})' if item.get('due_date') else ''}  \\n"
            f"   - reason: {item['reason']}  \\n"
            f"   - score: {item['score']}"
        )
        for idx, item in enumerate(next_topics, start=1)
    ]

    content = f"""# SEO Graph Report ({report_date})

Semantic mode: `{dataset.get("semantic_mode", "embeddings")}` (diagnostic heuristic)

## Coverage Snapshot
- Scope focus: `{focus}`
- Total pages analyzed: {page_count}
- Blog pages: {blog_count}
- Compare pages: {compare_count}
- Intent pages: {intent_count}
- Visual pages: {visual_count}
- Planned queue topics in graph: {planned_count}
- Total graph nodes: {len(dataset['nodes_rows'])}
- Total graph edges: {len(dataset['edges_rows'])}

## Top 20 Authority Pages
{markdown_table(metrics_scope, ["title", "url_path", "page_type", "in_degree", "out_degree", "pagerank"], limit=20)}

## Top Orphan And Link-Gap Pages
{markdown_table(gaps_scope, ["title", "url_path", "page_type", "in_degree", "out_degree", "component_size", "is_orphan", "is_link_gap"], limit=20)}

## Cluster Coverage By Page Type
{markdown_table(coverage, ["cluster", "blog_pages", "compare_pages", "intent_pages", "visual_pages", "total_pages"], limit=30)}

## Missing Reciprocal Links (Compare <-> Supporting Blogs)
{markdown_table(reciprocal_df, ["compare_url", "missing_backlinks", "missing_from_compare", "recommendation"], limit=50)}

## Probable Cannibalization Groups
{markdown_table(cannibalization, ["group_id", "page_a", "page_b", "semantic_similarity", "title_similarity", "keyword_overlap", "entity_overlap", "risk", "reason"], limit=40)}

## Canonical Conflicts (Near-Duplicate Intent + Semantic Overlap)
{markdown_table(canonical_conflicts, ["page_a", "page_b", "semantic_overlap", "severity", "suggested_action", "canonical_target", "rationale"], limit=40)}

## Weak Anchor Text (Semantic Relevance)
{markdown_table(anchor_relevance[anchor_relevance["is_weak_anchor"] == True] if not anchor_relevance.empty else anchor_relevance, ["source_url", "target_url", "anchor_text", "anchor_quality_score", "suggested_anchor", "shared_entities"], limit=40)}

## Missing Hub-Link Opportunities
{markdown_table(hub_opportunities, ["cluster", "source_url", "hub_url", "priority", "recommended_anchor", "evidence"], limit=40)}

## SERP Semantic Gap Heatmap (Top Query Gaps)
{markdown_table(serp_gap, ["query", "dimension", "term", "site_coverage", "competitor_coverage", "gap_score", "priority", "confidence"], limit=40)}

## DataForSEO Enrichment Snapshot
{markdown_table(dataforseo_enrichment, ["query", "status", "source", "search_volume", "cpc", "competition", "site_rank", "top_competitor_domains"], limit=20)}

## Opportunity Queue (Gap + Demand + Competition)
{markdown_table(opportunities, ["query", "term", "priority", "opportunity_score", "query_volume", "dfs_cpc", "dfs_competition", "recommended_action"], limit=30)}

## Keyword Expansion Opportunities (Semantic Candidate Discovery)
{markdown_table(keyword_expansion, ["candidate_term", "source", "seed_term", "semantic_score", "intent", "volume", "confidence", "recommended_action", "linked_pages", "linked_clusters"], limit=40)}

## Planned Topics In Graph (Unpublished Queue Items)
{markdown_table(planned_df, ["due_date", "topic", "clusters", "keywords"], limit=40)}

## Next Topics (Queue Minus Used)
{chr(10).join(topic_lines) if topic_lines else "_No queued topics available after excluding used topics._"}

## Output Files
- `research/seo-graph-report-{report_date}.md`
- `research/seo-graph-nodes-{report_date}.csv`
- `research/seo-graph-edges-{report_date}.csv`
- `research/seo-cannibalization-{report_date}.csv`
- `research/seo-canonical-conflicts-{report_date}.csv`
- `research/seo-anchor-relevance-{report_date}.csv`
- `research/seo-hub-link-opportunities-{report_date}.csv`
- `research/seo-serp-semantic-gap-{report_date}.csv`
- `research/seo-dataforseo-enrichment-{report_date}.csv`
- `research/seo-keyword-expansion-{report_date}.csv`
- `research/seo-opportunities-{report_date}.csv`
- `research/seo-graph-{report_date}.gexf`
"""

    report_path.write_text(content, encoding="utf-8")


def main() -> None:
    args = parse_args()
    global RUN_BUDGET_USD, RUN_MAX_REQUESTS, RUN_PRICING_DATE, RUN_SERP_UNIT_PRICE
    RUN_BUDGET_USD, RUN_MAX_REQUESTS = args.budget_usd, args.max_requests
    RUN_PRICING_DATE, RUN_SERP_UNIT_PRICE = args.pricing_as_of, args.serp_unit_price_usd
    if args.enable_dataforseo and (args.budget_usd <= 0 or args.max_requests < 1 or not args.pricing_as_of or args.serp_unit_price_usd is None):
        raise SystemExit("DataForSEO requires an approved positive --budget-usd, bounded --max-requests, --pricing-as-of and --serp-unit-price-usd")
    if args.enable_dataforseo and args.serp_unit_price_usd * args.dataforseo_query_limit > args.budget_usd:
        raise SystemExit("DataForSEO query plan exceeds the approved allowance")
    script_path = Path(__file__).resolve()
    repo_root = args.repo_root.resolve() if args.repo_root else find_repo_root(script_path)
    build.configure_workspace(repo_root, args.config)

    report_date = args.report_date or date.today().isoformat()
    semantic_weights = normalize_semantic_weights(
        title_weight=args.semantic_title_weight,
        description_weight=args.semantic_description_weight,
        url_weight=args.semantic_url_weight,
        body_weight=args.semantic_body_weight,
    )
    optional_query_rows = load_optional_query_seed_rows(args.expansion_query_csv)
    dataset = build_dataset(
        repo_root=repo_root,
        keyword_csv=args.keyword_csv,
        semantic_weights=semantic_weights,
        body_max_tokens=max(1, int(args.semantic_body_max_tokens)),
        expansion_enabled=not args.disable_keyword_expansion,
        expansion_max_candidates_per_page=max(1, int(args.expansion_max_candidates_per_page)),
        expansion_max_candidates_per_cluster=max(1, int(args.expansion_max_candidates_per_cluster)),
        expansion_similarity_threshold=float(args.expansion_semantic_threshold),
        expansion_dedupe_threshold=float(args.expansion_dedupe_threshold),
    )
    write_graph_outputs(dataset, report_date, repo_root / "research")

    page_graph = build_page_graph(dataset)
    metrics = compute_page_metrics(dataset, page_graph)
    gaps = find_orphans_and_weak_nodes(page_graph, metrics)
    coverage = cluster_coverage(dataset)
    reciprocals = find_missing_reciprocals(dataset)
    cannibalization = detect_cannibalization(
        dataset,
        focus=args.focus,
        semantic_weights=semantic_weights,
    )
    canonical_conflicts = detect_canonical_conflicts(dataset, cannibalization, metrics)
    anchor_relevance, hub_opportunities = analyze_anchor_relevance(
        dataset,
        metrics,
        semantic_weights=semantic_weights,
    )
    serp_gap = build_serp_semantic_gap_heatmap(
        dataset,
        serp_query_limit=args.serp_query_limit,
        serp_result_limit=args.serp_result_limit,
        serp_timeout_seconds=args.serp_timeout_seconds,
        allow_live_serp_fetch=not args.no_serp_fetch,
        semantic_weights=semantic_weights,
    )
    dataforseo_enrichment = build_dataforseo_enrichment(
        dataset,
        repo_root=repo_root,
        enabled=bool(args.enable_dataforseo),
        query_limit=max(1, int(args.dataforseo_query_limit)),
        location_code=int(args.dataforseo_location_code),
        result_limit=max(1, int(args.serp_result_limit)),
    )
    if args.disable_keyword_expansion:
        keyword_expansion = pd.DataFrame(
            columns=[
                "candidate_term",
                "source",
                "seed_term",
                "semantic_score",
                "intent",
                "volume",
                "confidence",
                "recommended_action",
                "linked_pages",
                "linked_clusters",
                "distinctiveness",
            ]
        )
    else:
        keyword_expansion = build_keyword_expansion_candidates(
            dataset,
            semantic_weights=semantic_weights,
            serp_gap=serp_gap,
            optional_query_rows=optional_query_rows,
            max_candidates_per_page=max(1, int(args.expansion_max_candidates_per_page)),
            max_candidates_per_cluster=max(1, int(args.expansion_max_candidates_per_cluster)),
            similarity_threshold=float(args.expansion_semantic_threshold),
            dedupe_threshold=float(args.expansion_dedupe_threshold),
        )
    opportunities = build_opportunity_queue(
        serp_gap=serp_gap,
        dataforseo_enrichment=dataforseo_enrichment,
    )
    next_topics = prioritize_topics(dataset, coverage, metrics)

    cannibalization_path = repo_root / "research" / f"seo-cannibalization-{report_date}.csv"
    canonical_conflicts_path = repo_root / "research" / f"seo-canonical-conflicts-{report_date}.csv"
    anchor_relevance_path = repo_root / "research" / f"seo-anchor-relevance-{report_date}.csv"
    hub_opportunities_path = repo_root / "research" / f"seo-hub-link-opportunities-{report_date}.csv"
    serp_gap_path = repo_root / "research" / f"seo-serp-semantic-gap-{report_date}.csv"
    dataforseo_enrichment_path = repo_root / "research" / f"seo-dataforseo-enrichment-{report_date}.csv"
    keyword_expansion_path = repo_root / "research" / f"seo-keyword-expansion-{report_date}.csv"
    opportunities_path = repo_root / "research" / f"seo-opportunities-{report_date}.csv"
    report_path = repo_root / "research" / f"seo-graph-report-{report_date}.md"

    cannibalization.to_csv(cannibalization_path, index=False)
    canonical_conflicts.to_csv(canonical_conflicts_path, index=False)
    anchor_relevance.to_csv(anchor_relevance_path, index=False)
    hub_opportunities.to_csv(hub_opportunities_path, index=False)
    serp_gap.to_csv(serp_gap_path, index=False)
    dataforseo_enrichment.to_csv(dataforseo_enrichment_path, index=False)
    keyword_expansion.to_csv(keyword_expansion_path, index=False)
    opportunities.to_csv(opportunities_path, index=False)
    write_report(
        report_path=report_path,
        dataset=dataset,
        metrics=metrics,
        gaps=gaps,
        coverage=coverage,
        reciprocals=reciprocals,
        cannibalization=cannibalization,
        canonical_conflicts=canonical_conflicts,
        anchor_relevance=anchor_relevance,
        hub_opportunities=hub_opportunities,
        serp_gap=serp_gap,
        dataforseo_enrichment=dataforseo_enrichment,
        keyword_expansion=keyword_expansion,
        opportunities=opportunities,
        next_topics=next_topics,
        focus=args.focus,
        report_date=report_date,
    )

    moved_research: list[Path] = []
    moved_drafts: list[Path] = []
    moved_rewrites: list[Path] = []
    if not args.no_archive:
        moved_research = archive_stale_seo_graph_artifacts(repo_root, report_date)
        moved_drafts = []
        moved_rewrites = []

    print(f"report: {report_path}")
    print(f"cannibalization: {cannibalization_path}")
    print(f"canonical_conflicts: {canonical_conflicts_path}")
    print(f"anchor_relevance: {anchor_relevance_path}")
    print(f"hub_link_opportunities: {hub_opportunities_path}")
    print(f"serp_semantic_gap: {serp_gap_path}")
    print(f"dataforseo_enrichment: {dataforseo_enrichment_path}")
    print(f"keyword_expansion: {keyword_expansion_path}")
    print(f"opportunities: {opportunities_path}")
    if args.no_archive:
        print("archive_hygiene: skipped (--no-archive)")
    else:
        print(
            "archive_hygiene: "
            f"research={len(moved_research)} "
            f"drafts={len(moved_drafts)} "
            f"rewrites={len(moved_rewrites)}"
        )

    if args.diagnose_cannibalization:
        diagnosis = format_cannibalization_diagnostics(
            dataset=dataset,
            cannibalization=cannibalization,
            limit=args.diagnose_limit,
            url_filters=args.diagnose_url,
            include_field_contributions=args.diagnose_field_contributions,
        )
        if args.diagnose_output is not None:
            diagnosis_path = args.diagnose_output
            if not diagnosis_path.is_absolute():
                diagnosis_path = (repo_root / diagnosis_path).resolve()
            diagnosis_path.parent.mkdir(parents=True, exist_ok=True)
            diagnosis_path.write_text(diagnosis, encoding="utf-8")
            print(f"diagnose: {diagnosis_path}")
        else:
            print("")
            print(diagnosis)


if __name__ == "__main__":
    main()
