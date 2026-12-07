#!/usr/bin/env python3
"""Rank competitor pages by DataForSEO estimated monthly organic traffic."""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import unquote, urlparse

from dotenv import load_dotenv


REPO_ROOT = Path.cwd().resolve()
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "data_sources/modules"))

from dataforseo_audit import DataForSEO, normalize_domain, normalize_url  # noqa: E402


SCHEMA = "site-competitor-top-pages/v1"
PRICING_AS_OF = "2026-08-14"
PRICE_PER_TASK_USD = 0.012
PRICE_PER_ITEM_USD = 0.00012
CONTENT_GLOBS = ("content/**/*.md", "content/**/*.mdx")
STOPWORDS = {
    "a", "an", "and", "app", "best", "for", "from", "how", "in", "is", "of",
    "on", "or", "page", "the", "to", "with", "www",
}
CSV_FIELDS = (
    "competitor", "page_url", "page_type", "estimated_organic_traffic",
    "captured_traffic_share", "ranking_keywords", "pos_1", "pos_2_3", "pos_4_10",
    "pos_11_20", "estimated_paid_traffic_cost", "is_new", "is_up", "is_down",
    "is_lost", "gap_status", "closest_site_page", "overlap_score",
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--competitor", action="append", help="Repeat for up to eight competitor domains")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Print the paid-call plan; this is the default")
    mode.add_argument("--enable-paid", action="store_true", help="Call DataForSEO when the environment gate is enabled")
    mode.add_argument("--from-json", type=Path, help="Regenerate Markdown and CSV from an existing JSON artifact")
    parser.add_argument("--location-code", type=int, default=2840)
    parser.add_argument("--language-code", default="en")
    parser.add_argument("--limit-per-domain", type=int, default=100)
    parser.add_argument("--top", type=int, default=100, help="Maximum rows in the combined report")
    parser.add_argument("--budget-usd", type=float, default=0.0)
    parser.add_argument("--pricing-as-of")
    parser.add_argument("--estimate-per-request-usd", type=float, default=None)
    parser.add_argument("--content-glob", action="append", help="Workspace content glob; repeat as needed")
    parser.add_argument("--output-dir", type=Path, default=Path("research"))
    parser.add_argument("--output-prefix", default=None)
    return parser.parse_args()


def load_environment() -> list[str]:
    loaded = []
    for path in (REPO_ROOT / ".env", REPO_ROOT / "config" / ".env"):
        if path.is_file():
            load_dotenv(path, override=False)
            loaded.append(str(path.relative_to(REPO_ROOT)))
    return loaded


def validate_args(args: argparse.Namespace, competitors: list[str]) -> None:
    if args.from_json:
        return
    if not 1 <= len(competitors) <= 8:
        raise SystemExit("Provide between one and eight unique --competitor domains")
    if not 1 <= args.limit_per_domain <= 1000:
        raise SystemExit("--limit-per-domain must be between 1 and 1000")
    if not 1 <= args.top <= 1000:
        raise SystemExit("--top must be between 1 and 1000")
    if args.enable_paid and (not args.pricing_as_of or args.estimate_per_request_usd is None):
        raise SystemExit("Paid execution requires verified --pricing-as-of and --estimate-per-request-usd")
    if any(v is not None and (not math.isfinite(v) or v < 0) for v in (args.budget_usd, args.estimate_per_request_usd)):
        raise SystemExit("Budget and price must be finite and nonnegative")
    if args.enable_paid and args.budget_usd <= 0:
        raise SystemExit("--enable-paid requires a positive --budget-usd")


def normalize_competitors(values: Iterable[str] | None) -> list[str]:
    seen = set()
    result = []
    for value in values or []:
        domain = normalize_domain(value)
        if domain and domain not in seen:
            seen.add(domain)
            result.append(domain)
    return result


def normalize_token(token: str) -> str:
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    if token.endswith("s") and len(token) > 4 and not token.endswith("ss"):
        return token[:-1]
    return token


