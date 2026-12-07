#!/usr/bin/env python3
"""Discover and verify third-party pages that mention a brand without linking to it."""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
import unicodedata
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import unquote, urljoin, urlparse

import requests
from dotenv import load_dotenv


REPO_ROOT = Path.cwd().resolve()
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "seo-machine/data_sources/modules"))

from dataforseo_audit import DataForSEO, normalize_domain, normalize_url  # noqa: E402


SERP_PRICE_PER_TEN_RESULTS_USD = 0.002
PRICING_AS_OF = "2026-08-13"
SCHEMA = "site-unlinked-brand-mentions/v1"
DEFAULT_CONTEXT_TERMS = ("review",)
SOCIAL_DOMAINS = {
    "bsky.app",
    "facebook.com",
    "instagram.com",
    "linkedin.com",
    "mastodon.social",
    "pinterest.com",
    "reddit.com",
    "threads.net",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "youtube.com",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--brand", required=True, help="Exact brand name to find, for example Example Brand")
    parser.add_argument("--site-domain", required=True, help="Canonical brand domain, for example example.com")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Show query and cost plan without paid calls or crawling")
    mode.add_argument("--enable-paid", action="store_true", help="Run budgeted DataForSEO discovery and live verification")
    mode.add_argument("--from-serp-json", type=Path, help="Verify URLs from an existing normalized SERP response")
    mode.add_argument("--urls-file", type=Path, help="Verify newline-delimited candidate URLs without DataForSEO")
    parser.add_argument("--pricing-as-of")
    parser.add_argument("--serp-price-usd", type=float, help="Approved price per ten SERP results")
    parser.add_argument("--budget-usd", type=float, default=0.0, help="Hard DataForSEO budget for this run")
    parser.add_argument("--broad-depth", type=int, default=100, help="Depth for the exact-brand query, 10-200")
    parser.add_argument("--context-depth", type=int, default=20, help="Depth for contextual exact-brand queries, 10-200")
    parser.add_argument("--context-terms", nargs="*", default=list(DEFAULT_CONTEXT_TERMS))
    parser.add_argument("--location-code", type=int, default=2840)
    parser.add_argument("--language-code", default="en")
    parser.add_argument("--max-candidates", type=int, default=200)
    parser.add_argument("--include-social", action="store_true", help="Audit social pages instead of excluding them")
    parser.add_argument("--timeout-seconds", type=int, default=20)
    parser.add_argument("--output-prefix", help="Artifact basename without extension")
    parser.add_argument("--output-dir", type=Path, default=REPO_ROOT / "research")
    return parser.parse_args()


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value or "")).strip()


def brand_pattern(brand: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w]){re.escape(normalize_text(brand))}(?![\w])", re.IGNORECASE)


def is_domain_or_subdomain(host: str, domain: str) -> bool:
    normalized_host = normalize_domain(host)
    normalized_domain = normalize_domain(domain)
    return normalized_host == normalized_domain or normalized_host.endswith("." + normalized_domain)


def is_social_domain(host: str) -> bool:
    return any(is_domain_or_subdomain(host, domain) for domain in SOCIAL_DOMAINS)


