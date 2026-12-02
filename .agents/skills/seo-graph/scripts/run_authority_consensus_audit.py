#!/usr/bin/env python3
"""Audit internal authority, external authority, relevance, and consensus.

The audit keeps evidence classes separate. Internal PageRank is never presented
as Google's PageRank, backlink authority is not inferred from link counts alone,
and SERP recurrence is not treated as factual truth. The resulting external
topical map records which independent domains repeatedly cover each term.
"""

from __future__ import annotations

import argparse
import os
import csv
import json
import math
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

import networkx as nx
import pandas as pd
from dotenv import load_dotenv


SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_REPO_ROOT = Path.cwd()
SCRIPTS_DIR = SKILL_ROOT / "scripts"
for candidate in (SCRIPT_REPO_ROOT, SCRIPTS_DIR):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

sys.path.insert(0, str(SKILL_ROOT.parent / "seo-machine/data_sources/modules"))

import analyze_seo_graph as analyze  # noqa: E402
import build_seo_graph as build  # noqa: E402
from dataforseo_audit import DataForSEO, normalize_domain  # noqa: E402


SCHEMA_VERSION = "site-seo-authority-consensus/v2"
PRICING_AS_OF = "2026-08-13"
SERP_UNIT_ESTIMATE_USD = 0.002
BACKLINK_REQUEST_ESTIMATE_USD = 0.024
BACKLINK_ROW_ESTIMATE_USD = 0.000036
DEFAULT_QUERIES = []
STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "best", "by", "can", "do",
    "does", "for", "from", "guide", "how", "in", "is", "it", "learn", "learning",
    "of", "on", "or", "the", "to", "with", "you", "your", "app", "apps", "online",
    "au", "aux", "avec", "dans", "de", "des", "du", "et", "la", "le", "les", "pour",
}
QUESTION_PREFIXES = {("what", "is"), ("what", "are"), ("how", "to"), ("how", "does"), ("why", "is"), ("why", "does")}
BOUNDARY_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for", "from",
    "in", "is", "it", "of", "on", "or", "the", "to", "with", "you", "your",
    "au", "aux", "avec", "dans", "de", "des", "du", "et", "la", "le", "les", "pour",
}
BOILERPLATE_PHRASES = (
    "read more", "learn more", "click here", "sign up", "log in", "privacy policy",
    "terms conditions", "free fun and",
)
SPAM_PATTERNS = (
    "buy backlink", "buy backlinks", "pbn", "rank first page", "casino", "viagra",
    "guest post service", "link building service",
)
PRIMARY_SOURCE_HOST_HINTS = (".gov", ".edu", "doi.org")


@dataclass
class EvidenceBundle:
    serp_results: list[dict[str, Any]]
    backlinks: list[dict[str, Any]]
    errors: list[dict[str, Any]]
    provenance: dict[str, Any]
    costs: dict[str, Any]


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, float(value)))


def normalize_text(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(char for char in text if not unicodedata.combining(char))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text.lower())).strip()


def tokenize(value: Any) -> list[str]:
    return [token for token in normalize_text(value).split() if len(token) > 1]


