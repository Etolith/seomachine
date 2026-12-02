#!/usr/bin/env python3
"""Score exported GSC query/page rows locally; no accounts or paid calls."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "data_sources/modules"))
from seo_opportunities import shortlist_opportunities


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="JSON with current_rows and optional previous_rows")
    parser.add_argument("--brand-term", action="append", default=[])
    parser.add_argument("--topical-term", action="append", default=[])
    parser.add_argument("--min-impressions", type=int, default=50)
    parser.add_argument("--max-keywords", type=int, default=20)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.min_impressions < 0 or args.max_keywords < 1:
        parser.error("impressions must be nonnegative and max-keywords positive")
    payload = json.loads(args.input.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("current_rows"), list):
        parser.error("input must contain a current_rows array")
    rows, skipped = shortlist_opportunities(
        payload["current_rows"], payload.get("previous_rows", []),
        min_impressions=args.min_impressions, max_keywords=args.max_keywords,
        brand_terms=[value.lower() for value in args.brand_term],
        topical_terms=[value.lower() for value in args.topical_term],
    )
    result = {"opportunities": rows, "skipped": skipped, "provider_data": "supplied_export",
              "paid_calls": 0, "ranking_or_citation_lift_established": False}
    rendered = json.dumps(result, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write(rendered)
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