class PageParser(HTMLParser):
    SKIPPED = {"script", "style", "noscript", "svg", "template"}

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.skip_depth = 0
        self.text_parts: list[str] = []
        self.title_parts: list[str] = []
        self.in_title = False
        self.links: list[dict[str, str]] = []
        self.current_link: dict[str, Any] | None = None
        self.author: str | None = None
        self.published: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_map = {str(key).lower(): str(value or "") for key, value in attrs}
        lowered = tag.lower()
        if lowered in self.SKIPPED:
            self.skip_depth += 1
        if lowered == "title":
            self.in_title = True
        if lowered == "a" and attrs_map.get("href"):
            self.current_link = {
                "href": urljoin(self.base_url, attrs_map["href"]),
                "text_parts": [],
            }
        if lowered == "meta":
            key = (attrs_map.get("property") or attrs_map.get("name") or "").lower()
            content = normalize_text(attrs_map.get("content", ""))
            if content and key in {"author", "article:author", "byl"} and not self.author:
                self.author = content
            if content and key in {
                "article:published_time", "date", "datepublished", "publish-date", "pubdate"
            } and not self.published:
                self.published = content
        if lowered == "time" and attrs_map.get("datetime") and not self.published:
            self.published = normalize_text(attrs_map["datetime"])

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered == "a" and self.current_link is not None:
            self.links.append({
                "href": str(self.current_link["href"]),
                "text": normalize_text(" ".join(self.current_link["text_parts"])),
            })
            self.current_link = None
        if lowered == "title":
            self.in_title = False
        if lowered in self.SKIPPED and self.skip_depth:
            self.skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return
        value = normalize_text(data)
        if not value:
            return
        self.text_parts.append(value)
        if self.in_title:
            self.title_parts.append(value)
        if self.current_link is not None:
            self.current_link["text_parts"].append(value)


def mention_snippets(text: str, pattern: re.Pattern[str], limit: int = 5, radius: int = 110) -> list[str]:
    snippets = []
    for match in list(pattern.finditer(text))[:limit]:
        start = max(0, match.start() - radius)
        end = min(len(text), match.end() + radius)
        snippets.append(normalize_text(text[start:end]))
    return snippets


def href_targets_domain(href: str, domain: str) -> bool:
    return is_domain_or_subdomain(normalize_domain(unquote(href)), domain)


def inspect_html(
    *,
    requested_url: str,
    final_url: str,
    html: str,
    brand: str,
    site_domain: str,
    content_type: str = "text/html",
) -> dict[str, Any]:
    parser = PageParser(final_url)
    parser.feed(html)
    text = normalize_text(" ".join(parser.text_parts))
    pattern = brand_pattern(brand)
    mentions = list(pattern.finditer(text))
    brand_anchors = [link for link in parser.links if pattern.search(link["text"])]
    target_links = [link for link in parser.links if href_targets_domain(link["href"], site_domain)]
    possible_tracking = [
        link for link in parser.links
        if not href_targets_domain(link["href"], site_domain)
        and normalize_domain(site_domain) in unquote(link["href"]).casefold()
    ]
    if target_links:
        status = "linked_to_target"
    elif possible_tracking:
        status = "possible_tracking_link"
    elif mentions and brand_anchors:
        status = "indirect_brand_link"
    elif mentions:
        status = "unlinked_brand_mention"
    else:
        status = "brand_not_found_in_live_html"
    return {
        "requested_url": requested_url,
        "final_url": final_url,
        "domain": normalize_domain(final_url),
        "http_status": 200,
        "content_type": content_type,
        "title": normalize_text(" ".join(parser.title_parts)),
        "author": parser.author,
        "published": parser.published,
        "brand_mention_count": len(mentions),
        "brand_anchor_count": len(brand_anchors),
        "target_link_count": len(target_links),
        "status": status,
        "manual_review": status in {
            "indirect_brand_link", "possible_tracking_link", "brand_not_found_in_live_html"
        },
        "mention_snippets": mention_snippets(text, pattern),
        "brand_anchor_destinations": sorted({link["href"] for link in brand_anchors}),
        "target_link_destinations": sorted({link["href"] for link in target_links}),
        "possible_tracking_destinations": sorted({link["href"] for link in possible_tracking}),
    }


