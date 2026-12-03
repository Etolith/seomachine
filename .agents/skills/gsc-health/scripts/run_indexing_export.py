#!/usr/bin/env python3
"""Export resumable URL Inspection outcomes for valid sitemap URLs."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from gsc_health_lib import (
    SCHEMA_VERSION,
    atomic_write_json,
    canonical_reason,
    classify_segment,
    load_environment,
    repo_root,
    runtime_preflight,
    summarize_indexing,
    validate_environment,
)


class QuotaExhausted(RuntimeError):
    pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Inspect valid sitemap URLs with resumable, quota-aware progress."
    )
    parser.add_argument("--max-urls", type=int, default=500)
    parser.add_argument("--prefix", action="append", default=[])
    parser.add_argument(
        "--include-indexed",
        action="store_true",
        help="Retained for compatibility; v2 records always contain all inspected URLs.",
    )
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--max-retries", type=int, default=2)
    parser.add_argument("--no-resume", action="store_true")
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--site-url", default=None)
    parser.add_argument("--credentials-path", default=None)
    return parser.parse_args()


def normalize_prefixes(raw_prefixes: list[str]) -> list[str]:
    values = []
    for raw in raw_prefixes:
        value = raw.strip()
        if not value:
            continue
        if not value.startswith("/"):
            value = "/" + value
        if value != "/":
            value = value.rstrip("/")
        values.append(value)
    return list(dict.fromkeys(values))


def matches_prefix(url: str, prefixes: list[str]) -> bool:
    if not prefixes:
        return True
    path = urlparse(url).path or "/"
    return any(prefix == "/" or path == prefix or path.startswith(prefix + "/") for prefix in prefixes)


def resolve_output_path(args: argparse.Namespace, root: Path) -> Path:
    if args.output:
        return args.output if args.output.is_absolute() else root / args.output
    return root / "research" / f"gsc-indexing-export-{date.today().isoformat()}.json"


def build_payload(
    gsc: Any,
    args: argparse.Namespace,
    prefixes: list[str],
    discovery: dict[str, Any],
    selected_urls: list[str],
    records: list[dict[str, Any]],
    status: str,
) -> dict[str, Any]:
    summary = summarize_indexing(records)
    reason_by_segment: dict[str, Counter[str]] = defaultdict(Counter)
    for row in records:
        if row.get("index_status") == "PASS" and not row.get("error"):
            continue
        reason_by_segment[classify_segment(str(row.get("url") or ""))][canonical_reason(row)] += 1
    issues = [row for row in records if row.get("error") or row.get("index_status") != "PASS"]
    return {
        "schema_version": SCHEMA_VERSION,
        "run_at_utc": datetime.now(timezone.utc).isoformat(),
        "audit_window": date.today().isoformat(),
        "site_url": gsc.site_url,
        "status": status,
        "report_scope": "primary_sitemap_url_inspection",
        "scope_note": (
            "This report covers URLs discovered from submitted/advertised sitemaps. It is not the "
            "all-known Page indexing dashboard aggregate."
        ),
        "prefix_filters": prefixes,
        "max_urls_requested": args.max_urls,
        "sitemap_urls_collected": len(discovery.get("urls", [])),
        "urls_inspected": len(records),
        "summary": summary["summary"],
        "reason_counts": summary["reason_counts"],
        "category_counts": summary["category_counts"],
        "segment_counts": summary["segment_counts"],
        "reason_by_segment": {
            segment: dict(counter.most_common()) for segment, counter in reason_by_segment.items()
        },
        "sitemaps": discovery.get("sitemaps", []),
        "sitemap_failures": discovery.get("failures", []),
        "records": records,
        "issues": issues,
        "issue_count": len(issues),
        "progress": {"completed": len(records), "total": len(selected_urls)},
        "quota_note": (
            "One URL Inspection API call is expected per URL without a successful same-window checkpoint."
        ),
    }


def main() -> int:
    args = parse_args()
    root = repo_root()
    load_environment(root)
    if args.site_url:
        os.environ["GSC_SITE_URL"] = args.site_url
    if args.credentials_path:
        os.environ["GSC_CREDENTIALS_PATH"] = args.credentials_path
    preflight = runtime_preflight()
    env_check = validate_environment(root)
    if not preflight["ok"] or not env_check["ok"]:
        for message in preflight["errors"] + env_check["errors"]:
            print(f"SETUP_ERROR={message}", file=sys.stderr)
        return 2

    os.environ["GSC_CREDENTIALS_PATH"] = env_check["credentials_path"]
    module_dir = Path(__file__).resolve().parents[2] / "seo-machine/data_sources/modules"
    sys.path.insert(0, str(module_dir))
    from google_search_console import GoogleSearchConsole  # type: ignore

    prefixes = normalize_prefixes(args.prefix)
    gsc = GoogleSearchConsole(site_url=args.site_url, credentials_path=env_check["credentials_path"])
    discovery = gsc.discover_sitemap_urls(max_urls=args.max_urls)
    selected_urls = [url for url in discovery.get("urls", []) if matches_prefix(url, prefixes)]
    if not selected_urls:
        print(f"No valid sitemap URLs matched prefixes={prefixes or ['<none>']}", file=sys.stderr)
        return 2

    output_path = resolve_output_path(args, root)
    previous_by_url: dict[str, dict[str, Any]] = {}
    if output_path.is_file() and not args.no_resume:
        try:
            previous = json.loads(output_path.read_text(encoding="utf-8"))
            if previous.get("audit_window") == date.today().isoformat() and previous.get("site_url") == gsc.site_url:
                previous_by_url = {
                    row.get("url"): row
                    for row in previous.get("records", [])
                    if row.get("url") and row.get("index_status") and not row.get("error")
                }
        except (OSError, json.JSONDecodeError):
            previous_by_url = {}

    record_by_url = dict(previous_by_url)
    atomic_write_json(
        output_path,
        build_payload(gsc, args, prefixes, discovery, selected_urls, list(record_by_url.values()), "running"),
    )
    print(
        f"URLS={len(selected_urls)} RESUMED={len(previous_by_url)} "
        f"EXPECTED_NEW_CALLS={len(selected_urls) - len(previous_by_url)}",
        flush=True,
    )

    def progress(completed: int, total: int, errors: int, row: dict[str, Any]) -> None:
        record_by_url[row["url"]] = row
        ordered = [record_by_url[url] for url in selected_urls if url in record_by_url]
        atomic_write_json(
            output_path,
            build_payload(gsc, args, prefixes, discovery, selected_urls, ordered, "running"),
        )
        if completed == total or completed % 5 == 0 or row.get("error"):
            print(f"INSPECTION_PROGRESS={completed}/{total} errors={errors}", flush=True)
        if row.get("error_type") == "quota_error":
            raise QuotaExhausted(str(row.get("error")))

    complete = True
    try:
        batch = gsc.inspect_urls_batch(
            selected_urls,
            previous_results=previous_by_url,
            max_retries=max(0, args.max_retries),
            concurrency=max(1, min(args.concurrency, 4)),
            progress_callback=progress,
        )
        records = batch["results"]
    except (QuotaExhausted, KeyboardInterrupt) as exc:
        complete = False
        records = [record_by_url[url] for url in selected_urls if url in record_by_url]
        print(f"PARTIAL_RESULTS_PRESERVED={exc}", file=sys.stderr)

    payload = build_payload(
        gsc,
        args,
        prefixes,
        discovery,
        selected_urls,
        records,
        "complete" if complete and len(records) == len(selected_urls) else "partial",
    )
    atomic_write_json(output_path, payload)
    print(f"SUMMARY={json.dumps(payload['summary'])}")
    print(f"ISSUE_COUNT={payload['issue_count']}")
    print(f"SITEMAP_FAILURES={len(payload['sitemap_failures'])}")
    print(f"OUTPUT_PATH={output_path}")
    return 0 if payload["status"] == "complete" else 3


if __name__ == "__main__":
    raise SystemExit(main())