def tokens(value: str) -> set[str]:
    return {
        normalize_token(token)
        for token in re.findall(r"[a-z0-9]+", unquote(value).lower())
        if len(token) > 1 and token not in STOPWORDS
    }


def frontmatter_title(text: str, fallback: str) -> str:
    match = re.search(r'^title:\s*["\']?(.+?)["\']?\s*$', text[:12000], re.MULTILINE)
    return match.group(1).strip().strip('"\'') if match else fallback


def build_inventory(repo_root: Path = REPO_ROOT, content_globs: Iterable[str] = CONTENT_GLOBS) -> list[dict[str, Any]]:
    inventory: list[dict[str, Any]] = []
    for pattern in content_globs:
        for path in repo_root.glob(pattern):
            text = path.read_text(encoding="utf-8", errors="replace")
            title = frontmatter_title(text, path.stem.replace("-", " "))
            inventory.append({
                "title": title,
                "path": str(path.relative_to(repo_root)),
                "tokens": tokens(f"{title} {path.stem}"),
            })
    for relative in ("topics/queue.md", "topics/used.md"):
        path = repo_root / relative
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.lstrip().startswith("-"):
                continue
            title = re.sub(r"^-\s*(?:\[[ xX]\]\s*)?", "", line.strip()).split("|", 1)[0].strip(" `")
            if title:
                inventory.append({"title": title, "path": relative, "tokens": tokens(title)})
    return inventory


def page_topic_tokens(url: str) -> set[str]:
    parsed = urlparse(url)
    path = parsed.path.strip("/")
    return tokens(path or parsed.netloc)


def overlap_for_page(url: str, inventory: list[dict[str, Any]]) -> dict[str, Any]:
    page_tokens = page_topic_tokens(url)
    best: dict[str, Any] | None = None
    best_score = 0.0
    for item in inventory:
        local_tokens = set(item.get("tokens") or [])
        if not page_tokens or not local_tokens:
            continue
        intersection = len(page_tokens & local_tokens)
        union = len(page_tokens | local_tokens)
        score = intersection / union if union else 0.0
        if score > best_score:
            best_score = score
            best = item
    if best_score >= 0.72:
        status = "covered"
    elif best_score >= 0.45:
        status = "partial"
    else:
        status = "unmapped"
    return {
        "gap_status": status,
        "closest_site_page": best.get("path") if best else None,
        "closest_site_title": best.get("title") if best else None,
        "overlap_score": round(best_score, 4),
    }