def fetch_and_inspect(
    candidate: dict[str, Any], *, brand: str, site_domain: str, timeout_seconds: int
) -> dict[str, Any]:
    requested_url = str(candidate.get("url") or "")
    base = {
        "requested_url": requested_url,
        "source_queries": candidate.get("source_queries") or [],
        "best_rank": candidate.get("best_rank"),
        "serp_title": candidate.get("title"),
        "serp_description": candidate.get("description"),
        "page_type": candidate.get("page_type"),
    }
    try:
        response = requests.get(
            requested_url,
            timeout=timeout_seconds,
            allow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (compatible; Example BrandMentionAudit/1.0)"},
        )
        response.raise_for_status()
        content_type = response.headers.get("content-type", "")
        if "html" not in content_type.lower():
            return {
                **base,
                "final_url": response.url,
                "domain": normalize_domain(response.url),
                "http_status": response.status_code,
                "content_type": content_type,
                "status": "unsupported_content_type",
                "manual_review": True,
                "error": None,
            }
        result = inspect_html(
            requested_url=requested_url,
            final_url=response.url,
            html=response.text,
            brand=brand,
            site_domain=site_domain,
            content_type=content_type,
        )
        result["http_status"] = response.status_code
        return {**base, **result, "error": None}
    except requests.RequestException as exc:
        return {
            **base,
            "final_url": None,
            "domain": normalize_domain(requested_url),
            "http_status": None,
            "status": "crawl_failed",
            "manual_review": True,
            "error": str(exc),
        }


def build_queries(brand: str, context_terms: Iterable[str]) -> tuple[str, list[str]]:
    exact = f'"{normalize_text(brand)}"'
    contextual = [f'{exact} {normalize_text(term)}' for term in context_terms if normalize_text(term)]
    return exact, list(dict.fromkeys(contextual))


def estimated_serp_cost(query_count: int, depth: int, unit_price: float = SERP_PRICE_PER_TEN_RESULTS_USD) -> float:
    return round(query_count * math.ceil(depth / 10) * unit_price, 6)


def extract_candidates(payload: dict[str, Any], site_domain: str) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    results = payload.get("results") or payload.get("serp_results") or []
    for result in results:
        query = result.get("keyword") or result.get("query") or "unknown"
        for row in result.get("organic_results", []) or []:
            url = normalize_url(str(row.get("url") or ""))
            if not url or is_domain_or_subdomain(normalize_domain(url), site_domain):
                continue
            current = grouped.setdefault(url, {
                "url": url,
                "title": row.get("title"),
                "description": row.get("description"),
                "page_type": row.get("page_type"),
                "source_queries": [],
                "best_rank": row.get("organic_rank") or row.get("absolute_rank"),
            })
            current["source_queries"].append(query)
            rank = row.get("organic_rank") or row.get("absolute_rank")
            if rank is not None and (current["best_rank"] is None or int(rank) < int(current["best_rank"])):
                current["best_rank"] = rank
    return sorted(grouped.values(), key=lambda row: (row["best_rank"] or 9999, row["url"]))


def candidates_from_urls(path: Path, site_domain: str) -> list[dict[str, Any]]:
    candidates = []
    seen = set()
    for raw in path.read_text(encoding="utf-8").splitlines():
        value = raw.strip()
        if not value or value.startswith("#"):
            continue
        url = normalize_url(value)
        if url in seen or is_domain_or_subdomain(normalize_domain(url), site_domain):
            continue
        seen.add(url)
        candidates.append({"url": url, "source_queries": ["provided_url"], "best_rank": None})
    return candidates


def priority_for(row: dict[str, Any]) -> str:
    if row.get("status") != "unlinked_brand_mention":
        return "review" if row.get("manual_review") else "exclude"
    combined = " ".join([
        str(row.get("title") or ""),
        str(row.get("serp_title") or ""),
        str(row.get("final_url") or ""),
    ]).casefold()
    editorial_tokens = ("best", "review", "compare", "comparison", "apps", "tools", "guide", "resources")
    return "high" if any(token in combined for token in editorial_tokens) else "medium"


