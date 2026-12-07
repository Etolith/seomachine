#!/usr/bin/env python3
"""Run a complete, resumable Google Search Console health audit."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

import requests

from gsc_health_lib import (
    SCHEMA_VERSION,
    atomic_write_json,
    build_findings,
    compare_audits,
    find_previous_audit,
    is_core_url,
    load_environment,
    load_dashboard_snapshot,
    normalize_audit,
    render_markdown,
    reconcile_dashboard_snapshot,
    repo_root,
    runtime_preflight,
    summarize_indexing,
    utc_now,
    validate_environment,
)


class QuotaExhausted(RuntimeError):
    pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the complete GSC health audit and write Markdown + JSON reports."
    )
    parser.add_argument("--days", type=int, default=28, help="Search performance window (default: 28).")
    parser.add_argument(
        "--max-urls",
        type=int,
        default=200,
        help=(
            "Maximum sitemap URLs to inspect (default: 200). Each URL normally consumes "
            "one URL Inspection API call unless resumed from the same audit window."
        ),
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=1,
        help="URL Inspection workers, capped at 4 (default: 1, recommended).",
    )
    parser.add_argument("--max-retries", type=int, default=2, help="Transient API retries (default: 2).")
    parser.add_argument("--cwv-max-urls", type=int, default=2, help="PageSpeed/Lighthouse sample size.")
    parser.add_argument("--no-resume", action="store_true", help="Ignore same-day successful checkpoints.")
    parser.add_argument("--skip-cwv", action="store_true", help="Skip PageSpeed and Lighthouse checks.")
    parser.add_argument(
        "--no-local-cwv-fallback",
        action="store_true",
        help="Do not run local Lighthouse if PageSpeed is unavailable.",
    )
    parser.add_argument("--previous", type=Path, default=None, help="Previous structured audit to compare.")
    parser.add_argument(
        "--dashboard-snapshot",
        type=Path,
        default=None,
        help="Optional dated Search Console dashboard snapshot JSON for dashboard-only reports.",
    )
    parser.add_argument("--output", type=Path, default=None, help="Markdown output path.")
    parser.add_argument("--json-output", type=Path, default=None, help="Structured JSON output path.")
    parser.add_argument("--progress-output", type=Path, default=None, help="Incremental checkpoint path.")
    return parser.parse_args()


def resolve_path(path: Optional[Path], root: Path, default: Path) -> Path:
    if path is None:
        return default
    return path if path.is_absolute() else root / path


def safe_call(
    name: str,
    limitations: list[str],
    fn: Callable[[], Any],
    fallback: Any,
) -> Any:
    try:
        return fn()
    except Exception as exc:
        limitations.append(f"{name} unavailable: {exc}")
        return fallback


def query_rows(gsc: Any, start: date, end: date, dimensions: list[str], limit: int = 25000) -> list[dict[str, Any]]:
    request = {
        "startDate": str(start),
        "endDate": str(end),
        "dimensions": dimensions,
        "rowLimit": limit,
    }
    return gsc.service.searchanalytics().query(siteUrl=gsc.site_url, body=request).execute().get("rows", [])


def total_metrics(rows: Iterable[Mapping[str, Any]]) -> dict[str, float]:
    rows = list(rows)
    clicks = sum(float(row.get("clicks", 0)) for row in rows)
    impressions = sum(float(row.get("impressions", 0)) for row in rows)
    weighted_position = (
        sum(float(row.get("position", 0)) * float(row.get("impressions", 0)) for row in rows) / impressions
        if impressions
        else 0
    )
    return {
        "clicks": round(clicks, 2),
        "impressions": round(impressions, 2),
        "ctr": round((clicks / impressions * 100) if impressions else 0, 2),
        "position": round(weighted_position, 2),
    }


def build_performance_comparison(gsc: Any, days: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    end = date.today() - timedelta(days=3)
    recent_start = end - timedelta(days=days - 1)
    previous_end = recent_start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=days - 1)
    recent_pages = query_rows(gsc, recent_start, end, ["page"])
    previous_pages = query_rows(gsc, previous_start, previous_end, ["page"])
    recent_total = total_metrics(recent_pages)
    previous_total = total_metrics(previous_pages)

    def percent_change(current: float, previous: float) -> Optional[float]:
        return round((current - previous) / previous * 100, 1) if previous else None

    recent_by_page = {row["keys"][0]: row for row in recent_pages}
    previous_by_page = {row["keys"][0]: row for row in previous_pages}
    decay: list[dict[str, Any]] = []
    for page, previous in previous_by_page.items():
        current = recent_by_page.get(page, {"clicks": 0, "impressions": 0, "position": 0})
        previous_clicks = float(previous.get("clicks", 0))
        current_clicks = float(current.get("clicks", 0))
        if current_clicks >= previous_clicks or previous_clicks < 3:
            continue
        decay.append({
            "page": page,
            "recent_clicks": current_clicks,
            "previous_clicks": previous_clicks,
            "click_change": round(current_clicks - previous_clicks, 2),
            "change_percent": percent_change(current_clicks, previous_clicks),
            "recent_impressions": float(current.get("impressions", 0)),
            "previous_impressions": float(previous.get("impressions", 0)),
            "recent_position": round(float(current.get("position", 0)), 1) if current.get("position") else None,
            "previous_position": round(float(previous.get("position", 0)), 1) if previous.get("position") else None,
        })
    decay.sort(key=lambda row: row["click_change"])

    performance = {
        "recent_period": {"start": str(recent_start), "end": str(end)},
        "previous_period": {"start": str(previous_start), "end": str(previous_end)},
        "recent_total": recent_total,
        "previous_total": previous_total,
        "change": {
            "clicks": round(recent_total["clicks"] - previous_total["clicks"], 2),
            "clicks_percent": percent_change(recent_total["clicks"], previous_total["clicks"]),
            "impressions": round(recent_total["impressions"] - previous_total["impressions"], 2),
            "impressions_percent": percent_change(recent_total["impressions"], previous_total["impressions"]),
        },
    }
    return performance, decay


def choose_cwv_urls(urls: list[str], limit: int) -> list[str]:
    priority = [url for url in urls if is_core_url(url)]
    remaining = [url for url in urls if url not in priority]
    return (priority + remaining)[: max(1, limit)]


def build_rich_result_sections(gsc: Any, records: list[dict[str, Any]], days: int) -> tuple[dict[str, Any], dict[str, Any]]:
    appearances = gsc.get_search_appearance_breakdown(days=days)

    def report(appearance_terms: list[str], rich_terms: list[str]) -> dict[str, Any]:
        matched_appearance = [
            row for row in appearances
            if any(term in str(row.get("appearance", "")).lower() for term in appearance_terms)
        ]
        matched_urls = []
        issue_count = 0
        for row in records:
            for item in row.get("rich_results_items", []):
                item_type = str(item.get("type", "")).lower()
                if any(term in item_type for term in rich_terms):
                    matched_urls.append(row.get("url"))
                    issue_count += len(item.get("issues", []))
        return {
            "days": days,
            "search_appearance": matched_appearance,
            "totals": {
                "clicks": sum(row.get("clicks", 0) for row in matched_appearance),
                "impressions": sum(row.get("impressions", 0) for row in matched_appearance),
            },
            "rich_results": {
                "urls_with_target_types": len(set(url for url in matched_urls if url)),
                "issue_count": issue_count,
            },
        }

    return report(["merchant", "shopping"], ["merchant", "shopping"]), report(
        ["product snippet", "product"], ["product snippet", "product"]
    )


def run_local_cwv(root: Path, urls: list[str], report_path: Path) -> dict[str, Any]:
    configured = os.getenv("GSC_LOCAL_CWV_SCRIPT") or str(Path(__file__).resolve().parents[2] / "cwv-local/scripts/run_cwv_local.py")
    if not configured or not Path(configured).is_file():
        return {"status": "unavailable", "reason": "Configure GSC_LOCAL_CWV_SCRIPT for an optional local CWV runner", "results": []}
    script = Path(configured).resolve()
    command = [
        sys.executable,
        str(script),
        *urls,
        "--strategies",
        "mobile,desktop",
        "--output",
        str(report_path),
    ]
    completed = subprocess.run(command, cwd=root, text=True, capture_output=True, timeout=600)
    parsed_results: list[dict[str, Any]] = []
    if completed.returncode == 0 and report_path.is_file():
        for line in report_path.read_text(encoding="utf-8").splitlines():
            if not line.startswith("| http"):
                continue
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if len(cells) < 11:
                continue
            parsed_results.append({
                "url": cells[0],
                "strategy": cells[1],
                "lcp": cells[2],
                "inp": cells[3],
                "cls": cells[4],
                "fcp": cells[5],
                "tbt": cells[6],
                "speed_index": cells[7],
                "performance": cells[8],
                "cwv_status": cells[9],
                "pass_fail": cells[10],
                "data_source": "local_lighthouse_lab",
            })
    return {
        "ok": completed.returncode == 0,
        "report": str(report_path) if report_path.is_file() else None,
        "results": parsed_results,
        "error": completed.stderr.strip()[-1000:] if completed.returncode else None,
    }


def assess_dashboard_redirects(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Separate resolved-but-unvalidated dashboard errors from active redirect failures."""
    redirect_data = dict(snapshot.get("redirect_errors") or {})
    examples = [str(url) for url in redirect_data.get("example_urls", []) if url]
    if not examples:
        return redirect_data

    traces = []
    resolved = 0
    active = 0
    for url in examples:
        try:
            response = requests.get(
                url,
                headers={"User-Agent": "Mozilla/5.0 (gsc-health-dashboard-reconciliation)"},
                timeout=20,
                allow_redirects=True,
                stream=True,
            )
            try:
                redirect_count = len(response.history)
                final_status = response.status_code
                is_resolved = redirect_count == 1 and final_status == 200
                resolved += int(is_resolved)
                active += int(not is_resolved)
                traces.append({
                    "url": url,
                    "redirect_count": redirect_count,
                    "final_url": response.url,
                    "final_status": final_status,
                    "assessment": "resolved_unvalidated" if is_resolved else "active_or_needs_review",
                })
            finally:
                response.close()
        except Exception as exc:
            active += 1
            traces.append({"url": url, "assessment": "live_check_error", "error": str(exc)})

    return {
        **redirect_data,
        "assessment": "resolved_unvalidated" if resolved == len(examples) else "active_or_needs_review",
        "resolved_examples": resolved,
        "active_examples": active,
        "live_traces": traces,
    }


