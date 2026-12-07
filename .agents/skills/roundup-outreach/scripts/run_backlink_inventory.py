#!/usr/bin/env python3
"""Create a cost-controlled inventory of live dofollow backlinks with DataForSEO."""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv


REPO_ROOT = Path.cwd().resolve()
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "seo-machine/data_sources/modules"))

from dataforseo_audit import DataForSEO, normalize_target  # noqa: E402


PRICE_PER_REQUEST_USD = 0.024
PRICE_PER_ROW_USD = 0.000036
PRICING_AS_OF = "2026-08-13"
SCHEMA = "site-competitor-backlinks/v1"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, help="Domain, subdomain, or absolute page URL")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Show the paid-call plan without calling DataForSEO")
    mode.add_argument("--enable-paid", action="store_true", help="Allow paid calls when the environment gate is also enabled")
    mode.add_argument("--from-json", type=Path, help="Regenerate artifacts from an existing inventory without API calls")
    parser.add_argument("--output-dir", type=Path, default=Path("research"))
    parser.add_argument("--pricing-as-of")
    parser.add_argument("--request-price-usd", type=float)
    parser.add_argument("--row-price-usd", type=float)
    parser.add_argument("--budget-usd", type=float, default=0.0, help="Hard per-run DataForSEO budget")
    parser.add_argument("--limit", type=int, default=1000, help="Rows per request, 1-1000")
    parser.add_argument("--max-pages", type=int, default=10, help="Maximum paginated requests")
    parser.add_argument("--output-prefix", help="Optional artifact basename without extension")
    return parser.parse_args()


def load_environment() -> list[str]:
    loaded = []
    for path in (REPO_ROOT / ".env", REPO_ROOT / "config" / ".env"):
        if path.is_file():
            load_dotenv(path, override=False)
            loaded.append(str(path.relative_to(REPO_ROOT)))
    return loaded


def result_total_count(response: dict[str, Any]) -> int | None:
    totals = []
    for task in response.get("successful_tasks", []) or []:
        for result in task.get("result", []) or []:
            if result.get("total_count") is not None:
                totals.append(int(result["total_count"]))
    return max(totals) if totals else None


def clean_row(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "url_from": item.get("url_from"),
        "domain_from": item.get("domain_from"),
        "url_to": item.get("url_to"),
        "anchor": item.get("anchor"),
        "dofollow": item.get("dofollow"),
        "rank": item.get("rank"),
        "domain_from_rank": item.get("domain_from_rank"),
        "page_from_rank": item.get("page_from_rank"),
        "first_seen": item.get("first_seen"),
        "last_seen": item.get("last_seen"),
        "item_type": item.get("item_type"),
        "semantic_location": item.get("semantic_location"),
        "links_count": item.get("links_count"),
        "text_pre": item.get("text_pre"),
        "text_post": item.get("text_post"),
    }


def markdown_report(report: dict[str, Any]) -> str:
    costs = report["costs"]
    lines = [
        f"# Live dofollow backlinks for {report['target']}",
        "",
        f"- Captured: {report['captured_at']}",
        f"- Data source: DataForSEO `/v3/backlinks/backlinks/live`",
        f"- Provider total: {report['provider_total_count'] if report['provider_total_count'] is not None else 'not reported'}",
        f"- Rows collected: {len(report['backlinks'])}",
        f"- Unique referring domains: {report['unique_referring_domains']}",
        f"- Complete against provider total: {'yes' if report['complete_against_provider_total'] else 'no'}",
        f"- DataForSEO actual cost: ${costs['actual_cost_usd']:.6f}",
        f"- Run budget: ${costs['budget_usd']:.2f}",
        "",
        "> Scope note: this is a snapshot of live dofollow links discovered by DataForSEO. The endpoint returns one unique backlink per referring page (with duplicate links on that page represented by `links_count`), so it is not proof that no undiscovered backlink exists elsewhere on the web.",
        "",
        "| Referring page | Target | Anchor | Domain rank | First seen | Last seen |",
        "|---|---|---|---:|---|---|",
    ]
    for row in report["backlinks"]:
        values = [
            row.get("url_from") or "",
            row.get("url_to") or "",
            str(row.get("anchor") or "").replace("|", "\\|"),
            row.get("domain_from_rank") if row.get("domain_from_rank") is not None else "",
            row.get("first_seen") or "",
            row.get("last_seen") or "",
        ]
        lines.append("| " + " | ".join(str(value) for value in values) + " |")
    if report["errors"]:
        lines.extend(["", "## Errors", ""])
        lines.extend(f"- {error.get('type')}: {error.get('message')}" for error in report["errors"])
    return "\n".join(lines) + "\n"