def classify_page(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path.strip("/").lower()
    if not path:
        return "homepage"
    if "/blog/" in f"/{path}/" or path.startswith("blog/"):
        return "article"
    if any(part in path for part in ("compare", "-vs-", "alternative")):
        return "comparison"
    if any(part in path for part in ("tool", "calculator", "generator", "translator", "checker")):
        return "tool"
    if any(part in path for part in ("pricing", "product", "feature", "solution", "course", "class")):
        return "landing_page"
    return "other"


def clean_page(competitor: str, item: dict[str, Any], inventory: list[dict[str, Any]]) -> dict[str, Any] | None:
    url = str(item.get("page_address") or "").strip()
    if not url:
        return None
    organic = dict((item.get("metrics") or {}).get("organic") or {})
    row = {
        "competitor": competitor,
        "page_url": url,
        "page_type": classify_page(url),
        "estimated_organic_traffic": float(organic.get("etv") or 0),
        "captured_traffic_share": 0.0,
        "ranking_keywords": int(organic.get("count") or 0),
        "pos_1": int(organic.get("pos_1") or 0),
        "pos_2_3": int(organic.get("pos_2_3") or 0),
        "pos_4_10": int(organic.get("pos_4_10") or 0),
        "pos_11_20": int(organic.get("pos_11_20") or 0),
        "estimated_paid_traffic_cost": float(organic.get("estimated_paid_traffic_cost") or 0),
        "is_new": int(organic.get("is_new") or 0),
        "is_up": int(organic.get("is_up") or 0),
        "is_down": int(organic.get("is_down") or 0),
        "is_lost": int(organic.get("is_lost") or 0),
    }
    row.update(overlap_for_page(url, inventory))
    return row


def add_captured_shares(rows: list[dict[str, Any]]) -> None:
    totals: dict[str, float] = {}
    for row in rows:
        domain = str(row["competitor"])
        totals[domain] = totals.get(domain, 0.0) + float(row["estimated_organic_traffic"])
    for row in rows:
        total = totals.get(str(row["competitor"]), 0.0)
        row["captured_traffic_share"] = round(float(row["estimated_organic_traffic"]) / total, 6) if total else 0.0


def dedupe_pages(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the highest-traffic record for each normalized competitor URL."""
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        normalized = normalize_url(str(row.get("page_url") or ""))
        if not normalized:
            continue
        key = (str(row.get("competitor") or ""), normalized)
        candidate = {**row, "page_url": normalized}
        current = unique.get(key)
        if current is None or float(candidate.get("estimated_organic_traffic") or 0) > float(
            current.get("estimated_organic_traffic") or 0
        ):
            unique[key] = candidate
    return list(unique.values())


def provider_total_count(response: dict[str, Any]) -> int | None:
    totals = []
    for task in response.get("successful_tasks") or []:
        for result in task.get("result") or []:
            if result.get("total_count") is not None:
                totals.append(int(result["total_count"]))
    return max(totals) if totals else None


def markdown_report(report: dict[str, Any]) -> str:
    lines = [
        "# Competitor pages by estimated organic traffic",
        "",
        f"- Captured: {report['captured_at']}",
        "- Provider: DataForSEO Relevant Pages (weekly-updated estimate)",
        f"- Locale: {report['settings']['location_code']} / {report['settings']['language_code']}",
        f"- Actual DataForSEO cost: ${report['costs']['actual_cost_usd']:.6f}",
        "",
        "> `estimated_organic_traffic` is DataForSEO ETV, not measured competitor analytics. Captured traffic share is calculated only across rows returned in this report.",
        "",
        "| Competitor | Page | Est. traffic | Keywords | Top 10 | Gap | Closest Site page |",
        "|---|---|---:|---:|---:|---|---|",
    ]
    for row in report["pages"]:
        closest = row.get("closest_site_page") or "—"
        lines.append(
            f"| {row['competitor']} | {row['page_url']} | {row['estimated_organic_traffic']:.1f} | "
            f"{row['ranking_keywords']} | {row['pos_1'] + row['pos_2_3'] + row['pos_4_10']} | "
            f"{row['gap_status']} | {closest} |"
        )
    if report.get("errors"):
        lines.extend(["", "## Errors", ""])
        lines.extend(f"- {row.get('competitor', 'unknown')}: {row.get('message', row.get('type', 'unknown error'))}" for row in report["errors"])
    return "\n".join(lines) + "\n"


def write_artifacts(report: dict[str, Any], prefix: str, output_dir: Path | None = None) -> dict[str, str]:
    destination = output_dir or REPO_ROOT / "research"
    destination.mkdir(parents=True, exist_ok=True)
    json_path = destination / f"{prefix}.json"
    csv_path = destination / f"{prefix}.csv"
    md_path = destination / f"{prefix}.md"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(report.get("pages") or [])
    md_path.write_text(markdown_report(report), encoding="utf-8")
    return {"json": str(json_path), "csv": str(csv_path), "markdown": str(md_path)}


def main() -> int:
    args = parse_args()
    competitors = normalize_competitors(args.competitor)
    validate_args(args, competitors)
    if args.from_json:
        source = args.from_json if args.from_json.is_absolute() else REPO_ROOT / args.from_json
        report = json.loads(source.read_text(encoding="utf-8"))
        artifacts = write_artifacts(report, args.output_prefix or source.stem, args.output_dir)
        print(json.dumps({"mode": "from_json", "actual_cost_usd": 0.0, "artifacts": artifacts}, indent=2))
        return 0

    loaded_env_files = load_environment()
    estimate = args.estimate_per_request_usd
    if estimate is None:
        estimate = round(PRICE_PER_TASK_USD + PRICE_PER_ITEM_USD * args.limit_per_domain, 6)
    planned_max = round(estimate * len(competitors), 6)
    plan = {
        "endpoint": "/v3/dataforseo_labs/google/relevant_pages/live",
        "competitors": competitors,
        "requests": len(competitors),
        "limit_per_domain": args.limit_per_domain,
        "order_by": ["metrics.organic.etv,desc"],
        "item_types": ["organic"],
        "include_clickstream_data": False,
        "estimated_max_cost_usd": planned_max,
        "estimate_per_request_usd": estimate,
        "pricing_as_of": args.pricing_as_of or PRICING_AS_OF,
        "pricing_status": "owner_supplied" if args.pricing_as_of else "historical_example_not_current_quote",
        "loaded_env_files": loaded_env_files,
    }
    if not args.enable_paid:
        print(json.dumps({"mode": "dry_run", "actual_cost_usd": 0.0, "plan": plan}, indent=2))
        return 0
    if planned_max > args.budget_usd:
        print(json.dumps({"mode": "blocked", "reason": "estimated cost exceeds budget", "plan": plan}, indent=2))
        return 2

    inventory = build_inventory(content_globs=args.content_glob or CONTENT_GLOBS)
    client = DataForSEO(
        repo_root=REPO_ROOT,
        allow_paid=True,
        budget_usd=args.budget_usd,
        max_requests=len(competitors),
        pricing_estimates={"relevant_pages": estimate},
        pricing_as_of=args.pricing_as_of,
    )
    if not client.paid_enabled:
        raise SystemExit("Paid setup blocked: configure credentials and DATAFORSEO_PAID_ENABLED=true")
    pages: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    domains: list[dict[str, Any]] = []
    for competitor in competitors:
        response = client.relevant_pages(
            competitor,
            limit=args.limit_per_domain,
            order_by=["metrics.organic.etv,desc"],
            item_types=["organic"],
            ignore_synonyms=True,
            historical_serp_mode="live",
            location_code=args.location_code,
            language_code=args.language_code,
        )
        domain_errors = [{**row, "competitor": competitor} for row in response.get("errors") or []]
        errors.extend(domain_errors)
        rows = [row for item in response.get("items") or [] if (row := clean_page(competitor, item, inventory))]
        pages.extend(rows)
        total = provider_total_count(response)
        domains.append({
            "competitor": competitor,
            "provider_total_pages": total,
            "rows_captured": len(rows),
            "complete_against_provider_total": total is not None and len(rows) >= total and not domain_errors,
            "provenance": response.get("provenance"),
        })
    pages = dedupe_pages(pages)
    add_captured_shares(pages)
    pages.sort(key=lambda row: (-float(row["estimated_organic_traffic"]), row["competitor"], row["page_url"]))
    pages = pages[:args.top]
    report = {
        "schema": SCHEMA,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "settings": {
            "competitors": competitors,
            "location_code": args.location_code,
            "language_code": args.language_code,
            "limit_per_domain": args.limit_per_domain,
            "top": args.top,
        },
        "plan": plan,
        "costs": client.cost_summary(),
        "inventory_entries": len(inventory),
        "domains": domains,
        "errors": errors,
        "pages": pages,
    }
    prefix = args.output_prefix or f"competitor-top-pages-{date.today().isoformat()}"
    artifacts = write_artifacts(report, prefix, args.output_dir)
    print(json.dumps({
        "competitors": competitors,
        "pages_collected": len(pages),
        "actual_cost_usd": report["costs"]["actual_cost_usd"],
        "errors": errors,
        "artifacts": artifacts,
    }, indent=2))
    return 0 if pages or not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