def normalized_site_path(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    if normalize_domain(parsed.netloc or raw) != build.SITE_DOMAIN:
        return ""
    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    return path if path == "/" else path.rstrip("/")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, help="Workspace graph JSON configuration")
    parser.add_argument("--repo-root", type=Path, default=None, help="Content repository to audit")
    parser.add_argument("--output-dir", type=Path, default=None, help="Artifact directory")
    parser.add_argument("--date", dest="report_date", default=None)
    parser.add_argument("--query", action="append", default=[], help="Repeatable audit query")
    parser.add_argument("--query-limit", type=int, default=8)
    parser.add_argument("--serp-depth", type=int, default=10)
    parser.add_argument("--backlinks-limit", type=int, default=200)
    parser.add_argument("--location-code", type=int, default=2840)
    parser.add_argument("--language-code", default="en")
    parser.add_argument("--budget-usd", type=float, default=0.0)
    parser.add_argument("--serp-json", type=Path, default=None, help="Reuse sanitized SERP evidence")
    parser.add_argument("--backlinks-csv", type=Path, default=None, help="Reuse backlink evidence")
    parser.add_argument(
        "--evidence-json",
        type=Path,
        default=None,
        help="Reuse both SERP and backlink evidence from a previous audit JSON",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Print paid plan only")
    mode.add_argument("--enable-paid", action="store_true", help="Collect bounded DataForSEO evidence")
    return parser.parse_args()


def validate_args(args: argparse.Namespace, queries: list[str]) -> None:
    if not 1 <= len(queries) <= 20:
        raise SystemExit("Provide between 1 and 20 unique audit queries.")
    if not 1 <= args.serp_depth <= 10:
        raise SystemExit("--serp-depth must be between 1 and 10.")
    if not 1 <= args.backlinks_limit <= 1000:
        raise SystemExit("--backlinks-limit must be between 1 and 1000.")
    if args.enable_paid and args.budget_usd <= 0:
        raise SystemExit("--enable-paid requires a positive --budget-usd.")


def paid_plan(queries: list[str], backlinks_limit: int, budget_usd: float) -> dict[str, Any]:
    serp_cost = round(len(queries) * SERP_UNIT_ESTIMATE_USD, 6)
    backlink_cost = round(BACKLINK_REQUEST_ESTIMATE_USD + backlinks_limit * BACKLINK_ROW_ESTIMATE_USD, 6)
    total = round(serp_cost + backlink_cost, 6)
    return {
        "pricing_as_of": PRICING_AS_OF,
        "budget_usd": round(budget_usd, 6),
        "endpoints": [
            {
                "endpoint": "/v3/serp/google/organic/live/advanced",
                "tasks": len(queries),
                "depth": 10,
                "estimated_max_cost_usd": serp_cost,
            },
            {
                "endpoint": "/v3/backlinks/backlinks/live",
                "requests": 1,
                "rows": backlinks_limit,
                "estimated_max_cost_usd": backlink_cost,
            },
        ],
        "estimated_max_cost_usd": total,
        "within_budget": budget_usd >= total,
    }


def load_environment(root: Path) -> list[str]:
    loaded: list[str] = []
    for path in (root / ".env", root / "config/.env"):
        if path.is_file():
            load_dotenv(path, override=False)
            loaded.append(str(path.relative_to(root)))
    return loaded


def load_serp_json(path: Path) -> list[dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload.get("serp_results"), list):
        return list(payload["serp_results"])
    results: list[dict[str, Any]] = []
    for candidate in payload.get("candidates", []) or []:
        snapshot = candidate.get("serp_snapshot") or {}
        if not snapshot:
            continue
        results.append({
            "keyword": candidate.get("candidate"),
            "organic_results": snapshot.get("top_results") or [],
            "serp_features": snapshot.get("serp_features") or [],
            "dominant_top_five_page_type": snapshot.get("dominant_top_five_page_type"),
        })
    return results


def load_backlinks_csv(path: Path) -> list[dict[str, Any]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def load_evidence_json(path: Path) -> EvidenceBundle:
    payload = json.loads(path.read_text(encoding="utf-8"))
    serp_results = payload.get("serp_results") or []
    backlinks = payload.get("backlinks") or []
    if not isinstance(serp_results, list) or not isinstance(backlinks, list):
        raise SystemExit("--evidence-json must contain list-valued serp_results and backlinks.")
    original_provenance = payload.get("provenance") if isinstance(payload.get("provenance"), dict) else {}
    original_costs = payload.get("costs") if isinstance(payload.get("costs"), dict) else {}
    return EvidenceBundle(
        serp_results=list(serp_results),
        backlinks=list(backlinks),
        errors=list(payload.get("errors") or []),
        provenance={
            "mode": "replayed_evidence",
            "source": str(path),
            "original": original_provenance,
        },
        costs={**original_costs, "replay_cost_usd": 0.0},
    )


def collect_evidence(args: argparse.Namespace, queries: list[str], plan: dict[str, Any]) -> EvidenceBundle:
    serp_results: list[dict[str, Any]] = []
    backlinks: list[dict[str, Any]] = []
    if args.evidence_json:
        replayed = load_evidence_json(args.evidence_json)
        if not args.serp_json and not args.backlinks_csv:
            return replayed
        serp_results = replayed.serp_results
        backlinks = replayed.backlinks
    if args.serp_json:
        serp_results = load_serp_json(args.serp_json)
    if args.backlinks_csv:
        backlinks = load_backlinks_csv(args.backlinks_csv)
    if serp_results and backlinks:
        return EvidenceBundle(
            serp_results=serp_results,
            backlinks=backlinks,
            errors=[],
            provenance={"mode": "provided_evidence"},
            costs={"actual_cost_usd": 0.0, "plan": plan},
        )
    if not args.enable_paid:
        return EvidenceBundle(
            serp_results=serp_results,
            backlinks=backlinks,
            errors=[{"type": "missing_external_evidence", "message": "Run with --enable-paid or provide both evidence files."}],
            provenance={"mode": "partial_or_missing_evidence"},
            costs={"actual_cost_usd": 0.0, "plan": plan},
        )
    if not plan["within_budget"]:
        raise SystemExit("Paid execution blocked: estimated maximum exceeds --budget-usd.")

    loaded_env = load_environment(args.repo_root or Path.cwd())
    client = DataForSEO(
        repo_root=(args.repo_root or Path.cwd()),
        allow_paid=True,
        budget_usd=args.budget_usd,
        max_requests=max(4, len(queries) + 2),
        pricing_estimates={
            "serp_live_advanced": SERP_UNIT_ESTIMATE_USD,
            "backlinks": round(BACKLINK_REQUEST_ESTIMATE_USD + args.backlinks_limit * BACKLINK_ROW_ESTIMATE_USD, 6),
        },
        pricing_as_of=PRICING_AS_OF,
    )
    if not client.paid_enabled:
        raise SystemExit("Paid setup blocked: DATAFORSEO_LOGIN, DATAFORSEO_PASSWORD and DATAFORSEO_PAID_ENABLED=true are required")
    errors: list[dict[str, Any]] = []
    if not serp_results:
        serp_response = client.serp_batch(
            queries,
            target_domain=build.SITE_DOMAIN,
            location_code=args.location_code,
            language_code=args.language_code,
            depth=args.serp_depth,
            use_fallback=False,
        )
        serp_results = list(serp_response.get("results") or [])
        errors.extend({**item, "endpoint": "serp_live_advanced"} for item in serp_response.get("errors") or [])
    if not backlinks:
        backlink_response = client.backlinks(
            build.SITE_DOMAIN,
            limit=args.backlinks_limit,
            dofollow_only=True,
            live_only=True,
            exclude_internal_backlinks=True,
        )
        backlinks = list(backlink_response.get("items") or [])
        errors.extend({**item, "endpoint": "backlinks"} for item in backlink_response.get("errors") or [])
    return EvidenceBundle(
        serp_results=serp_results,
        backlinks=backlinks,
        errors=errors,
        provenance={
            "mode": "dataforseo",
            "loaded_env_files": loaded_env,
            "locale": {"location_code": args.location_code, "language_code": args.language_code},
        },
        costs={**client.cost_summary(), "plan": plan},
    )


def phrase_set(text: str, min_n: int = 2, max_n: int = 4) -> set[str]:
    cleaned = normalize_text(text)
    for boilerplate in BOILERPLATE_PHRASES:
        cleaned = re.sub(rf"\b{re.escape(boilerplate)}\b", " ", cleaned)
    tokens = tokenize(cleaned)
    phrases: set[str] = set()
    for size in range(min_n, max_n + 1):
        for idx in range(0, len(tokens) - size + 1):
            chunk = tokens[idx : idx + size]
            if sum(token not in STOPWORDS for token in chunk) < 2:
                continue
            phrase = " ".join(chunk)
            if any(boilerplate in phrase for boilerplate in BOILERPLATE_PHRASES):
                continue
            if chunk[-1] in BOUNDARY_STOPWORDS:
                continue
            if chunk[0] in BOUNDARY_STOPWORDS and tuple(chunk[:2]) not in QUESTION_PREFIXES:
                continue
            phrases.add(phrase)
    return phrases


def consensus_terms(result: dict[str, Any], limit: int = 24) -> list[dict[str, Any]]:
    domain_terms: dict[str, set[str]] = defaultdict(set)
    domain_examples: dict[tuple[str, str], str] = {}
    for row in result.get("organic_results", []) or []:
        domain = normalize_domain(str(row.get("domain") or row.get("url") or ""))
        if not domain or domain == build.SITE_DOMAIN:
            continue
        for text in (row.get("title") or "", row.get("description") or ""):
            for phrase in phrase_set(str(text)):
                domain_terms[domain].add(phrase)
                domain_examples[(domain, phrase)] = str(row.get("url") or "")
    total_domains = len(domain_terms)
    support: dict[str, set[str]] = defaultdict(set)
    for domain, phrases in domain_terms.items():
        for phrase in phrases:
            support[phrase].add(domain)
    rows = []
    for term, domains in support.items():
        if len(domains) < 2:
            continue
        rows.append({
            "term": term,
            "supporting_domain_count": len(domains),
            "serp_domain_count": total_domains,
            "domain_consensus": round(len(domains) / max(1, total_domains), 4),
            "supporting_domains": " | ".join(sorted(domains)),
            "example_urls": " | ".join(
                domain_examples.get((domain, term), "") for domain in sorted(domains)
            ),
        })
    rows.sort(key=lambda row: (-row["supporting_domain_count"], -len(row["term"]), row["term"]))

    deduped: list[dict[str, Any]] = []
    for row in rows:
        term = row["term"]
        redundant = any(
            row["supporting_domain_count"] == kept["supporting_domain_count"]
            and (term in kept["term"] or kept["term"] in term)
            for kept in deduped
        )
        if not redundant:
            deduped.append(row)
        if len(deduped) >= limit:
            break
    return deduped


def page_source_corroboration(repo_root: Path, page: Any) -> tuple[float, int, int, list[str]]:
    file_path = repo_root / str(page.file_path)
    try:
        metadata, raw_body = build.load_content_with_frontmatter(file_path)
    except (OSError, ValueError):
        return 0.0, 0, 0, []
    urls = [str(item) for item in metadata.get("external_links", []) or []]
    urls.extend(re.findall(r"\[[^\]]+\]\((https?://[^)]+)\)", raw_body))
    domains = sorted({normalize_domain(url) for url in urls if normalize_domain(url) and normalize_domain(url) != build.SITE_DOMAIN})
    primary = [domain for domain in domains if any(hint in domain for hint in PRIMARY_SOURCE_HOST_HINTS)]
    score = clamp(0.5 * min(1.0, len(domains) / 3) + 0.5 * min(1.0, len(primary) / 2))
    return round(score, 4), len(domains), len(primary), domains


def page_distinctiveness(repo_root: Path, page: Any, competitor_docs: list[dict[str, Any]]) -> tuple[float, list[str]]:
    competitor_texts = [
        f"{row.get('title') or ''} {row.get('description') or ''}"
        for row in competitor_docs
        if normalize_domain(str(row.get("domain") or row.get("url") or "")) != build.SITE_DOMAIN
    ]
    similarities = analyze.get_semantic_scorer().similarities(page.semantic_text, competitor_texts) if competitor_texts else []
    novelty = 1.0 - max(similarities or [0.0])
    raw = ""
    try:
        raw = (repo_root / str(page.file_path)).read_text(encoding="utf-8").lower()
    except OSError:
        pass
    markers = []
    marker_groups = {
        "first_party_evidence": ("our data", "our study", "methodology", "anonymized"),
        "interactive_asset": ("interactive", "decision tree", "calculator"),
        "actionable_method": ("diagnostic", "self-check", "drill", "record yourself", "retry"),
    }
    for label, needles in marker_groups.items():
        if any(needle in raw for needle in needles):
            markers.append(label)
    score = clamp(0.78 * novelty + 0.22 * min(1.0, len(markers) / 2))
    return round(score, 4), markers


def is_spam_backlink(row: dict[str, Any]) -> bool:
    text = normalize_text(
        " ".join(str(row.get(key) or "") for key in ("anchor", "domain_from", "url_from", "text_pre", "text_post"))
    )
    return any(pattern in text for pattern in SPAM_PATTERNS)


def backlink_quality(row: dict[str, Any], page: Any) -> float:
    if is_spam_backlink(row):
        return 0.0
    rank = float(row.get("domain_from_rank") or row.get("rank") or 0)
    rank_score = clamp(math.log1p(max(0.0, rank)) / math.log1p(1000.0))
    context = " ".join(str(row.get(key) or "") for key in ("anchor", "text_pre", "text_post"))
    relevance = analyze.semantic_similarity(context, f"{page.title} {' '.join(page.matched_keywords)}") if context.strip() else 0.0
    return clamp(0.72 * rank_score + 0.28 * relevance)


def external_authority_for_page(page: Any, backlinks: list[dict[str, Any]]) -> tuple[float, int, int, int]:
    page_by_domain: dict[str, float] = {}
    root_by_domain: dict[str, float] = {}
    spam_count = 0
    for row in backlinks:
        domain = normalize_domain(str(row.get("domain_from") or row.get("url_from") or ""))
        if not domain:
            continue
        if is_spam_backlink(row):
            spam_count += 1
            continue
        target_path = normalized_site_path(row.get("url_to"))
        quality = backlink_quality(row, page)
        if target_path in {"", "/"}:
            root_by_domain[domain] = max(root_by_domain.get(domain, 0.0), quality)
        elif target_path == page.url_path:
            page_by_domain[domain] = max(page_by_domain.get(domain, 0.0), quality)
    root_score = 1.0 - math.exp(-sum(root_by_domain.values()) / 5.0)
    page_score = 1.0 - math.exp(-sum(page_by_domain.values()) / 2.0)
    score = clamp(0.28 * root_score + 0.72 * page_score)
    return round(score, 4), len(page_by_domain), len(root_by_domain), spam_count


def pagerank_percentiles(metrics: pd.DataFrame) -> dict[str, float]:
    rows = sorted(metrics.to_dict(orient="records"), key=lambda row: float(row.get("pagerank") or 0), reverse=True)
    denominator = max(1, len(rows) - 1)
    return {
        str(row["url_path"]): round(1.0 - index / denominator, 4)
        for index, row in enumerate(rows)
    }


def lexical_owner_score(query: str, page: Any) -> tuple[float, bool]:
    query_text = normalize_text(query)
    owner_text = normalize_text(f"{page.title} {page.url_path}")
    exact = bool(query_text and query_text in owner_text)
    query_tokens = set(tokenize(query_text))
    owner_tokens = set(tokenize(owner_text))
    coverage = len(query_tokens & owner_tokens) / max(1, len(query_tokens))
    precision = len(query_tokens & owner_tokens) / max(1, len(owner_tokens))
    f_score = 2 * coverage * precision / max(0.0001, coverage + precision)
    return (1.0 if exact else clamp(0.75 * coverage + 0.25 * f_score)), exact


def page_type_owner_score(query: str, page: Any) -> float:
    tokens = set(tokenize(query))
    page_type = str(getattr(page, "page_type", "") or "")
    if tokens & {"app", "checker", "tool", "software"}:
        return {"intent": 1.0, "compare": 0.75, "blog": 0.5, "visual": 0.25}.get(page_type, 0.4)
    if tokens & {"practice", "course", "pricing", "trial"}:
        return {"intent": 1.0, "blog": 0.75, "compare": 0.6, "visual": 0.35}.get(page_type, 0.5)
    if tokens & {"best", "versus", "vs"}:
        return {"compare": 1.0, "blog": 0.9, "intent": 0.55, "visual": 0.25}.get(page_type, 0.5)
    return {"blog": 1.0, "intent": 0.65, "visual": 0.5, "compare": 0.45}.get(page_type, 0.55)


def choose_owner(
    query: str,
    pages: list[Any],
    semantic_weights: dict[str, float],
) -> tuple[Any, float, float, float, str, str]:
    ranked = sorted(
        ({
            "page": page,
            "semantic": analyze.weighted_semantic_similarity_for_page(query, page, semantic_weights=semantic_weights),
            "lexical": lexical_owner_score(query, page),
            "page_type": page_type_owner_score(query, page),
        } for page in pages),
        key=lambda item: 0.72 * item["semantic"] + 0.20 * item["lexical"][0] + 0.08 * item["page_type"],
        reverse=True,
    )
    for item in ranked:
        item["selection"] = clamp(0.72 * item["semantic"] + 0.20 * item["lexical"][0] + 0.08 * item["page_type"])
    winner = ranked[0]
    runner_up = ranked[1] if len(ranked) > 1 else winner
    margin = clamp(winner["selection"] - runner_up["selection"])
    exact = bool(winner["lexical"][1])
    if exact and margin >= 0.025:
        status = "strong"
    elif exact:
        status = "contested"
    elif margin >= 0.05:
        status = "inferred"
    else:
        status = "gap_or_ambiguous"
    return (
        winner["page"],
        clamp(winner["semantic"]),
        round(winner["selection"], 4),
        round(margin, 4),
        status,
        str(runner_up["page"].url_path),
    )


def covers_term(page: Any, term: str) -> bool:
    normalized = normalize_text(page.semantic_text)
    target = normalize_text(term)
    return bool(target and (target in normalized or analyze.semantic_similarity(term, page.semantic_text) >= 0.58))


def audit_query_rows(
    repo_root: Path,
    dataset: dict[str, Any],
    metrics: pd.DataFrame,
    evidence: EvidenceBundle,
    queries: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    by_query = {normalize_text(result.get("keyword")): result for result in evidence.serp_results}
    percentiles = pagerank_percentiles(metrics)
    audit_rows: list[dict[str, Any]] = []
    term_rows: list[dict[str, Any]] = []

    for query in queries:
        page, relevance, owner_selection, owner_margin, ownership_status, runner_up_url = choose_owner(
            query, dataset["pages"], dataset["semantic_weights"]
        )
        result = by_query.get(normalize_text(query), {"keyword": query, "organic_results": []})
        terms = consensus_terms(result)
        total_weight = sum(float(item["domain_consensus"]) for item in terms)
        covered_weight = sum(float(item["domain_consensus"]) for item in terms if covers_term(page, str(item["term"])))
        serp_coverage = covered_weight / total_weight if total_weight else 0.0
        source_score, source_domains, primary_sources, citation_domains = page_source_corroboration(repo_root, page)
        consensus_score = 0.72 * serp_coverage + 0.28 * source_score if terms else source_score
        distinctiveness, distinctive_markers = page_distinctiveness(repo_root, page, result.get("organic_results", []) or [])
        external_authority, direct_domains, root_domains, spam_count = external_authority_for_page(page, evidence.backlinks)
        internal_authority = percentiles.get(page.url_path, 0.0)
        readiness = (
            0.22 * internal_authority
            + 0.24 * relevance
            + 0.22 * external_authority
            + 0.20 * consensus_score
            + 0.12 * distinctiveness
        )
        unique_serp_domains = {
            normalize_domain(str(item.get("domain") or item.get("url") or ""))
            for item in result.get("organic_results", []) or []
            if normalize_domain(str(item.get("domain") or item.get("url") or "")) not in {"", build.SITE_DOMAIN}
        }
        evidence_components = [bool(result.get("organic_results")), bool(evidence.backlinks), bool(terms)]
        confidence = sum(evidence_components) / len(evidence_components)
        missing_terms = [str(item["term"]) for item in terms if not covers_term(page, str(item["term"]))]
        serp_alignment_status = "strong" if serp_coverage >= 0.7 else "partial" if serp_coverage >= 0.4 else "weak"
        if ownership_status in {"contested", "gap_or_ambiguous"}:
            priority_action = "resolve_canonical_owner"
        elif serp_coverage < 0.45:
            priority_action = "improve_serp_topic_alignment"
        elif external_authority < 0.1:
            priority_action = "build_relevant_editorial_authority"
        elif internal_authority < 0.3:
            priority_action = "add_contextual_internal_authority"
        else:
            priority_action = "strengthen_distinctive_evidence"

        row = {
            "query": query,
            "owner_url": page.url_path,
            "owner_title": page.title,
            "owner_selection_score": owner_selection,
            "owner_margin": owner_margin,
            "ownership_status": ownership_status,
            "runner_up_url": runner_up_url,
            "internal_pagerank": round(float(metrics.loc[metrics["url_path"] == page.url_path, "pagerank"].iloc[0]), 7),
            "internal_authority_score": round(internal_authority, 4),
            "topical_relevance_score": round(relevance, 4),
            "external_authority_score": external_authority,
            "serp_consensus_coverage": round(serp_coverage, 4),
            "serp_alignment_status": serp_alignment_status,
            "source_corroboration_score": source_score,
            "consensus_score": round(consensus_score, 4),
            "distinctiveness_score": distinctiveness,
            "readiness_score": round(readiness, 4),
            "confidence": round(confidence, 4),
            "serp_domain_count": len(unique_serp_domains),
            "consensus_term_count": len(terms),
            "missing_consensus_terms": " | ".join(missing_terms[:8]),
            "direct_referring_domains": direct_domains,
            "root_referring_domains": root_domains,
            "excluded_spam_backlinks": spam_count,
            "citation_domain_count": source_domains,
            "primary_source_count": primary_sources,
            "citation_domains": " | ".join(citation_domains),
            "distinctive_markers": " | ".join(distinctive_markers),
            "serp_evidence_status": "observed" if result.get("organic_results") else "unknown",
            "backlink_evidence_status": "observed" if evidence.backlinks else "unknown",
            "priority_action": priority_action,
        }
        audit_rows.append(row)
        for item in terms:
            term_rows.append({
                "query": query,
                "owner_url": page.url_path,
                **item,
                "owner_covers_term": covers_term(page, str(item["term"])),
            })
    audit_rows.sort(key=lambda row: (row["readiness_score"], row["confidence"]))
    term_rows.sort(key=lambda row: (row["query"], -row["supporting_domain_count"], row["term"]))
    return audit_rows, term_rows


def build_external_topical_map(
    audit_rows: list[dict[str, Any]],
    term_rows: list[dict[str, Any]],
    serp_results: list[dict[str, Any]],
) -> tuple[nx.DiGraph, list[dict[str, Any]]]:
    graph = nx.DiGraph()
    edges: list[dict[str, Any]] = []
    audit_by_query = {normalize_text(row["query"]): row for row in audit_rows}
    terms_by_query: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in term_rows:
        terms_by_query[normalize_text(row["query"])].append(row)

    def add_edge(source: str, target: str, relation: str, **attrs: Any) -> None:
        payload = {"source": source, "target": target, "relation": relation, **attrs}
        edges.append(payload)
        graph.add_edge(source, target, relation=relation, **attrs)

    for result in serp_results:
        query = str(result.get("keyword") or "")
        query_key = normalize_text(query)
        if query_key not in audit_by_query:
            continue
        query_node = f"query:{query_key}"
        graph.add_node(query_node, node_type="query", label=query)
        owner = audit_by_query[query_key]
        owner_node = f"site:{owner['owner_url']}"
        graph.add_node(owner_node, node_type="site_page", label=owner["owner_title"], url=owner["owner_url"])
        add_edge(query_node, owner_node, "owned_by", weight=owner["topical_relevance_score"])
        for row in result.get("organic_results", []) or []:
            domain = normalize_domain(str(row.get("domain") or row.get("url") or ""))
            url = str(row.get("url") or "")
            if not domain or not url:
                continue
            page_node = f"external_page:{url}"
            domain_node = f"domain:{domain}"
            graph.add_node(page_node, node_type="external_page", label=str(row.get("title") or url), url=url)
            graph.add_node(domain_node, node_type="domain", label=domain)
            rank = int(row.get("organic_rank") or row.get("absolute_rank") or 99)
            add_edge(query_node, page_node, "ranks_for", rank=rank, weight=round(1.0 / max(1, rank), 4))
            add_edge(page_node, domain_node, "published_by", weight=1.0)
            text = f"{row.get('title') or ''} {row.get('description') or ''}"
            for term_row in terms_by_query.get(query_key, []):
                term = str(term_row["term"])
                if term not in phrase_set(text):
                    continue
                term_node = f"term:{query_key}:{term}"
                graph.add_node(term_node, node_type="consensus_term", label=term)
                add_edge(page_node, term_node, "covers", weight=term_row["domain_consensus"])
                if term_row["owner_covers_term"]:
                    add_edge(owner_node, term_node, "covers", weight=term_row["domain_consensus"])
    return graph, edges


def markdown_table(rows: list[dict[str, Any]], columns: list[str], limit: int = 20) -> str:
    if not rows:
        return "_No evidence rows._"
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join("---" for _ in columns) + " |"]
    for row in rows[:limit]:
        values = [str(row.get(column, "")).replace("|", "\\|").replace("\n", " ") for column in columns]
        lines.append("| " + " | ".join(values) + " |")
    return "\n".join(lines)


def write_outputs(
    output_dir: Path,
    report_date: str,
    repo_root: Path,
    queries: list[str],
    plan: dict[str, Any],
    evidence: EvidenceBundle,
    audit_rows: list[dict[str, Any]],
    term_rows: list[dict[str, Any]],
    graph: nx.DiGraph,
    graph_edges: list[dict[str, Any]],
) -> dict[str, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / f"seo-authority-consensus-audit-{report_date}.md"
    audit_csv = output_dir / f"seo-authority-consensus-scores-{report_date}.csv"
    terms_csv = output_dir / f"seo-consensus-terms-{report_date}.csv"
    map_csv = output_dir / f"seo-external-topical-map-{report_date}.csv"
    map_gexf = output_dir / f"seo-external-topical-map-{report_date}.gexf"
    evidence_json = output_dir / f"seo-authority-consensus-evidence-{report_date}.json"

    pd.DataFrame(audit_rows).to_csv(audit_csv, index=False)
    pd.DataFrame(term_rows).to_csv(terms_csv, index=False)
    pd.DataFrame(graph_edges).to_csv(map_csv, index=False)
    nx.write_gexf(graph, map_gexf)
    evidence_payload = {
        "schema_version": SCHEMA_VERSION,
        "semantic_mode": os.getenv("SEO_GRAPH_SEMANTIC_MODE", "embeddings"),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "repo_root": str(repo_root),
        "queries": queries,
        "plan": plan,
        "provenance": evidence.provenance,
        "costs": evidence.costs,
        "errors": evidence.errors,
        "serp_results": evidence.serp_results,
        "backlinks": evidence.backlinks,
    }
    evidence_json.write_text(json.dumps(evidence_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    weak = sorted(audit_rows, key=lambda row: row["readiness_score"])
    low_external = sorted(audit_rows, key=lambda row: row["external_authority_score"])
    low_consensus = sorted(audit_rows, key=lambda row: row["consensus_score"])
    report = f"""# Site authority, relevance, and consensus audit

Date: {report_date}

## Scope and evidence

- Queries audited: {len(queries)}
- Live SERP snapshots: {len(evidence.serp_results)}
- Live dofollow backlinks sampled: {len(evidence.backlinks)}
- Actual paid cost: ${float(evidence.costs.get('actual_cost_usd') or 0):.6f}
- Internal PageRank is calculated only from Site's internal-link graph. It is not Google's PageRank.
- SERP consensus means recurrence across independent ranking domains. It is not proof that a factual claim is true.
- Unknown external evidence remains unknown; it is not converted into a positive score.

## Five-component readiness score

The readiness score preserves the component values instead of hiding them in one metric:

- 22% internal authority
- 24% topical relevance
- 22% external authority
- 20% consensus and source corroboration
- 12% distinctiveness

{markdown_table(audit_rows, ['query', 'owner_url', 'ownership_status', 'serp_alignment_status', 'internal_authority_score', 'topical_relevance_score', 'external_authority_score', 'consensus_score', 'distinctiveness_score', 'readiness_score', 'priority_action'], limit=30)}

## Canonical ownership review

`contested`, `gap_or_ambiguous`, and `inferred` owners require an editorial decision before link building or content expansion.

{markdown_table(audit_rows, ['query', 'owner_url', 'ownership_status', 'owner_selection_score', 'owner_margin', 'runner_up_url', 'serp_alignment_status', 'priority_action'], limit=30)}

## Lowest overall readiness

{markdown_table(weak, ['query', 'owner_url', 'readiness_score', 'missing_consensus_terms', 'direct_referring_domains'], limit=10)}

## External-authority gaps

{markdown_table(low_external, ['query', 'owner_url', 'external_authority_score', 'direct_referring_domains', 'root_referring_domains', 'excluded_spam_backlinks'], limit=10)}

## Consensus and corroboration gaps

{markdown_table(low_consensus, ['query', 'owner_url', 'serp_consensus_coverage', 'source_corroboration_score', 'consensus_score', 'missing_consensus_terms'], limit=10)}

## Strongest recurring external terms

{markdown_table(term_rows, ['query', 'term', 'supporting_domain_count', 'serp_domain_count', 'domain_consensus', 'owner_covers_term', 'supporting_domains'], limit=40)}

## Interpretation rules

1. Improve relevance or ownership before adding links to a mismatched page.
2. Use internal PageRank to distribute site authority, not as a proxy for external reputation.
3. Pursue relevant editorial links to the canonical owner, not indiscriminate domain-level link volume.
4. Cover high-consensus subtopics when they help the reader, then add first-party evidence, drills, media, visuals, or interactions.
5. Validate factual claims with primary sources even when every ranking competitor repeats the same claim.

## Artifacts

- `{audit_csv.name}`
- `{terms_csv.name}`
- `{map_csv.name}`
- `{map_gexf.name}`
- `{evidence_json.name}`
"""
    if evidence.errors:
        report += "\n## Collection limitations\n\n" + "\n".join(
            f"- {item.get('endpoint', 'audit')}: {item.get('message') or item.get('type') or item}"
            for item in evidence.errors
        ) + "\n"
    report_path.write_text(report, encoding="utf-8")
    return {
        "report": report_path,
        "scores_csv": audit_csv,
        "terms_csv": terms_csv,
        "map_csv": map_csv,
        "map_gexf": map_gexf,
        "evidence_json": evidence_json,
    }


def main() -> int:
    args = parse_args()
    repo_root = (args.repo_root or SCRIPT_REPO_ROOT).resolve()
    build.configure_workspace(repo_root, args.config)
    output_dir = (args.output_dir or repo_root / "research").resolve()
    report_date = args.report_date or date.today().isoformat()
    queries = list(dict.fromkeys(normalize_text(item) for item in (args.query or DEFAULT_QUERIES) if normalize_text(item)))
    queries = queries[: args.query_limit]
    validate_args(args, queries)
    if not build.SITE_DOMAIN:
        raise SystemExit("Configure site_domain in seo-graph.json before auditing authority.")
    plan = paid_plan(queries, args.backlinks_limit, args.budget_usd)
    print(json.dumps({"mode": "paid" if args.enable_paid else "dry_run", "plan": plan}, indent=2))
    if args.dry_run:
        return 0

    evidence = collect_evidence(args, queries, plan)
    dataset = build.build_dataset(repo_root, expansion_enabled=False)
    page_graph = analyze.build_page_graph(dataset)
    metrics = analyze.compute_page_metrics(dataset, page_graph)
    audit_rows, term_rows = audit_query_rows(repo_root, dataset, metrics, evidence, queries)
    graph, graph_edges = build_external_topical_map(audit_rows, term_rows, evidence.serp_results)
    outputs = write_outputs(
        output_dir, report_date, repo_root, queries, plan, evidence,
        audit_rows, term_rows, graph, graph_edges,
    )
    print(json.dumps({
        "schema_version": SCHEMA_VERSION,
        "query_count": len(queries),
        "serp_snapshot_count": len(evidence.serp_results),
        "backlink_count": len(evidence.backlinks),
        "actual_cost_usd": evidence.costs.get("actual_cost_usd", 0.0),
        "error_count": len(evidence.errors),
        "outputs": {key: str(path) for key, path in outputs.items()},
    }, indent=2))
    return 0 if evidence.serp_results else 2


if __name__ == "__main__":
    raise SystemExit(main())
