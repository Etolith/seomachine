#!/usr/bin/env python3
"""Find underlinked conversion pages using saved SEO graph and GSC page exports."""
from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


def page_path(value: str) -> str:
    return urlsplit(value).path.rstrip("/") or "/"


def audit(graph: dict, rows: list[dict], targets: list[str], min_impressions: float = 100,
          max_inbound: int = 2, limit: int = 10) -> dict:
    if not targets or min_impressions < 0 or max_inbound < 0 or limit < 1:
        raise ValueError("Supply targets, nonnegative thresholds and a positive recommendation limit")
    nodes = {n["node_id"]: n for n in graph["nodes"] if n.get("node_type") == "page"}
    by_path = {page_path(n["url_path"]): n for n in nodes.values()}
    impressions: dict[str, float] = defaultdict(float)
    for row in rows:
        # Accept normalized rows or Search Console rows queried with dimensions=[page].
        keys = row.get("keys", [])
        value = row.get("page") or row.get("url") or (keys[0] if keys else None)
        if not value:
            raise ValueError("GSC input must contain page/url or keys from a page-dimension export")
        impressions[page_path(str(value))] += float(row.get("impressions") or 0)
    inbound: dict[str, set[str]] = defaultdict(set)
    for edge in graph["links"]:
        if edge.get("relation") == "internal_link" and edge.get("source") in nodes and edge.get("target") in nodes:
            source, target = nodes[edge["source"]], nodes[edge["target"]]
            if source["node_id"] != target["node_id"]:
                inbound[page_path(target["url_path"])].add(page_path(source["url_path"]))
    sources = [n for n in nodes.values() if n.get("page_type") == "blog"
               and impressions[page_path(n["url_path"])] >= min_impressions]
    output = []
    for target_path in dict.fromkeys(map(page_path, targets)):
        target = by_path.get(target_path)
        all_inbound = inbound[target_path]
        high_inbound = [s for s in sources if page_path(s["url_path"]) in all_inbound]
        candidates = [s for s in sources if page_path(s["url_path"]) not in all_inbound and page_path(s["url_path"]) != target_path]
        target_terms = set((target or {}).get("title", "").lower().split())
        candidates.sort(key=lambda s: (len(target_terms & set(s.get("title", "").lower().split())), impressions[page_path(s["url_path"])]), reverse=True)
        output.append({"target": target_path, "target_in_graph": target is not None,
                       "contextual_inbound_pages": len(all_inbound), "high_impression_inbound_pages": len(high_inbound),
                       "status": "target_missing_from_graph" if target is None else "underlinked" if len(high_inbound) <= max_inbound else "supported",
                       "recommended_sources": [{"source": s["url_path"], "title": s.get("title", ""),
                                                "impressions": impressions[page_path(s["url_path"])],
                                                "action": "Review topical fit and add a useful contextual link"} for s in candidates[:limit]] if len(high_inbound) <= max_inbound else []})
    return {"schema_version": "conversion-link-audit/v1", "generated_at": datetime.now(timezone.utc).isoformat(),
            "scope": "Contextual links captured in the supplied graph; excludes uncaptured navigation and routes",
            "gsc_status": "observed_rows" if rows else "empty_export_no_traffic_conclusion",
            "thresholds": {"min_impressions": min_impressions, "max_high_impression_inbound": max_inbound},
            "targets": output, "ranking_or_conversion_lift_established": False}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graph", type=Path, required=True)
    parser.add_argument("--gsc-pages", type=Path, required=True, help="JSON rows or CSV with page,impressions; one aggregate per page/window")
    parser.add_argument("--target", action="append", required=True, help="Conversion/money page path; repeat")
    parser.add_argument("--min-impressions", type=float, default=100)
    parser.add_argument("--max-inbound", type=int, default=2)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.gsc_pages.suffix.lower() == ".csv":
        with args.gsc_pages.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
    else:
        data = json.loads(args.gsc_pages.read_text())
        rows = data.get("rows", []) if isinstance(data, dict) else data
    report = audit(json.loads(args.graph.read_text()), rows, args.target, args.min_impressions, args.max_inbound, args.limit)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2)
        handle.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