def domain_summary_rows(backlinks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in backlinks:
        grouped.setdefault(str(row.get("domain_from") or ""), []).append(row)
    summaries = []
    for domain, rows in grouped.items():
        best = max(
            rows,
            key=lambda row: (int(row.get("domain_from_rank") or 0), int(row.get("page_from_rank") or 0)),
        )
        summaries.append({
            "domain_from": domain,
            "backlink_pages": len(rows),
            "max_domain_from_rank": max(int(row.get("domain_from_rank") or 0) for row in rows),
            "max_page_from_rank": max(int(row.get("page_from_rank") or 0) for row in rows),
            "best_url_from": best.get("url_from"),
            "target_urls": " | ".join(sorted({str(row.get("url_to") or "") for row in rows})),
            "anchors": " | ".join(sorted({str(row.get("anchor") or "") for row in rows if row.get("anchor")})),
            "item_types": " | ".join(sorted({str(row.get("item_type") or "") for row in rows})),
            "first_seen": min(str(row.get("first_seen") or "") for row in rows),
            "last_seen": max(str(row.get("last_seen") or "") for row in rows),
        })
    return sorted(
        summaries,
        key=lambda row: (-int(row["max_domain_from_rank"]), -int(row["backlink_pages"]), str(row["domain_from"])),
    )


def write_artifacts(report: dict[str, Any], prefix: str, output_dir: Path | None = None) -> dict[str, str]:
    output_dir = output_dir or REPO_ROOT / "research"
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / f"{prefix}.json"
    csv_path = output_dir / f"{prefix}.csv"
    domains_path = output_dir / f"{prefix}-domains.csv"
    md_path = output_dir / f"{prefix}.md"
    domain_rows = domain_summary_rows(report["backlinks"])
    report["unique_referring_domains"] = len(domain_rows)
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    fieldnames = list(clean_row({}).keys())
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(report["backlinks"])
    with domains_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(domain_rows[0].keys()) if domain_rows else ["domain_from"])
        writer.writeheader()
        writer.writerows(domain_rows)
    md_path.write_text(markdown_report(report), encoding="utf-8")
    return {
        "json": str(json_path),
        "csv": str(csv_path),
        "domains_csv": str(domains_path),
        "markdown": str(md_path),
    }


