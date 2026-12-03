"""GSC-first SEO opportunity selection with optional, budgeted enrichment."""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from typing import TYPE_CHECKING
from urllib.parse import urlparse
import unicodedata

if TYPE_CHECKING:
    from .dataforseo_audit import DataForSEO


def normalize_keyword(value: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value or "")).strip().lower())


def normalize_domain(value: str) -> str:
    raw = str(value or "").strip().lower()
    parsed = urlparse(raw if "://" in raw else "https://" + raw)
    host = (parsed.hostname or "").rstrip(".")
    return host.removeprefix("www.")


SCHEMA_VERSION = "site-seo-opportunities/v1"
COMMERCIAL_TERMS = {
    "alternative", "alternatives", "best", "compare", "comparison", "cost",
    "price", "pricing", "review", "reviews", "trial", "versus", "vs",
}
STOPWORDS = {"a", "an", "and", "for", "in", "of", "the", "to", "with"}
ALLOWED_ACTIONS = {
    "protect-current-ranking", "improve-title-snippet",
    "strengthen-existing-landing-page", "refresh-article",
    "consolidate-cannibalizing-pages", "differentiate-page-intent",
    "improve-internal-links", "add-original-evidence", "create-new-content",
    "pursue-relevant-editorial-links", "remove-noindex-thin-archive",
    "investigate-indexing", "monitor-only",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def is_branded_query(query: str, brand_terms: Iterable[str] = ()) -> bool:
    normalized = normalize_keyword(query)
    return any(term in normalized for term in brand_terms)


def expected_ctr(position: float) -> float:
    """Coarse diagnostic benchmark; it is not a traffic forecast."""
    if position <= 3:
        return 0.10
    if position <= 5:
        return 0.06
    if position <= 10:
        return 0.03
    if position <= 15:
        return 0.015
    return 0.008


def cluster_key(query: str) -> str:
    tokens = []
    for raw in re.findall(r"[a-z0-9À-ÿ]+", normalize_keyword(query)):
        if raw in STOPWORDS:
            continue
        if len(raw) > 5 and raw.endswith("ing"):
            raw = raw[:-3]
        if len(raw) > 4 and raw.endswith("s"):
            raw = raw[:-1]
        tokens.append(raw)
    return " ".join(sorted(set(tokens))) or normalize_keyword(query)


def _weighted_position(rows: Iterable[Mapping[str, Any]]) -> float:
    rows = list(rows)
    impressions = sum(float(row.get("impressions", 0) or 0) for row in rows)
    if impressions:
        return sum(
            float(row.get("position", 0) or 0) * float(row.get("impressions", 0) or 0)
            for row in rows
        ) / impressions
    return min((float(row.get("position", 100) or 100) for row in rows), default=100.0)


def aggregate_query_pages(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        query = normalize_keyword(str(row.get("query") or ""))
        if query:
            grouped[query].append(row)

    output = []
    for query, query_rows in grouped.items():
        clicks = sum(float(row.get("clicks", 0) or 0) for row in query_rows)
        impressions = sum(float(row.get("impressions", 0) or 0) for row in query_rows)
        pages = sorted(({
            "url": str(row.get("page") or ""),
            "clicks": float(row.get("clicks", 0) or 0),
            "impressions": float(row.get("impressions", 0) or 0),
            "ctr": float(row.get("ctr", 0) or 0),
            "position": float(row.get("position", 0) or 0),
        } for row in query_rows), key=lambda item: (-item["impressions"], -item["clicks"], item["url"]))
        meaningful = [page for page in pages if page["impressions"] >= max(10, impressions * 0.1)]
        output.append({
            "query": query,
            "clicks": clicks,
            "impressions": impressions,
            "ctr": clicks / impressions if impressions else 0.0,
            "position": round(_weighted_position(query_rows), 2),
            "primary_page": pages[0]["url"] if pages else None,
            "pages": pages,
            "competing_page_count": len(meaningful),
            "cannibalization_signal": len(meaningful) > 1,
        })
    return output


def score_opportunity(row: Mapping[str, Any], topical_terms: Iterable[str] = ()) -> tuple[dict[str, int], list[str]]:
    impressions = float(row.get("impressions", 0) or 0)
    position = float(row.get("position", 100) or 100)
    ctr = float(row.get("ctr", 0) or 0)
    words = set(re.findall(r"[a-z0-9À-ÿ]+", normalize_keyword(str(row.get("query") or ""))))
    topical_terms = set(topical_terms)
    benchmark = expected_ctr(position)
    components = {
        "demand": 3 if impressions >= 2000 else 2 if impressions >= 500 else 1 if impressions >= 100 else 0,
        "ranking_proximity": 3 if 5 <= position <= 10 else 2 if position <= 15 else 1 if position <= 20 else 0,
        "ctr_gap": 3 if ctr <= benchmark * 0.35 else 2 if ctr <= benchmark * 0.65 else 1 if ctr < benchmark else 0,
        "business_relevance": 2 if words & COMMERCIAL_TERMS else 1 if words & topical_terms else 0,
        "cannibalization": 1 if row.get("cannibalization_signal") else 0,
        "decline": 1 if row.get("declining_signal") else 0,
        "indexability_evidence": 1 if row.get("index_status") == "observed_in_search_results" else 0,
        "existing_page_fit": 1 if row.get("owning_page_type") not in {"none", "archive"} else 0,
        "effort_feasibility": 0 if row.get("cannibalization_signal") else 1,
        "confidence_and_freshness": 1 if impressions >= 500 else 0,
        "intent_fit": 1 if (words & (COMMERCIAL_TERMS | topical_terms)) else 0,
        "external_search_demand": 0,
        "difficulty_feasibility": 0,
    }
    evidence = [
        f"{int(impressions):,} GSC impressions",
        f"average position {position:.1f}",
        f"CTR {ctr:.2%} versus coarse {benchmark:.1%} diagnostic benchmark",
    ]
    if row.get("cannibalization_signal"):
        evidence.append(f"{row.get('competing_page_count')} meaningful pages appear for the query")
    if row.get("declining_signal"):
        evidence.append("clicks or impressions declined at least 20% versus the prior window")
    return components, evidence


def choose_action(row: Mapping[str, Any]) -> str:
    if row.get("protected_top_five"):
        return "protect-current-ranking"
    if row.get("cannibalization_signal"):
        return "consolidate-cannibalizing-pages"
    if float(row.get("ctr", 0) or 0) < expected_ctr(float(row.get("position", 100) or 100)) * 0.65:
        return "improve-title-snippet"
    page = str(row.get("primary_page") or "")
    if "/compare/" in page or row.get("commercial_signal"):
        return "strengthen-existing-landing-page"
    if "/blog/" in page:
        return "refresh-article"
    return "create-new-content" if not page else "strengthen-existing-landing-page"


def page_type(url: Optional[str]) -> str:
    path = str(url or "").lower()
    if "/compare/" in path:
        return "comparison"
    if "/blog/" in path:
        return "article"
    if any(token in path for token in ("/tag/", "/series/", "/category/")):
        return "archive"
    if path:
        return "landing_page"
    return "none"


def action_steps(action: str) -> list[str]:
    return {
        "improve-title-snippet": [
            "Align the title and opening answer with the exact query intent.",
            "Strengthen relevant internal links from indexed hubs without creating a competing page.",
        ],
        "consolidate-cannibalizing-pages": [
            "Assign one distinct intent to each competing page and choose the primary owner.",
            "Merge, redirect, or retarget pages that genuinely duplicate the same intent.",
        ],
        "strengthen-existing-landing-page": [
            "Compare the owning page with the dominant top-five page type and close material intent gaps.",
            "Add clear internal links from relevant indexed articles and hubs.",
        ],
        "refresh-article": [
            "Refresh the existing article around its current query ownership.",
            "Add differentiated evidence, clearer answers, and relevant internal links.",
        ],
        "create-new-content": [
            "Confirm no existing site page can own this intent before creating a page.",
        ],
        "protect-current-ranking": [
            "Avoid disruptive rewrites; monitor CTR, ranking movement, and competing site pages.",
        ],
    }.get(action, ["Review the evidence before changing the owning page."])


def shortlist_opportunities(
    current_rows: Iterable[Mapping[str, Any]],
    previous_rows: Iterable[Mapping[str, Any]] = (),
    *,
    min_impressions: int = 50,
    min_position: float = 5.0,
    max_position: float = 20.0,
    max_keywords: int = 20,
    include_branded: bool = False,
    brand_terms: Iterable[str] = (),
    topical_terms: Iterable[str] = (),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    prior = {row["query"]: row for row in aggregate_query_pages(previous_rows)}
    skipped: list[dict[str, Any]] = []
    scored = []
    for row in aggregate_query_pages(current_rows):
        query = row["query"]
        previous = prior.get(query, {})
        prior_clicks = float(previous.get("clicks", 0) or 0)
        prior_impressions = float(previous.get("impressions", 0) or 0)
        row["previous"] = {
            "clicks": prior_clicks, "impressions": prior_impressions,
            "position": previous.get("position"),
        }
        row["declining_signal"] = bool(
            (prior_clicks >= 5 and row["clicks"] <= prior_clicks * 0.8)
            or (prior_impressions >= 50 and row["impressions"] <= prior_impressions * 0.8)
        )
        row["commercial_signal"] = bool(set(query.split()) & COMMERCIAL_TERMS)
        row["search_intent"] = "commercial" if row["commercial_signal"] else "informational"
        row["recommended_owning_page"] = row["primary_page"]
        row["competing_site_pages"] = [page["url"] for page in row["pages"]]
        row["ranking_trend"] = {
            "position_change": (
                round(float(previous["position"]) - row["position"], 2)
                if previous.get("position") is not None else None
            ),
            "click_change": row["clicks"] - prior_clicks if previous else None,
            "impression_change": row["impressions"] - prior_impressions if previous else None,
        }
        # A query/page row with impressions is direct evidence that Google showed
        # the URL. This is not a substitute for URL Inspection.
        row["index_status"] = "observed_in_search_results"
        row["owning_page_type"] = page_type(row["primary_page"])
        row["content_gap"] = "not_assessed_without_serp"
        row["internal_link_gap"] = "review_required"
        row["backlink_gap"] = "not_checked"
        row["repeated_competitors"] = []
        row["dataforseo"] = {
            "search_volume": None, "keyword_difficulty": None,
            "search_intent": None, "serp_features": [],
            "dominant_top_five_page_type": None,
        }
        if is_branded_query(query, brand_terms) and not include_branded:
            skipped.append({"query": query, "reason": "branded_query"})
            continue
        if row["impressions"] < min_impressions:
            skipped.append({"query": query, "reason": "below_impression_threshold"})
            continue
        if row["position"] > max_position:
            skipped.append({"query": query, "reason": "outside_position_window"})
            continue
        top_exception = (
            row["ctr"] < expected_ctr(row["position"]) * 0.65
            or row["cannibalization_signal"] or row["declining_signal"] or row["commercial_signal"]
        )
        row["protected_top_five"] = row["position"] < 5 and not top_exception
        if row["position"] < 5:
            if row["protected_top_five"]:
                skipped.append({
                    "query": query, "reason": "protected_top_ranking",
                    "position": row["position"], "impressions": row["impressions"],
                    "ctr": row["ctr"], "primary_page": row["primary_page"],
                    "action": "protect-current-ranking", "priority": "Monitor",
                })
                continue
        elif row["position"] < min_position:
            skipped.append({"query": query, "reason": "outside_position_window"})
            continue
        components, evidence = score_opportunity(row, topical_terms)
        row["score"] = {"total": sum(components.values()), "components": components, "max": 21}
        row["evidence"] = evidence
        row["action"] = choose_action(row)
        row["priority"] = "P1" if row["score"]["total"] >= 14 else "P2" if row["score"]["total"] >= 9 else "P3"
        row["expected_impact"] = "high" if row["score"]["total"] >= 14 else "medium" if row["score"]["total"] >= 9 else "low"
        row["confidence"] = "high" if row["impressions"] >= 500 else "medium"
        row["effort"] = "high" if row["cannibalization_signal"] else "medium"
        row["recommended_steps"] = action_steps(row["action"])
        row["cluster_key"] = cluster_key(query)
        scored.append(row)

    scored.sort(key=lambda row: (-row["score"]["total"], -row["impressions"], row["query"]))
    selected: list[dict[str, Any]] = []
    clusters: dict[str, dict[str, Any]] = {}
    for row in scored:
        key = row["cluster_key"]
        if key in clusters:
            clusters[key]["query_variants"].append(row["query"])
            skipped.append({"query": row["query"], "reason": f"clustered_with:{clusters[key]['query']}"})
            continue
        row["query_variants"] = []
        clusters[key] = row
        if len(selected) < min(max_keywords, 20):
            selected.append(row)
        else:
            skipped.append({"query": row["query"], "reason": "shortlist_limit"})
    return selected, sorted(skipped, key=lambda row: (row["reason"], row["query"]))


def _merge_enrichment(
    opportunities: list[dict[str, Any]], overview: Mapping[str, Any],
    serp: Mapping[str, Any], target_domain: str,
) -> None:
    overview_by_query = {row.get("keyword"): row for row in overview.get("items", []) or []}
    serp_by_query = {row.get("keyword"): row for row in serp.get("results", []) or []}
    for row in opportunities:
        overview_data = overview_by_query.get(row["query"])
        serp_data = serp_by_query.get(row["query"])
        row["enrichment"] = {
            "keyword_overview": overview_data,
            "serp": serp_data,
        }
        if overview_data:
            row["dataforseo"].update({
                "search_volume": overview_data.get("search_volume"),
                "keyword_difficulty": overview_data.get("keyword_difficulty"),
                "search_intent": overview_data.get("search_intent"),
                "serp_features": overview_data.get("serp_features") or [],
            })
            row["search_intent"] = overview_data.get("search_intent") or row["search_intent"]
            volume = overview_data.get("search_volume")
            difficulty = overview_data.get("keyword_difficulty")
            row["score"]["components"]["external_search_demand"] = (
                2 if isinstance(volume, (int, float)) and volume >= 1000
                else 1 if isinstance(volume, (int, float)) and volume >= 100 else 0
            )
            row["score"]["components"]["difficulty_feasibility"] = (
                1 if isinstance(difficulty, (int, float)) and difficulty <= 40 else 0
            )
        if serp_data and serp_data.get("multiple_site_pages"):
            row["action"] = "consolidate-cannibalizing-pages"
        if serp_data:
            dominant = serp_data.get("dominant_top_five_page_type")
            row["dataforseo"]["dominant_top_five_page_type"] = dominant
            row["dataforseo"]["serp_features"] = serp_data.get("serp_features") or row["dataforseo"]["serp_features"]
            competitor_domains = [
                item.get("domain") for item in serp_data.get("organic_results", []) or []
                if item.get("domain") and normalize_domain(item.get("domain")) != normalize_domain(target_domain)
            ]
            row["top_competitors"] = list(dict.fromkeys(competitor_domains))[:5]
            row["content_gap"] = (
                f"Top-five intent is {dominant}; owning Site page is classified as {row['owning_page_type']}. "
                "Review section-level coverage before changing intent ownership."
            )
        row["score"]["total"] = sum(row["score"]["components"].values())
        row["priority"] = "P1" if row["score"]["total"] >= 14 else "P2" if row["score"]["total"] >= 9 else "P3"
        row["expected_impact"] = "high" if row["priority"] == "P1" else "medium" if row["priority"] == "P2" else "low"
        row["confidence"] = "high" if overview_data and serp_data else "medium"
        row["recommended_steps"] = action_steps(row["action"])

    domain_counts: dict[str, int] = defaultdict(int)
    for row in opportunities:
        for domain in set(row.get("top_competitors") or []):
            domain_counts[domain] += 1
    for row in opportunities:
        row["repeated_competitors"] = [
            domain for domain in row.get("top_competitors") or [] if domain_counts[domain] >= 2
        ]


class SEOOpportunityWorkflow:
    def __init__(self, gsc: Any, dataforseo: Optional[DataForSEO] = None) -> None:
        self.gsc = gsc
        self.dataforseo = dataforseo

    def run(
        self, *, days: int = 30, row_limit: int = 25000,
        min_impressions: int = 50, min_position: float = 5.0,
        max_position: float = 20.0, max_keywords: int = 20,
        location_code: Optional[int] = None, language_code: Optional[str] = None,
        device: Optional[str] = None, depth: int = 10, allow_deep: bool = False,
        dry_run: bool = True, include_backlinks: bool = False,
        target_domain: str = "",
        brand_terms: Iterable[str] = (), topical_terms: Iterable[str] = (),
    ) -> dict[str, Any]:
        gsc_data = self.gsc.get_query_page_performance(days=days, row_limit=row_limit)
        current = gsc_data.get("current") or {}
        previous = gsc_data.get("previous") or {}
        opportunities, skipped = shortlist_opportunities(
            current.get("rows") or [], previous.get("rows") or [],
            min_impressions=min_impressions, min_position=min_position,
            max_position=max_position, max_keywords=max_keywords, brand_terms=brand_terms, topical_terms=topical_terms,
        )
        for row in opportunities:
            row["evidence_sources"] = [{
                "source": "google_search_console",
                "start_date": current.get("start_date"),
                "end_date": current.get("end_date"),
                "metrics": ["clicks", "impressions", "ctr", "average_position", "query_page_ownership"],
            }]
            row["data_freshness"] = current.get("end_date")
        protected_top_five = [row for row in skipped if row.get("reason") == "protected_top_ranking"]
        keywords = [row["query"] for row in opportunities]
        backlink_candidates = [
            row for row in opportunities
            if row.get("commercial_signal") and row.get("priority") in {"P1", "P2"}
        ]
        backlink_limit = min(
            3,
            self.dataforseo.max_backlink_opportunities if self.dataforseo else 3,
        )
        backlink_count = min(backlink_limit, len(backlink_candidates)) if include_backlinks else 0
        plan = [
            {"endpoint": "keyword_overview", "pricing_key": "keyword_overview", "requests": 1 if keywords else 0, "units": len(keywords)},
            {"endpoint": "serp_live_advanced", "pricing_key": "serp_live_advanced", "requests": len(keywords), "units": len(keywords) * max(1, math.ceil(depth / 10))},
        ]
        if backlink_count:
            plan.append({"endpoint": "backlinks_referring_domains", "pricing_key": "backlinks_referring_domains", "requests": backlink_count, "units": backlink_count})

        provider_status = {
            "gsc": {"status": "ok", "source": "google_search_console"},
            "dataforseo": {"status": "not_configured", "reason": "client_not_initialized"},
        }
        cost_plan: dict[str, Any] = {"items": plan, "estimated_max_cost_usd": None, "missing_price_keys": []}
        plan_errors: list[dict[str, Any]] = []
        if self.dataforseo:
            cost_plan = self.dataforseo.estimate_plan(plan)
            config = self.dataforseo.public_config()
            provider_status["dataforseo"] = {
                "status": "dry_run" if dry_run else ("enabled" if config["paid_enabled_for_run"] else "disabled"),
                "credentials": config["credentials"],
                "paid_env_enabled": config["paid_env_enabled"],
                "paid_enabled_for_run": config["paid_enabled_for_run"],
            }
            if not dry_run:
                planned_requests = sum(int(row.get("requests", 0)) for row in plan)
                if cost_plan.get("missing_price_keys") or cost_plan.get("pricing_date_missing"):
                    plan_errors.append({
                        "type": "cost_estimate_unavailable",
                        "message": "Paid execution was blocked because the complete plan lacks dated price assumptions.",
                        "missing_price_keys": cost_plan.get("missing_price_keys") or [],
                    })
                elif not cost_plan.get("within_budget"):
                    plan_errors.append({
                        "type": "budget_exhausted",
                        "message": "Paid execution was blocked because the complete plan exceeds the configured budget.",
                        "estimated_max_cost_usd": cost_plan.get("estimated_max_cost_usd"),
                        "budget_usd": self.dataforseo.budget_usd,
                    })
                if planned_requests > self.dataforseo.max_requests:
                    plan_errors.append({
                        "type": "request_limit",
                        "message": "Paid execution was blocked because the complete plan exceeds the per-run request limit.",
                        "planned_requests": planned_requests,
                        "max_requests": self.dataforseo.max_requests,
                    })
                if plan_errors:
                    provider_status["dataforseo"]["status"] = "blocked_by_plan"

        overview: dict[str, Any] = {"items": [], "errors": []}
        serp: dict[str, Any] = {"results": [], "errors": []}
        backlink_results = []
        if keywords and self.dataforseo and not dry_run and not plan_errors:
            overview = self.dataforseo.keyword_overview(keywords, location_code=location_code, language_code=language_code)
            serp = self.dataforseo.serp_batch(
                keywords, target_domain=target_domain, location_code=location_code,
                language_code=language_code, device=device, depth=depth,
                allow_deep=allow_deep, use_fallback=False,
            )
            _merge_enrichment(opportunities, overview, serp, target_domain)
            for row in opportunities:
                overview_provenance = ((row.get("enrichment") or {}).get("keyword_overview") or {}).get("provenance")
                serp_provenance = ((row.get("enrichment") or {}).get("serp") or {}).get("provenance")
                if overview_provenance:
                    row["evidence_sources"].append(overview_provenance)
                if serp_provenance:
                    row["evidence_sources"].append(serp_provenance)
            for row in backlink_candidates[:backlink_count]:
                serp_item = (row.get("enrichment") or {}).get("serp") or {}
                competitor_url = next((item.get("url") for item in serp_item.get("organic_results", []) or [] if normalize_domain(item.get("domain") or "") != normalize_domain(target_domain)), None)
                if competitor_url:
                    backlink = self.dataforseo.referring_domains(competitor_url, limit=25)
                    row["backlink_gap"] = {
                        "status": "checked", "competitor_target": competitor_url,
                        "result": backlink,
                    }
                    backlink_results.append({"query": row["query"], "target": competitor_url, "result": backlink})

        costs = self.dataforseo.cost_summary() if self.dataforseo else {
            "budget_usd": 0.0, "estimated_committed_usd": 0.0,
            "actual_cost_usd": 0.0, "request_count": 0,
        }
        costs["plan"] = cost_plan
        errors = plan_errors + list(overview.get("errors") or []) + list(serp.get("errors") or [])
        if errors and not dry_run and not plan_errors:
            provider_status["dataforseo"]["status"] = "partial_or_unavailable"
        return {
            "schema_version": SCHEMA_VERSION, "generated_at": utc_now(),
            "mode": "dry-run" if dry_run else "run",
            "settings": {
                "days": days, "row_limit": row_limit, "min_impressions": min_impressions,
                "position_window": [min_position, max_position], "max_keywords": min(max_keywords, 20),
                "location_code": location_code or (self.dataforseo.location_code if self.dataforseo else None),
                "language_code": language_code or (self.dataforseo.language_code if self.dataforseo else None),
                "device": device or (self.dataforseo.device if self.dataforseo else None),
                "serp_depth": depth, "include_backlinks": include_backlinks,
            },
            "gsc_periods": {
                "current": {key: current.get(key) for key in ("start_date", "end_date")},
                "previous": {key: previous.get(key) for key in ("start_date", "end_date")},
            },
            "provider_status": provider_status,
            "summary": {
                "gsc_query_page_rows": len(current.get("rows") or []),
                "selected_keywords": len(opportunities), "skipped_keywords": len(skipped),
                "protected_top_five": len(protected_top_five),
                "planned_paid_requests": sum(int(row.get("requests", 0)) for row in plan),
            },
            "protected_top_five": protected_top_five,
            "opportunities": opportunities, "skipped": skipped, "paid_plan": plan,
            "costs": costs, "backlink_results": backlink_results, "errors": errors,
        }


def render_markdown(report: Mapping[str, Any]) -> str:
    current = (report.get("gsc_periods") or {}).get("current") or {}
    previous = (report.get("gsc_periods") or {}).get("previous") or {}
    costs = report.get("costs") or {}
    cost_plan = costs.get("plan") or {}
    estimate = cost_plan.get("estimated_max_cost_usd")
    opportunities = report.get("opportunities") or []
    summary = report.get("summary") or {}
    lines = [
        "# SEO Opportunities", "", "## Executive summary", "",
        f"- Generated: {report.get('generated_at')}", f"- Mode: {report.get('mode')}",
        f"- Selected: {summary.get('selected_keywords', 0)} of {summary.get('gsc_query_page_rows', 0)} GSC query/page rows",
        f"- Protected top-five queries: {summary.get('protected_top_five', 0)}",
        f"- Planned paid requests: {summary.get('planned_paid_requests', 0)}",
        "", "## Data sources and exact date windows", "",
        f"- GSC current: {current.get('start_date')} through {current.get('end_date')} (final data)",
        f"- GSC comparison: {previous.get('start_date')} through {previous.get('end_date')}",
    ]
    for provider, status in sorted((report.get("provider_status") or {}).items()):
        lines.append(f"- {provider}: {status.get('status')}")
    lines.extend([
        "", "## Cost summary", "",
        f"- Actual DataForSEO cost: ${float(costs.get('actual_cost_usd', 0) or 0):.6f}",
        f"- Estimated maximum: {('$' + format(float(estimate), '.6f')) if estimate is not None else 'unavailable (configure dated price assumptions)'}",
        f"- Budget: ${float(costs.get('budget_usd', 0) or 0):.6f}",
        f"- Paid requests made: {costs.get('request_count', 0)}",
        "- Planned enrichment:",
    ])
    for item in report.get("paid_plan") or []:
        lines.append(f"  - {item.get('endpoint')}: {item.get('requests')} request(s), {item.get('units')} estimated billable unit(s)")
    missing = cost_plan.get("missing_price_keys") or []
    if missing:
        lines.append(f"- Cost estimate blocked until configured: {', '.join(missing)}")
    if cost_plan.get("pricing_date_missing"):
        lines.append("- Price assumptions are undated and cannot authorize paid requests.")

    lines.extend(["", "## Protected top-five keywords", ""])
    protected = report.get("protected_top_five") or []
    if not protected:
        lines.append("- None in this window.")
    for row in protected:
        lines.append(f"- {row.get('query')}: position {float(row.get('position', 0)):.1f}, {int(row.get('impressions', 0)):,} impressions — protect and monitor")

    lines.extend(["", "## Highest-priority opportunities", ""])
    if not opportunities:
        lines.append("- No qualifying GSC opportunities in this window.")
    for row in opportunities:
        score = row.get("score") or {}
        lines.extend([
            f"### {row.get('priority')} — {row.get('query')}", "",
            f"- Action: `{row.get('action')}`", f"- Page: {row.get('primary_page') or 'No clear page'}",
            f"- GSC: {int(row.get('impressions', 0)):,} impressions, {int(row.get('clicks', 0)):,} clicks, {float(row.get('ctr', 0)):.2%} CTR, position {float(row.get('position', 0)):.1f}",
            f"- Score: {score.get('total')}/{score.get('max')} — " + ", ".join(f"{key}={value}" for key, value in (score.get("components") or {}).items()),
            f"- Impact / confidence / effort: {row.get('expected_impact')} / {row.get('confidence')} / {row.get('effort')}",
            f"- Evidence: {'; '.join(row.get('evidence') or [])}", "",
        ])

    lines.extend(["## Cannibalization and intent ownership", ""])
    cannibalized = [row for row in opportunities if row.get("cannibalization_signal")]
    if not cannibalized:
        lines.append("- No material query/page split in the shortlist.")
    for row in cannibalized:
        lines.append(f"- {row.get('query')}: {row.get('competing_page_count')} pages — {', '.join(row.get('competing_site_pages') or [])}")

    lines.extend(["", "## Competitor and SERP gaps", ""])
    enriched = [row for row in opportunities if (row.get("enrichment") or {}).get("serp")]
    if not enriched:
        lines.append("- Not assessed in dry-run or GSC-only mode.")
    for row in enriched:
        lines.append(f"- {row.get('query')}: {row.get('content_gap')}; repeated competitors: {', '.join(row.get('repeated_competitors') or []) or 'none across shortlist'}")

    lines.extend(["", "## Internal-link opportunities", ""])
    if not opportunities:
        lines.append("- None selected.")
    for row in opportunities:
        lines.append(f"- {row.get('query')}: {row.get('internal_link_gap')} — strengthen links to {row.get('recommended_owning_page') or 'the confirmed owning page'}")

    lines.extend(["", "## Backlink opportunities", ""])
    backlinks = report.get("backlink_results") or []
    if not backlinks:
        lines.append("- Not checked; backlink analysis is opt-in and capped at three opportunities.")
    for row in backlinks:
        lines.append(f"- {row.get('query')}: competitor target {row.get('target')}")

    lines.extend(["", "## Recommended action queue", ""])
    if not opportunities:
        lines.append("- No actions generated.")
    for index, row in enumerate(opportunities, 1):
        lines.append(f"{index}. [{row.get('priority')}] `{row.get('action')}` for {row.get('query')} → {row.get('recommended_owning_page') or 'confirm owner'}")
        for step in row.get("recommended_steps") or []:
            lines.append(f"   - {step}")

    lines.extend(["", "## Skipped opportunities and reasons", ""])
    reason_counts: dict[str, int] = defaultdict(int)
    for row in report.get("skipped") or []:
        reason_counts[str(row.get("reason")).split(":", 1)[0]] += 1
    if not reason_counts:
        lines.append("- None")
    for reason, count in sorted(reason_counts.items()):
        lines.append(f"- {reason}: {count}")
    lines.extend(["", "## Limitations and unavailable data", ""])
    if report.get("mode") == "dry-run":
        lines.append("- DataForSEO enrichment was planned but not executed; actual paid cost is $0.")
    if missing:
        lines.append("- Estimated paid cost is unavailable until dated endpoint price assumptions are configured.")
    elif cost_plan.get("pricing_date_missing"):
        lines.append("- The estimate is not eligible for paid execution until DATAFORSEO_PRICING_AS_OF is configured.")
    if report.get("errors"):
        for error in report.get("errors") or []:
            lines.append(f"- {error.get('type')}: {error.get('message')}")
    if not report.get("errors") and report.get("mode") != "dry-run" and not missing:
        lines.append("- No provider limitations were reported.")
    return "\n".join(lines) + "\n"


def write_report(report: Mapping[str, Any], markdown_path: Path, json_path: Path) -> None:
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.write_text(render_markdown(report), encoding="utf-8")
    json_path.write_text(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