def markdown_report(report: dict[str, Any]) -> str:
    counts = report["counts"]
    lines = [
        f"# Unlinked brand mentions: {report['brand']}",
        "",
        f"- Captured: {report['captured_at']}",
        f"- Canonical domain: {report['site_domain']}",
        f"- Verified unlinked mentions: {counts.get('unlinked_brand_mention', 0)}",
        f"- Already linked: {counts.get('linked_to_target', 0)}",
        f"- Manual review: {counts.get('manual_review', 0)}",
        f"- DataForSEO actual cost: ${report['costs'].get('actual_cost_usd', 0):.6f}",
        "",
        "> A verified opportunity requires the exact brand in live visible HTML and no link anywhere on the page to the canonical domain. Redirects, client-rendered content, and indirect profile links remain manual-review cases.",
        "",
        "| Priority | Status | Page | Mentions | Author | Published | Contact |",
        "|---|---|---|---:|---|---|---|",
    ]
    for row in report["pages"]:
        page = row.get("final_url") or row.get("requested_url") or ""
        title = str(row.get("title") or row.get("serp_title") or page).replace("|", "\\|")
        link = f"[{title}]({page})" if page else title
        lines.append(
            f"| {row.get('priority', '')} | {row.get('status', '')} | {link} | "
            f"{row.get('brand_mention_count', '')} | {row.get('author') or ''} | "
            f"{row.get('published') or ''} | verify manually |"
        )
    if report["errors"]:
        lines.extend(["", "## Errors", ""])
        lines.extend(f"- {error}" for error in report["errors"])
    return "\n".join(lines) + "\n"