def main() -> int:
    args = parse_args()
    root = repo_root()
    load_info = load_environment(root)
    env_check = validate_environment(root)
    preflight = runtime_preflight()

    if not preflight["ok"] or not env_check["ok"]:
        for message in preflight["errors"] + env_check["errors"]:
            print(f"SETUP_ERROR={message}", file=sys.stderr)
        print(
            "Use the repository virtual environment and install <seo-machine>/data_sources/requirements.txt. "
            "Configure GSC_SITE_URL and a readable GSC_CREDENTIALS_PATH in the root .env.",
            file=sys.stderr,
        )
        return 2

    os.environ["GSC_CREDENTIALS_PATH"] = env_check["credentials_path"]
    module_dir = Path(__file__).resolve().parents[2] / "seo-machine/data_sources/modules"
    sys.path.insert(0, str(module_dir))
    from google_search_console import GoogleSearchConsole  # type: ignore

    stamp = date.today().isoformat()
    markdown_path = resolve_path(args.output, root, root / "research" / f"gsc-health-{stamp}.md")
    json_path = resolve_path(args.json_output, root, root / "research" / f"gsc-health-{stamp}.json")
    progress_path = resolve_path(
        args.progress_output,
        root,
        root / "research" / f".gsc-health-{stamp}.progress.json",
    )

    gsc = GoogleSearchConsole()
    audit: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "run_at_utc": utc_now(),
        "audit_window": stamp,
        "site_url": gsc.site_url,
        "status": "running",
        "configuration": {
            "environment_sources": load_info["sources_present"],
            "site_url_configured": env_check["site_url_configured"],
            "credentials_file_exists": env_check["credentials_file_exists"],
            "python_executable": preflight["python_executable"],
            "python_version": preflight["python_version"],
            "max_urls": args.max_urls,
            "concurrency": max(1, min(args.concurrency, 4)),
            "url_inspection_quota_note": (
                "Expect one URL Inspection API call per URL not already completed in this audit window."
            ),
        },
        "sections": {},
        "findings": [],
        "comparison": None,
        "limitations": [],
    }

    print("PHASE=sitemaps", flush=True)
    sitemap_discovery = safe_call(
        "Sitemap discovery",
        audit["limitations"],
        lambda: gsc.discover_sitemap_urls(max_urls=args.max_urls),
        {"urls": [], "sitemaps": [], "failures": [], "robots": {}},
    )
    urls = sitemap_discovery.get("urls", [])[: args.max_urls]
    if not urls:
        urls = [gsc._site_base_url()]
        audit["limitations"].append("No sitemap URLs were available; URL Inspection fell back to the site root.")
    audit["sections"]["sitemaps"] = sitemap_discovery.get("sitemaps", [])
    if sitemap_discovery.get("submitted_sitemaps_error"):
        audit["limitations"].append(
            "Search Console submitted sitemap list unavailable: "
            + sitemap_discovery["submitted_sitemaps_error"]
        )

    resume_payload: dict[str, Any] = {}
    if not args.no_resume:
        resume_source = progress_path if progress_path.is_file() else json_path
        if resume_source.is_file():
            try:
                candidate = json.loads(resume_source.read_text(encoding="utf-8"))
                if candidate.get("audit_window") == stamp and candidate.get("site_url") == gsc.site_url:
                    resume_payload = candidate
            except (OSError, json.JSONDecodeError):
                resume_payload = {}

    previous_records = normalize_audit(resume_payload).get("records", []) if resume_payload else []
    previous_by_url = {
        row.get("url"): row
        for row in previous_records
        if row.get("url") and row.get("index_status") and not row.get("error")
    }
    record_by_url = dict(previous_by_url)
    audit["sections"]["indexing"] = {
        **summarize_indexing(record_by_url.values()),
        "records": list(record_by_url.values()),
        "report_scope": "primary_sitemap_url_inspection",
        "scope_note": "This is not the all-known Page indexing dashboard aggregate.",
        "progress": {"completed": len(record_by_url), "total": len(urls)},
    }
    atomic_write_json(progress_path, audit)

    print(
        f"PHASE=url_inspection urls={len(urls)} resumed={len(previous_by_url)} "
        f"expected_new_calls={max(0, len(urls) - len(previous_by_url))}",
        flush=True,
    )

    def progress(completed: int, total: int, errors: int, result: dict[str, Any]) -> None:
        record_by_url[result["url"]] = result
        snapshot = summarize_indexing(record_by_url.values())
        audit["sections"]["indexing"] = {
            **snapshot,
            "records": [record_by_url[url] for url in urls if url in record_by_url],
            "report_scope": "primary_sitemap_url_inspection",
            "scope_note": "This is not the all-known Page indexing dashboard aggregate.",
            "progress": {"completed": completed, "total": total, "errors": errors},
        }
        atomic_write_json(progress_path, audit)
        if completed == total or completed % 5 == 0 or result.get("error"):
            print(f"INSPECTION_PROGRESS={completed}/{total} errors={errors}", flush=True)
        if result.get("error_type") == "quota_error":
            raise QuotaExhausted(result.get("error", "URL Inspection quota exhausted"))

    inspection_complete = True
    try:
        batch = gsc.inspect_urls_batch(
            urls,
            previous_results=previous_by_url,
            max_retries=max(0, args.max_retries),
            concurrency=max(1, min(args.concurrency, 4)),
            progress_callback=progress,
        )
        records = batch.get("results", [])
    except QuotaExhausted as exc:
        inspection_complete = False
        records = [record_by_url[url] for url in urls if url in record_by_url]
        audit["limitations"].append(f"URL Inspection stopped on quota error; partial results preserved: {exc}")
    except KeyboardInterrupt:
        inspection_complete = False
        records = [record_by_url[url] for url in urls if url in record_by_url]
        audit["limitations"].append("URL Inspection was interrupted; partial results were preserved for resume.")

    indexing_summary = summarize_indexing(records)
    audit["sections"]["indexing"] = {
        **indexing_summary,
        "records": records,
        "report_scope": "primary_sitemap_url_inspection",
        "scope_note": "This is not the all-known Page indexing dashboard aggregate.",
        "progress": {"completed": len(records), "total": len(urls)},
    }

    print("PHASE=search_performance", flush=True)
    performance_result = safe_call(
        "Comparable search performance",
        audit["limitations"],
        lambda: build_performance_comparison(gsc, args.days),
        ({}, []),
    )
    audit["sections"]["performance"], audit["sections"]["content_decay"] = performance_result
    audit["sections"]["cannibalization"] = safe_call(
        "Keyword cannibalization",
        audit["limitations"],
        lambda: gsc.get_keyword_cannibalization(days=args.days, min_impressions=20),
        [],
    )
    audit["sections"]["devices"] = safe_call(
        "Device performance", audit["limitations"], lambda: gsc.get_performance_by_device(days=args.days), []
    )
    audit["sections"]["countries"] = safe_call(
        "Country performance", audit["limitations"], lambda: gsc.get_performance_by_country(days=args.days), []
    )

    print("PHASE=https_and_rich_results", flush=True)
    audit["sections"]["https"] = safe_call(
        "HTTPS/TLS",
        audit["limitations"],
        lambda: gsc.get_https_report(days=args.days, urls=urls, max_urls=args.max_urls),
        {},
    )
    merchant, products = safe_call(
        "Search appearance and rich results",
        audit["limitations"],
        lambda: build_rich_result_sections(gsc, records, args.days),
        ({}, {}),
    )
    audit["sections"]["merchant_listings"] = merchant
    audit["sections"]["product_snippets"] = products

    if args.dashboard_snapshot:
        dashboard_path = resolve_path(args.dashboard_snapshot, root, args.dashboard_snapshot)
        try:
            dashboard_snapshot = load_dashboard_snapshot(dashboard_path)
            dashboard_snapshot["redirect_errors"] = assess_dashboard_redirects(dashboard_snapshot)
            audit["sections"]["dashboard"] = reconcile_dashboard_snapshot(
                dashboard_snapshot,
                audit["sections"]["indexing"],
            )
            audit["configuration"]["dashboard_snapshot"] = str(dashboard_path)
            dashboard_discovered = int(
                audit["sections"]["dashboard"].get("scope_reconciliation", {}).get("dashboard_discovered", 0)
                or 0
            )
            if dashboard_discovered > len(records):
                audit["limitations"].append(
                    f"URL Inspection covered {len(records)} of {dashboard_discovered} primary-sitemap URLs in this run; "
                    "complete sitemap coverage is supplied by the dated dashboard aggregate, not a complete live API sweep."
                )
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            audit["limitations"].append(f"Dashboard snapshot unavailable: {exc}")

    if "dashboard" not in audit["sections"]:
        audit["limitations"].append(
            "Dashboard-only verification is required for aggregate Page indexing reasons, Search Console field CWV, "
            "Manual Actions, Security Issues, and enhancement reports. Supply --dashboard-snapshot to reconcile them."
        )

    if not args.skip_cwv:
        print("PHASE=core_web_vitals", flush=True)
        cwv_urls = choose_cwv_urls(urls, args.cwv_max_urls)
        cwv = safe_call(
            "PageSpeed Insights",
            audit["limitations"],
            lambda: gsc.get_core_web_vitals_report(
                urls=cwv_urls,
                max_urls=args.cwv_max_urls,
                include_mobile=True,
                include_desktop=True,
            ),
            {},
        )
        audit["sections"]["core_web_vitals"] = cwv
        page_speed_rows = cwv.get("results", []) if isinstance(cwv, dict) else []
        page_speed_failed = bool(page_speed_rows) and all(row.get("error") for row in page_speed_rows)
        if page_speed_failed:
            audit["limitations"].append(
                "PageSpeed Insights did not return usable results; errors are preserved in the JSON artifact."
            )
        if page_speed_failed and not args.no_local_cwv_fallback:
            fallback_path = root / "research" / f"cwv-local-{stamp}-gsc-fallback.md"
            fallback = run_local_cwv(root, cwv_urls, fallback_path)
            if fallback.get("ok"):
                audit["sections"]["core_web_vitals"]["lab_fallback_report"] = fallback["report"]
                audit["sections"]["core_web_vitals"]["lab_fallback_results"] = fallback["results"]
                audit["sections"]["core_web_vitals"]["lab_fallback_source"] = (
                    "Local Lighthouse synthetic lab data; not Search Console/CrUX field data."
                )
            else:
                audit["limitations"].append(
                    "Local Lighthouse fallback failed: " + str(fallback.get("error") or "unknown error")
                )
    else:
        if audit["sections"].get("dashboard", {}).get("core_web_vitals"):
            audit["limitations"].append(
                "PageSpeed/Lighthouse checks were skipped by command option; dated Search Console field-CWV "
                "dashboard evidence is included."
            )
        else:
            audit["limitations"].append("Core Web Vitals checks were skipped by command option.")

    previous_path = resolve_path(args.previous, root, args.previous) if args.previous else find_previous_audit(root, json_path)
    if previous_path and previous_path.is_file():
        try:
            previous_payload = json.loads(previous_path.read_text(encoding="utf-8"))
            current_for_compare = {**audit, "sections": audit["sections"]}
            audit["comparison"] = {
                "previous_artifact": str(previous_path),
                **compare_audits(previous_payload, current_for_compare),
            }
        except (OSError, json.JSONDecodeError) as exc:
            audit["limitations"].append(f"Previous audit comparison unavailable: {exc}")

    audit["status"] = "complete" if inspection_complete and len(records) == len(urls) else "partial"
    audit["completed_at_utc"] = utc_now()
    audit["findings"] = build_findings(audit)
    atomic_write_json(json_path, audit)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.write_text(render_markdown(audit), encoding="utf-8")
    atomic_write_json(progress_path, audit)

    print(f"STATUS={audit['status']}")
    print(f"URLS_DISCOVERED={len(urls)}")
    print(f"URLS_INSPECTED={len(records)}")
    print(f"INDEXING_SUMMARY={json.dumps(indexing_summary['summary'])}")
    print(f"FINDINGS={len(audit['findings'])}")
    print(f"MARKDOWN_REPORT={markdown_path}")
    print(f"JSON_REPORT={json_path}")
    print(f"PROGRESS_CHECKPOINT={progress_path}")
    return 0 if audit["status"] == "complete" else 3


if __name__ == "__main__":
    raise SystemExit(main())
