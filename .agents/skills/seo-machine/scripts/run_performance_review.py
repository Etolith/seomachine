#!/usr/bin/env python3
"""Generate stable GSC-first SEO opportunity artifacts."""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from datetime import date
from pathlib import Path

from dotenv import load_dotenv


ROOT = Path.cwd().resolve()
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "data_sources/modules"))

from data_aggregator import DataAggregator
from seo_opportunities import write_report


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Site's GSC-first SEO opportunity review.")
    parser.add_argument("--brand-term", action="append", default=[])
    parser.add_argument("--topical-term", action="append", default=[])
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--row-limit", type=int, default=25000)
    parser.add_argument("--min-impressions", type=int, default=50)
    parser.add_argument("--min-position", type=float, default=5.0)
    parser.add_argument("--max-position", type=float, default=20.0)
    parser.add_argument("--max-keywords", type=int, default=20)
    parser.add_argument("--location-code", type=int, default=None)
    parser.add_argument("--language-code", default=None)
    parser.add_argument("--device", choices=("desktop", "mobile"), default=None)
    parser.add_argument("--depth", type=int, default=10)
    parser.add_argument("--allow-deep", action="store_true")
    parser.add_argument("--include-backlinks", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Plan only; this is the default.")
    mode.add_argument(
        "--enable-paid",
        action="store_true",
        help="Permit budgeted calls only when DATAFORSEO_PAID_ENABLED=true too.",
    )
    parser.add_argument("--budget-usd", type=float, default=None)
    parser.add_argument("--max-requests", type=int, default=None)
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--json-output", type=Path, default=None)
    return parser.parse_args()


def load_environment() -> list[Path]:
    """Load only the documented repo environment files, in precedence order."""
    loaded = []
    for path in (ROOT / ".env", ROOT / "config" / ".env"):
        if path.is_file():
            load_dotenv(path, override=False)
            loaded.append(path)
    return loaded


def main() -> int:
    args = parse_args()
    load_environment()
    if args.max_keywords < 1 or args.max_keywords > 20:
        raise SystemExit("--max-keywords must be between 1 and 20")
    if args.depth > 10 and not args.allow_deep:
        raise SystemExit("SERP depth above 10 requires --allow-deep")
    if args.enable_paid:
        budget = args.budget_usd
        if budget is None:
            try:
                budget = float(os.getenv("DATAFORSEO_RUN_BUDGET_USD", "0"))
            except ValueError:
                budget = 0.0
        if budget <= 0:
            raise SystemExit("Paid execution requires a positive --budget-usd or DATAFORSEO_RUN_BUDGET_USD.")

    aggregator = DataAggregator(
        allow_paid_dataforseo=args.enable_paid,
        dataforseo_budget_usd=args.budget_usd,
        dataforseo_options={"max_requests": args.max_requests} if args.max_requests else None,
    )
    report = aggregator.generate_seo_opportunities(
        brand_terms=args.brand_term, topical_terms=args.topical_term,
        days=args.days,
        row_limit=args.row_limit,
        min_impressions=args.min_impressions,
        min_position=args.min_position,
        max_position=args.max_position,
        max_keywords=args.max_keywords,
        location_code=args.location_code,
        language_code=args.language_code,
        device=args.device,
        depth=args.depth,
        allow_deep=args.allow_deep,
        dry_run=not args.enable_paid,
        include_backlinks=args.include_backlinks,
        target_domain=os.getenv("COMPANY_DOMAIN", ""),
    )

    stem = f"seo-opportunities-{date.today().isoformat()}"
    markdown_path = args.output or ROOT / "research" / f"{stem}.md"
    json_path = args.json_output or ROOT / "research" / f"{stem}.json"
    write_report(report, markdown_path, json_path)
    print(f"markdown: {markdown_path}")
    print(f"json: {json_path}")
    print(f"mode: {report.get('mode')}")
    print(f"selected_keyword_count: {report.get('summary', {}).get('selected_keywords', 0)}")
    print(f"actual_dataforseo_cost_usd: {report.get('costs', {}).get('actual_cost_usd', 0)}")
    if report.get("mode") == "dry-run":
        keywords = [row.get("query") for row in report.get("opportunities", [])]
        print("selected_keywords: " + (", ".join(keywords) if keywords else "none"))
        for item in report.get("paid_plan", []):
            print(
                f"planned_endpoint: {item.get('endpoint')} "
                f"requests={item.get('requests')} units={item.get('units')}"
            )
        estimate = ((report.get("costs") or {}).get("plan") or {}).get("estimated_max_cost_usd")
        print(f"estimated_max_cost_usd: {estimate if estimate is not None else 'unavailable'}")
        skipped = Counter(str(row.get("reason")).split(":", 1)[0] for row in report.get("skipped", []))
        for reason, count in sorted(skipped.items()):
            print(f"skipped: {reason}={count}")
    return 0 if not report.get("errors") else 2


if __name__ == "__main__":
    raise SystemExit(main())
