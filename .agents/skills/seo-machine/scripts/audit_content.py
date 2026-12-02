#!/usr/bin/env python3
"""Audit supplied Markdown/MDX style and passage readiness without provider calls."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "data_sources/modules"))
from content_humanizer_audit import analyze_file
from passage_readiness import _passage_readiness


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("article", type=Path)
    parser.add_argument("--keyword", required=True)
    parser.add_argument("--output", type=Path, help="New JSON report; refuses to overwrite")
    args = parser.parse_args()
    if not args.keyword.strip():
        parser.error("--keyword cannot be blank")
    report = {
        "schema_version": "content-audit/v1",
        "style": analyze_file(str(args.article), [args.keyword]),
        "passage_readiness": _passage_readiness(args.article.read_text(encoding="utf-8"), args.keyword),
        "provider_data": "not_collected",
        "ranking_or_citation_lift_established": False,
        "interpretation": "Style and answerability heuristics; not evidence of AI authorship or search-engine behavior.",
    }
    rendered = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write(rendered)
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
