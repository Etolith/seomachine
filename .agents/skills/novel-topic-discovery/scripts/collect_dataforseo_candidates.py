#!/usr/bin/env python3
"""Collect a bounded, cost-planned DataForSEO candidate set for local scoring."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any, Iterable

from dotenv import load_dotenv


ROOT = Path.cwd()
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "seo-machine/data_sources/modules"))

from dataforseo_audit import DataForSEO, dedupe_keywords, normalize_domain


SEED_TERMS = set()

FAMILY_STOPWORDS = {
    "a", "an", "are", "do", "does", "how", "in", "is", "of", "say",
    "the", "to", "what", "where", "which", "you",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Collect bounded DataForSEO discovery candidates.")
    parser.add_argument("--seed", action="append", required=True, help="Repeat for up to 20 seed questions or topics.")
    parser.add_argument("--location-code", type=int, default=None)
    parser.add_argument("--language-code", default=None)
    parser.add_argument("--ideas-limit", type=int, default=100)
    parser.add_argument("--suggestion-seeds", type=int, default=1)
    parser.add_argument("--suggestions-limit", type=int, default=50)
    parser.add_argument("--related-seeds", type=int, default=1)
    parser.add_argument("--related-limit", type=int, default=50)
    parser.add_argument("--serp-count", type=int, default=10)
    parser.add_argument("--max-candidates", type=int, default=100)
    parser.add_argument("--budget-usd", type=float, default=0.0)
    parser.add_argument("--max-requests", type=int, default=25)
    parser.add_argument("--pricing-as-of", default=None)
    parser.add_argument("--estimate-keyword-ideas-usd", type=float, default=None)
    parser.add_argument("--estimate-keyword-suggestions-usd", type=float, default=None)
    parser.add_argument("--estimate-related-keywords-usd", type=float, default=None)
    parser.add_argument("--estimate-serp-live-advanced-usd", type=float, default=None)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Plan only; this is the default.")
    mode.add_argument("--enable-paid", action="store_true")
    parser.add_argument("--output", type=Path, default=None)
    return parser.parse_args()


def load_environment() -> None:
    for path in (ROOT / ".env", ROOT / "config" / ".env"):
        if path.is_file():
            load_dotenv(path, override=False)


def configured_estimates(args: argparse.Namespace) -> dict[str, float]:
    pairs = {
        "keyword_ideas": args.estimate_keyword_ideas_usd,
        "keyword_suggestions": args.estimate_keyword_suggestions_usd,
        "related_keywords": args.estimate_related_keywords_usd,
        "serp_live_advanced": args.estimate_serp_live_advanced_usd,
    }
    return {key: value for key, value in pairs.items() if value is not None}


def validate(args: argparse.Namespace, seeds: list[str]) -> None:
    if not 1 <= len(seeds) <= 20:
        raise ValueError("Provide between 1 and 20 unique seeds.")
    for name in ("ideas_limit", "suggestions_limit", "related_limit", "max_candidates"):
        if not 1 <= int(getattr(args, name)) <= 1000:
            raise ValueError(f"--{name.replace('_', '-')} must be between 1 and 1000.")
    if not 0 <= args.suggestion_seeds <= len(seeds):
        raise ValueError("--suggestion-seeds must be between 0 and the unique seed count.")
    if not 0 <= args.related_seeds <= len(seeds):
        raise ValueError("--related-seeds must be between 0 and the unique seed count.")
    if not 0 <= args.serp_count <= 20:
        raise ValueError("--serp-count must be between 0 and 20.")
    if args.enable_paid and args.budget_usd <= 0:
        raise ValueError("Paid execution requires a positive --budget-usd.")


def plan(args: argparse.Namespace, seeds: list[str]) -> list[dict[str, Any]]:
    return [
        {"endpoint": "keyword_ideas", "pricing_key": "keyword_ideas", "requests": 1, "units": 1,
         "max_items": args.ideas_limit},
        {"endpoint": "keyword_suggestions", "pricing_key": "keyword_suggestions",
         "requests": args.suggestion_seeds, "units": args.suggestion_seeds,
         "max_items_per_request": args.suggestions_limit},
        {"endpoint": "related_keywords", "pricing_key": "related_keywords",
         "requests": args.related_seeds, "units": args.related_seeds,
         "max_items_per_request": args.related_limit},
        {"endpoint": "serp_live_advanced", "pricing_key": "serp_live_advanced",
         "requests": args.serp_count, "units": args.serp_count, "depth": 10},
    ]


def keyword_from_item(item: dict[str, Any]) -> str:
    data = item.get("keyword_data") if isinstance(item.get("keyword_data"), dict) else item
    return re.sub(r"\s+", " ", str(data.get("keyword") or item.get("keyword") or "")).strip().lower()


def keyword_info(item: dict[str, Any]) -> dict[str, Any]:
    data = item.get("keyword_data") if isinstance(item.get("keyword_data"), dict) else item
    return dict(data.get("keyword_info") or item.get("keyword_info") or {})


def search_intent(item: dict[str, Any]) -> str | None:
    data = item.get("keyword_data") if isinstance(item.get("keyword_data"), dict) else item
    intent = dict(data.get("search_intent_info") or item.get("search_intent_info") or {})
    return intent.get("main_intent")


def provisional_score(item: dict[str, Any]) -> tuple[float, float, str]:
    keyword = keyword_from_item(item)
    tokens = {
        token
        for token in re.findall(r"[a-z]+", keyword)
    }
    relevance = min(1.0, 0.25 + 0.18 * len(tokens & SEED_TERMS))
    volume = float(keyword_info(item).get("search_volume") or 0)
    demand_signal = min(1.0, math.log10(volume + 1) / 5)
    score = relevance * 0.82 + demand_signal * 0.18
    return score, volume, keyword


def serp_family_tokens(keyword: str) -> set[str]:
    raw_tokens = set(re.findall(r"[a-z]+", keyword.lower()))
    tokens = {
        token
        for token in raw_tokens
        if token not in FAMILY_STOPWORDS
    }
    return tokens


def select_diverse_serp_keywords(candidates: Iterable[dict[str, Any]], limit: int) -> list[str]:
    if limit <= 0:
        return []
    selected: list[str] = []
    families: list[set[str]] = []
    for candidate in candidates:
        keyword = str(candidate.get("candidate") or "").strip()
        family = serp_family_tokens(keyword)
        if not keyword or not family:
            continue
        if any(family == existing for existing in families):
            continue
        selected.append(keyword)
        families.append(family)
        if len(selected) >= limit:
            break
    return selected


def normalize_item(item: dict[str, Any], endpoint: str) -> dict[str, Any] | None:
    keyword = keyword_from_item(item)
    if len(keyword) < 2:
        return None
    info = keyword_info(item)
    trend = dict(info.get("search_volume_trend") or {})
    provenance = dict(item.get("provenance") or {})
    return {
        "candidate": keyword,
        "track": "search-demand",
        "source": f"dataforseo:{endpoint}",
        "collected_at": provenance.get("request_timestamp") or date.today().isoformat(),
        "search_volume": info.get("search_volume"),
        "growth_pct": trend.get("yearly"),
        "search_intent": search_intent(item),
        "provenance": provenance,
        "notes": f"Discovered through DataForSEO {endpoint.replace('_', ' ')}; novelty requires manual validation.",
    }


def serp_weakness(result: dict[str, Any]) -> float:
    organic = list(result.get("organic_results") or [])[:10]
    if not organic:
        return 0.0
    community_or_video = sum(row.get("page_type") in {"community_discussion", "video"} for row in organic[:5])
    mixed = result.get("dominant_top_five_page_type") == "mixed_intent"
    if community_or_video >= 2:
        return 0.65
    if mixed:
        return 0.55
    return 0.35


def merge_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for row in rows:
        keyword = str(row.get("candidate") or "")
        if not keyword:
            continue
        if keyword not in merged:
            merged[keyword] = row
            continue
        current = merged[keyword]
        current["search_volume"] = max(float(current.get("search_volume") or 0), float(row.get("search_volume") or 0)) or None
        current["growth_pct"] = current.get("growth_pct") if current.get("growth_pct") is not None else row.get("growth_pct")
        current["search_intent"] = current.get("search_intent") or row.get("search_intent")
        existing = current.get("provenance")
        provenances = existing if isinstance(existing, list) else [existing] if isinstance(existing, dict) else []
        incoming = row.get("provenance")
        if isinstance(incoming, dict) and incoming not in provenances:
            provenances.append(incoming)
        current["provenance"] = provenances
    return list(merged.values())


def print_plan(cost_plan: dict[str, Any], request_plan: list[dict[str, Any]], args: argparse.Namespace) -> None:
    print(f"mode: {'paid' if args.enable_paid else 'dry-run'}")
    print(f"pricing_as_of: {cost_plan.get('pricing_as_of') or 'missing'}")
    print(f"budget_usd: {args.budget_usd:.6f}")
    for row in cost_plan.get("items") or request_plan:
        print(
            f"planned_endpoint: {row.get('endpoint')} requests={row.get('requests')} "
            f"units={row.get('units')} estimated_max_cost_usd={row.get('estimated_max_cost_usd')}"
        )
    print(f"planned_requests: {sum(int(row.get('requests') or 0) for row in request_plan)}")
    print(f"estimated_max_cost_usd: {cost_plan.get('estimated_max_cost_usd')}")
    print(f"within_budget: {cost_plan.get('within_budget')}")


def main() -> int:
    args = parse_args()
    load_environment()
    seeds = dedupe_keywords(args.seed)
    try:
        validate(args, seeds)
        SEED_TERMS.update(token for seed in seeds for token in re.findall(r"[a-z]+", seed.lower()) if token not in FAMILY_STOPWORDS)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    client = DataForSEO(
        allow_paid=args.enable_paid,
        budget_usd=args.budget_usd,
        max_requests=args.max_requests,
        pricing_estimates=configured_estimates(args),
        pricing_as_of=args.pricing_as_of,
    )
    request_plan = plan(args, seeds)
    cost_plan = client.estimate_plan(request_plan)
    print_plan(cost_plan, request_plan, args)
    if not args.enable_paid:
        return 0
    if not client.paid_enabled:
        raise SystemExit("Paid setup blocked: DATAFORSEO_LOGIN, DATAFORSEO_PASSWORD and DATAFORSEO_PAID_ENABLED=true are required")
    if not cost_plan.get("within_budget"):
        print("paid_execution: blocked_by_cost_plan")
        return 2
    planned_requests = sum(int(row.get("requests") or 0) for row in request_plan)
    if planned_requests > client.max_requests:
        print(f"paid_execution: blocked_by_request_limit planned={planned_requests} max={client.max_requests}")
        return 2

    responses: list[tuple[str, dict[str, Any]]] = []
    responses.append(("keyword_ideas", client.keyword_ideas(
        seeds, limit=args.ideas_limit,
        location_code=args.location_code, language_code=args.language_code,
    )))
    if args.suggestion_seeds:
        responses.append(("keyword_suggestions", client.keyword_suggestions(
            seeds[:args.suggestion_seeds], limit=args.suggestions_limit,
            location_code=args.location_code, language_code=args.language_code,
        )))
    if args.related_seeds:
        responses.append(("related_keywords", client.related_keywords(
            seeds[:args.related_seeds], limit=args.related_limit,
            location_code=args.location_code, language_code=args.language_code,
        )))

    normalized = []
    errors = []
    for endpoint, response in responses:
        errors.extend({**row, "endpoint": endpoint} for row in response.get("errors") or [])
        for item in response.get("items") or []:
            row = normalize_item(item, endpoint)
            if row:
                normalized.append(row)
    candidates = merge_rows(normalized)
    candidates.sort(
        key=lambda row: provisional_score({"keyword": row["candidate"], "keyword_info": {"search_volume": row.get("search_volume")}}),
        reverse=True,
    )
    candidates = candidates[:args.max_candidates]

    serp_keywords = select_diverse_serp_keywords(candidates, args.serp_count)
    serp = client.serp_batch(
        serp_keywords, target_domain=os.getenv("COMPANY_DOMAIN", ""),
        location_code=args.location_code, language_code=args.language_code,
        depth=10, use_fallback=False,
    ) if serp_keywords else {"results": [], "errors": []}
    errors.extend({**row, "endpoint": "serp_live_advanced"} for row in serp.get("errors") or [])
    by_keyword = {str(row.get("keyword")): row for row in serp.get("results") or []}
    for candidate in candidates:
        snapshot = by_keyword.get(candidate["candidate"])
        if not snapshot:
            continue
        candidate["serp_weakness"] = serp_weakness(snapshot)
        candidate["dimension_statuses"] = {"serp_weakness": "inferred"}
        candidate["source_url"] = next((row.get("url") for row in snapshot.get("organic_results") or [] if row.get("url")), None)
        candidate["provenance"] = list(candidate["provenance"] if isinstance(candidate["provenance"], list) else [candidate["provenance"]])
        if snapshot.get("provenance"):
            candidate["provenance"].append(snapshot["provenance"])
        candidate["serp_snapshot"] = {
            "dominant_top_five_page_type": snapshot.get("dominant_top_five_page_type"),
            "serp_features": snapshot.get("serp_features") or [],
            "top_results": [
                {key: row.get(key) for key in ("organic_rank", "absolute_rank", "url", "domain", "title", "page_type", "freshness")}
                for row in (snapshot.get("organic_results") or [])[:10]
            ],
        }

    output = args.output or ROOT / "research" / f"dataforseo-discovery-candidates-{date.today().isoformat()}.json"
    if not output.is_absolute():
        output = ROOT / output
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "schema_version": "site-dataforseo-discovery/v1",
        "generated_at": date.today().isoformat(),
        "settings": {
            "seeds": seeds, "location_code": args.location_code or client.location_code,
            "language_code": args.language_code or client.language_code,
            "ideas_limit": args.ideas_limit, "suggestion_seeds": args.suggestion_seeds,
            "suggestions_limit": args.suggestions_limit, "related_seeds": args.related_seeds,
            "related_limit": args.related_limit, "serp_count": args.serp_count,
        },
        "paid_plan": request_plan,
        "costs": {**client.cost_summary(), "plan": cost_plan},
        "errors": errors,
        "candidates": candidates,
    }
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"output: {output}")
    print(f"candidate_count: {len(candidates)}")
    print(f"serp_result_count: {len(serp.get('results') or [])}")
    print(f"actual_cost_usd: {client.actual_cost_usd:.6f}")
    print(f"error_count: {len(errors)}")
    return 0 if not errors else 2


if __name__ == "__main__":
    raise SystemExit(main())