def main() -> int:
    args = parse_args()
    if not 1 <= args.limit <= 1000:
        raise SystemExit("--limit must be between 1 and 1000")
    if args.max_pages < 1:
        raise SystemExit("--max-pages must be positive")
    if args.enable_paid and args.budget_usd <= 0:
        raise SystemExit("--enable-paid requires a positive --budget-usd")

    if args.from_json:
        source = args.from_json if args.from_json.is_absolute() else REPO_ROOT / args.from_json
        report = json.loads(source.read_text(encoding="utf-8"))
        prefix = args.output_prefix or source.stem
        artifacts = write_artifacts(report, prefix, args.output_dir)
        print(json.dumps({
            "mode": "from_json",
            "actual_cost_usd": 0.0,
            "source": str(source),
            "rows_collected": len(report.get("backlinks", [])),
            "unique_referring_domains": report["unique_referring_domains"],
            "artifacts": artifacts,
        }, indent=2))
        return 0

    if args.enable_paid and (not args.pricing_as_of or args.request_price_usd is None or args.row_price_usd is None):
        raise SystemExit("Paid execution requires verified --pricing-as-of, --request-price-usd and --row-price-usd")
    if any(value is not None and (not math.isfinite(value) or value < 0) for value in (args.request_price_usd, args.row_price_usd, args.budget_usd)):
        raise SystemExit("Prices and budget must be finite and nonnegative")
    loaded_env_files = load_environment()
    estimate_per_page = round((args.request_price_usd if args.request_price_usd is not None else PRICE_PER_REQUEST_USD) + (args.row_price_usd if args.row_price_usd is not None else PRICE_PER_ROW_USD) * args.limit, 6)
    planned_max = round(estimate_per_page * args.max_pages, 6)
    plan = {
        "target": normalize_target(args.target),
        "endpoint": "/v3/backlinks/backlinks/live",
        "filters": {"dofollow": True, "backlinks_status_type": "live", "exclude_internal_backlinks": True},
        "limit_per_request": args.limit,
        "max_requests": args.max_pages,
        "conservative_estimate_per_request_usd": estimate_per_page,
        "maximum_if_all_pages_requested_usd": planned_max,
        "pricing_as_of": args.pricing_as_of or PRICING_AS_OF,
        "pricing_status": "owner_supplied" if args.pricing_as_of else "historical_example_not_current_quote",
        "loaded_env_files": loaded_env_files,
    }
    if args.dry_run:
        print(json.dumps({"mode": "dry_run", "actual_cost_usd": 0.0, "plan": plan}, indent=2))
        return 0

    client = DataForSEO(
        repo_root=REPO_ROOT,
        allow_paid=True,
        budget_usd=args.budget_usd,
        max_requests=args.max_pages,
        pricing_estimates={"backlinks": estimate_per_page},
        pricing_as_of=args.pricing_as_of,
    )
    if not client.paid_enabled:
        raise SystemExit("Paid setup blocked: configure credentials and DATAFORSEO_PAID_ENABLED=true")
    if planned_max > args.budget_usd:
        raise SystemExit("Planned maximum exceeds --budget-usd; lower --max-pages/--limit")
    all_rows: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    provider_total: int | None = None
    pages_requested = 0
    for page_index in range(args.max_pages):
        response = client.backlinks(
            args.target,
            limit=args.limit,
            offset=page_index * args.limit,
            dofollow_only=True,
            live_only=True,
            exclude_internal_backlinks=True,
        )
        pages_requested += 1
        errors.extend(response.get("errors", []) or [])
        current_total = result_total_count(response)
        provider_total = current_total if current_total is not None else provider_total
        page_rows = [clean_row(item) for item in response.get("items", []) or []]
        all_rows.extend(page_rows)
        if not response.get("ok") or not page_rows:
            break
        if provider_total is not None and len(all_rows) >= provider_total:
            break
        if len(page_rows) < args.limit:
            break

    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for row in all_rows:
        key = (str(row.get("url_from") or ""), str(row.get("url_to") or ""))
        unique[key] = row
    backlinks = sorted(
        unique.values(),
        key=lambda row: (-(int(row.get("domain_from_rank") or 0)), str(row.get("url_from") or "")),
    )
    captured_at = datetime.now(timezone.utc).isoformat()
    costs = client.cost_summary()
    complete = provider_total is not None and len(backlinks) >= provider_total and not errors
    report = {
        "schema": SCHEMA,
        "target": normalize_target(args.target),
        "captured_at": captured_at,
        "provider_total_count": provider_total,
        "complete_against_provider_total": complete,
        "pages_requested": pages_requested,
        "plan": plan,
        "costs": costs,
        "errors": errors,
        "backlinks": backlinks,
    }
    prefix = args.output_prefix or f"backlinks-{normalize_target(args.target).replace('.', '-').replace('/', '-')}-{date.today().isoformat()}"
    artifacts = write_artifacts(report, prefix, args.output_dir)
    print(json.dumps({
        "target": report["target"],
        "provider_total_count": provider_total,
        "rows_collected": len(backlinks),
        "complete_against_provider_total": complete,
        "actual_cost_usd": costs["actual_cost_usd"],
        "errors": errors,
        "artifacts": artifacts,
    }, indent=2))
    return 0 if backlinks or (provider_total == 0 and not errors) else 1


if __name__ == "__main__":
    raise SystemExit(main())