def write_artifacts(report: dict[str, Any], output_dir: Path, prefix: str) -> dict[str, str]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / f"{prefix}.json"
    csv_path = output_dir / f"{prefix}.csv"
    md_path = output_dir / f"{prefix}.md"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    fields = [
        "priority", "status", "requested_url", "final_url", "domain", "title", "author", "published",
        "brand_mention_count", "brand_anchor_count", "target_link_count", "best_rank", "source_queries",
        "manual_review", "mention_snippets", "error",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in report["pages"]:
            serialized = dict(row)
            for key in ("source_queries", "mention_snippets"):
                serialized[key] = " | ".join(str(value) for value in row.get(key, []) or [])
            writer.writerow(serialized)
    md_path.write_text(markdown_report(report), encoding="utf-8")
    return {"json": str(json_path), "csv": str(csv_path), "markdown": str(md_path)}


def load_environment() -> list[str]:
    loaded = []
    for path in (REPO_ROOT / ".env", REPO_ROOT / "config" / ".env"):
        if path.is_file():
            load_dotenv(path, override=False)
            loaded.append(str(path.relative_to(REPO_ROOT)))
    return loaded


def main() -> int:
    args = parse_args()
    if not 10 <= args.broad_depth <= 200 or not 10 <= args.context_depth <= 200:
        raise SystemExit("SERP depths must be between 10 and 200")
    if args.max_candidates < 1:
        raise SystemExit("--max-candidates must be positive")
    if args.enable_paid and args.budget_usd <= 0:
        raise SystemExit("--enable-paid requires a positive --budget-usd")

    if args.enable_paid and (not args.pricing_as_of or args.serp_price_usd is None):
        raise SystemExit("Paid execution requires verified --pricing-as-of and --serp-price-usd")
    if any(value is not None and (not math.isfinite(value) or value < 0) for value in (args.serp_price_usd, args.budget_usd)):
        raise SystemExit("Prices and budget must be finite and nonnegative")
    unit_price = args.serp_price_usd if args.serp_price_usd is not None else SERP_PRICE_PER_TEN_RESULTS_USD
    site_domain = normalize_domain(args.site_domain)
    broad_query, context_queries = build_queries(args.brand, args.context_terms)
    estimated_cost = estimated_serp_cost(1, args.broad_depth, unit_price) + estimated_serp_cost(
        len(context_queries), args.context_depth, unit_price
    )
    plan = {
        "endpoint": "/v3/serp/google/organic/live/advanced",
        "broad_query": broad_query,
        "broad_depth": args.broad_depth,
        "context_queries": context_queries,
        "context_depth": args.context_depth,
        "estimated_cost_usd": round(estimated_cost, 6),
        "pricing_as_of": args.pricing_as_of or PRICING_AS_OF,
        "pricing_status": "owner_supplied" if args.pricing_as_of else "historical_example_not_current_quote",
        "note": "Quoted searches avoid the 5x DataForSEO multiplier attached to site:/intext: operators.",
    }
    if args.dry_run:
        print(json.dumps({"mode": "dry_run", "plan": plan}, indent=2))
        return 0

    costs: dict[str, Any] = {"actual_cost_usd": 0.0, "estimated_committed_usd": 0.0}
    errors: list[str] = []
    if args.urls_file:
        candidates = candidates_from_urls(args.urls_file, site_domain)
    elif args.from_serp_json:
        source = args.from_serp_json if args.from_serp_json.is_absolute() else REPO_ROOT / args.from_serp_json
        candidates = extract_candidates(json.loads(source.read_text(encoding="utf-8")), site_domain)
    else:
        load_environment()
        client = DataForSEO(
            repo_root=REPO_ROOT,
            allow_paid=True,
            budget_usd=args.budget_usd,
            max_requests=1 + len(context_queries),
            max_keywords=max(1, len(context_queries)),
            pricing_estimates={"serp_live_advanced": unit_price},
            pricing_as_of=args.pricing_as_of,
        )
        if not client.paid_enabled:
            raise SystemExit("Paid setup blocked: configure credentials and DATAFORSEO_PAID_ENABLED=true")
        if estimated_cost > args.budget_usd:
            raise SystemExit("Planned maximum exceeds --budget-usd")
        responses = [client.serp_batch(
            [broad_query], location_code=args.location_code, language_code=args.language_code,
            depth=args.broad_depth, allow_deep=True, use_fallback=False,
        )]
        # DataForSEO's Live SERP endpoint accepts exactly one task per request.
        # Keep contextual searches separate so one invalid batch cannot silently
        # turn a planned scan into only the broad brand query.
        responses.extend(
            client.serp_batch(
                [query], location_code=args.location_code, language_code=args.language_code,
                depth=args.context_depth, allow_deep=True, use_fallback=False,
            )
            for query in context_queries
        )
        combined = {
            "results": [
                result
                for response in responses
                for result in list(response.get("results", []) or [])
            ]
        }
        candidates = extract_candidates(combined, site_domain)
        costs = client.cost_summary()
        for response in responses:
            for error in list(response.get("errors", []) or []):
                errors.append(f"{error.get('type')}: {error.get('message')}")

    pages = []
    for candidate in candidates[: args.max_candidates]:
        host = normalize_domain(str(candidate.get("url") or ""))
        if not args.include_social and is_social_domain(host):
            pages.append({
                **candidate,
                "requested_url": candidate.get("url"),
                "final_url": candidate.get("url"),
                "domain": host,
                "status": "excluded_social",
                "manual_review": False,
                "priority": "exclude",
                "error": None,
            })
            continue
        row = fetch_and_inspect(
            candidate, brand=args.brand, site_domain=site_domain, timeout_seconds=args.timeout_seconds
        )
        row["priority"] = priority_for(row)
        pages.append(row)

    status_counts: dict[str, int] = {}
    for row in pages:
        status = str(row.get("status") or "unknown")
        status_counts[status] = status_counts.get(status, 0) + 1
    counts = {
        **status_counts,
        "manual_review": sum(1 for row in pages if row.get("manual_review")),
        "candidates_discovered": len(candidates),
        "pages_processed": len(pages),
    }
    report = {
        "schema": SCHEMA,
        "brand": args.brand,
        "site_domain": site_domain,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "plan": plan,
        "costs": costs,
        "counts": counts,
        "errors": errors,
        "pages": sorted(
            pages,
            key=lambda row: (
                {"high": 0, "medium": 1, "review": 2, "exclude": 3}.get(str(row.get("priority")), 4),
                row.get("best_rank") or 9999,
                str(row.get("requested_url") or ""),
            ),
        ),
    }
    prefix = args.output_prefix or f"unlinked-mentions-{args.brand.casefold().replace(' ', '-')}-{date.today().isoformat()}"
    artifacts = write_artifacts(report, args.output_dir, prefix)
    print(json.dumps({"counts": counts, "costs": costs, "artifacts": artifacts}, indent=2))
    return 0 if counts.get("unlinked_brand_mention", 0) or not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
