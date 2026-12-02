#!/usr/bin/env python3
"""Create a read-only GSC + GA4 + optional PostHog CTR report."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Any
from urllib.parse import urlparse


POSITION_BANDS = (
    (1.0, 3.99, "1-3"),
    (4.0, 6.99, "4-6"),
    (7.0, 10.99, "7-10"),
    (11.0, 15.99, "11-15"),
    (16.0, 20.99, "16-20"),
    (21.0, math.inf, "21+"),
)
CTA_EVENTS = set()
CONVERSION_EVENTS = set()


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cta-event", action="append", default=[], help="PostHog CTA event; repeat as needed")
    parser.add_argument("--conversion-event", action="append", default=[], help="PostHog conversion event; repeat as needed")
    parser.add_argument("--days", type=int, default=28)
    parser.add_argument("--end-lag-days", type=int, default=3)
    parser.add_argument("--min-impressions", type=int, default=50)
    parser.add_argument("--max-position", type=float, default=20.0)
    parser.add_argument("--top", type=int, default=25)
    parser.add_argument("--output-dir", default="research")
    parser.add_argument("--no-write", action="store_true")
    return parser.parse_args()


def repository_root() -> Path:
    return Path.cwd().resolve()


def load_configuration(root: Path) -> None:
    try:
        from dotenv import load_dotenv
    except ImportError as exc:
        raise RuntimeError("Run with the repository .venv; python-dotenv is missing") from exc
    load_dotenv(root / ".env", override=False)
    load_dotenv(root / "config/.env", override=False)
    for key in ("GSC_CREDENTIALS_PATH", "GA4_CREDENTIALS_PATH"):
        raw = os.getenv(key)
        if not raw:
            continue
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = root / path
        os.environ[key] = str(path.resolve())


def normalize_path(value: str) -> str:
    if not value or value == "(not set)":
        return ""
    parsed = urlparse(value)
    path = parsed.path if parsed.scheme or parsed.netloc else value.split("?", 1)[0]
    path = re.sub(r"/{2,}", "/", path or "/")
    return path.rstrip("/") or "/"


def band(position: float) -> str:
    for low, high, label in POSITION_BANDS:
        if low <= position <= high:
            return label
    return "unknown"


def fetch_gsc(aggregator: Any, start: date, end: date) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    base = {
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "rowLimit": 25000,
        "dataState": "final",
    }
    response = aggregator.gsc.service.searchanalytics().query(
        siteUrl=aggregator.gsc.site_url,
        body={**base, "dimensions": ["page"]},
    ).execute()
    pages: dict[str, Any] = {}
    for row in response.get("rows", []):
        path = normalize_path(row.get("keys", [""])[0])
        if not path:
            continue
        clicks = float(row.get("clicks", 0) or 0)
        impressions = float(row.get("impressions", 0) or 0)
        position = float(row.get("position", 0) or 0)
        current = pages.setdefault(path, {
            "url": row["keys"][0],
            "clicks": 0.0,
            "impressions": 0.0,
            "ctr": 0.0,
            "position": 0.0,
            "_position_weight": 0.0,
        })
        if impressions > current["impressions"]:
            current["url"] = row["keys"][0]
        current["clicks"] += clicks
        current["impressions"] += impressions
        current["_position_weight"] += position * impressions
    for page in pages.values():
        impressions = page["impressions"]
        page["ctr"] = page["clicks"] / impressions if impressions else 0.0
        page["position"] = page.pop("_position_weight") / impressions if impressions else 0.0

    response = aggregator.gsc.service.searchanalytics().query(
        siteUrl=aggregator.gsc.site_url,
        body={**base, "dimensions": ["query", "page"]},
    ).execute()
    queries: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in response.get("rows", []):
        keys = row.get("keys", [])
        if len(keys) < 2:
            continue
        queries[normalize_path(keys[1])].append({
            "query": keys[0],
            "clicks": float(row.get("clicks", 0) or 0),
            "impressions": float(row.get("impressions", 0) or 0),
            "ctr": float(row.get("ctr", 0) or 0),
            "position": float(row.get("position", 0) or 0),
        })
    for values in queries.values():
        values.sort(key=lambda item: (item["impressions"], item["clicks"]), reverse=True)
    return pages, queries


def exact_filter(field: str, value: str) -> Any:
    from google.analytics.data_v1beta.types import Filter, FilterExpression
    return FilterExpression(filter=Filter(
        field_name=field,
        string_filter=Filter.StringFilter(
            match_type=Filter.StringFilter.MatchType.EXACT,
            value=value,
            case_sensitive=False,
        ),
    ))


def fetch_ga4(aggregator: Any, start: date, end: date) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from google.analytics.data_v1beta.types import (
        DateRange,
        Dimension,
        FilterExpression,
        FilterExpressionList,
        Metric,
        RunReportRequest,
    )
    request = RunReportRequest(
        property=f"properties/{aggregator.ga.property_id}",
        date_ranges=[DateRange(start_date=start.isoformat(), end_date=end.isoformat())],
        dimensions=[Dimension(name="landingPage")],
        metrics=[
            Metric(name="sessions"),
            Metric(name="engagedSessions"),
            Metric(name="engagementRate"),
            Metric(name="averageSessionDuration"),
            Metric(name="keyEvents"),
        ],
        dimension_filter=FilterExpression(and_group=FilterExpressionList(expressions=[
            exact_filter("sessionSource", "google"),
            exact_filter("sessionMedium", "organic"),
        ])),
        order_bys=[{"metric": {"metric_name": "sessions"}, "desc": True}],
        limit=10000,
    )
    response = aggregator.ga.client.run_report(request)
    pages: dict[str, Any] = {}
    for row in response.rows:
        path = normalize_path(row.dimension_values[0].value)
        if not path:
            continue
        values = row.metric_values
        pages[path] = {
            "sessions": int(float(values[0].value or 0)),
            "engaged_sessions": int(float(values[1].value or 0)),
            "engagement_rate": float(values[2].value or 0),
            "average_session_duration_seconds": float(values[3].value or 0),
            "key_events": float(values[4].value or 0),
        }

    event_request = RunReportRequest(
        property=f"properties/{aggregator.ga.property_id}",
        date_ranges=[DateRange(start_date=start.isoformat(), end_date=end.isoformat())],
        dimensions=[Dimension(name="eventName")],
        metrics=[Metric(name="eventCount")],
        order_bys=[{"metric": {"metric_name": "eventCount"}, "desc": True}],
        limit=50,
    )
    response = aggregator.ga.client.run_report(event_request)
    events = [
        {"event": row.dimension_values[0].value, "count": int(float(row.metric_values[0].value or 0))}
        for row in response.rows
    ]
    return pages, events


def posthog_host(raw: str) -> str:
    return raw.rstrip("/").replace("eu.i.posthog.com", "eu.posthog.com").replace("us.i.posthog.com", "us.posthog.com")


def fetch_posthog(start: date, end: date) -> dict[str, Any]:
    token = os.getenv("POSTHOG_PERSONAL_API_KEY")
    project_id = os.getenv("POSTHOG_PROJECT_ID")
    if not token or not project_id or not CTA_EVENTS or not CONVERSION_EVENTS:
        return {
            "status": "unavailable",
            "reason": "PostHog credentials, project and explicit CTA/conversion events are required",
            "by_path": {},
        }
    host = posthog_host(os.getenv("POSTHOG_API_HOST") or os.getenv("NEXT_PUBLIC_POSTHOG_HOST") or "https://eu.posthog.com")
    event_names = ", ".join("'" + value.replace("'", "''") + "'" for value in sorted(CTA_EVENTS | CONVERSION_EVENTS))
    query = f"""
SELECT event, toString(timestamp), properties.session_id, properties.page_path,
       properties.first_utm_source, properties.first_utm_medium
FROM events
WHERE event IN ({event_names})
  AND timestamp >= toDateTime('{start.isoformat()} 00:00:00')
  AND timestamp < toDateTime('{(end + timedelta(days=1)).isoformat()} 00:00:00')
LIMIT 10000
""".strip()
    request = urllib.request.Request(
        f"{host}/api/projects/{project_id}/query/",
        data=json.dumps({"query": {"kind": "HogQLQuery", "query": query}}).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            payload = json.loads(response.read().decode())
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as exc:
        return {"status": "error", "reason": f"PostHog query failed: {type(exc).__name__}", "by_path": {}}

    sessions: dict[str, dict[str, Any]] = defaultdict(lambda: {"paths": [], "events": set(), "google": False})
    for row in payload.get("results", []):
        if len(row) < 6 or not row[2]:
            continue
        event, timestamp, session_id, page_path, source, medium = row[:6]
        session = sessions[str(session_id)]
        session["events"].add(str(event))
        session["google"] = source == "google" and medium in {"search", "organic"}
        if event in CTA_EVENTS and page_path:
            session["paths"].append((str(timestamp), normalize_path(str(page_path))))

    by_path: dict[str, Any] = defaultdict(lambda: {"cta_sessions": 0, **{f"{event}_sessions": 0 for event in CONVERSION_EVENTS}})
    for session in sessions.values():
        if not session["google"] or not session["paths"]:
            continue
        path = sorted(session["paths"])[0][1]
        by_path[path]["cta_sessions"] += 1
        for event in CONVERSION_EVENTS:
            if event in session["events"]:
                by_path[path][f"{event}_sessions"] += 1
    return {"status": "available", "reason": None, "queried_rows": len(payload.get("results", [])), "by_path": dict(by_path)}


def content_update(root: Path, path: str) -> str | None:
    """Optional workspace JSON mapping of URL paths to last content update dates."""
    mapping = root / "content-updates.json"
    if not mapping.is_file():
        return None
    value = json.loads(mapping.read_text(encoding="utf-8")).get(path)
    if value is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(value)):
        raise ValueError(f"Invalid content update date for {path}")
    return value


def confidence(sessions: int, posthog: dict[str, Any] | None) -> str:
    if posthog and posthog.get("cta_sessions", 0) >= 5:
        return "conversion-supported"
    if sessions >= 20:
        return "high engagement sample"
    if sessions >= 5:
        return "medium engagement sample"
    if sessions:
        return "low engagement sample"
    return "search-only"


def analyze(
    root: Path,
    pages: dict[str, Any],
    queries: dict[str, list[dict[str, Any]]],
    ga_pages: dict[str, Any],
    ga_events: list[dict[str, Any]],
    posthog: dict[str, Any],
    start: date,
    end: date,
    args: argparse.Namespace,
) -> dict[str, Any]:
    eligible = [p for p in pages.values() if p["impressions"] >= args.min_impressions and p["position"] <= args.max_position]
    baselines = {
        label: median([p["ctr"] for p in eligible if band(p["position"]) == label and p["ctr"] > 0])
        for _, _, label in POSITION_BANDS
        if any(band(p["position"]) == label and p["ctr"] > 0 for p in eligible)
    }
    ga_values = [p for p in ga_pages.values() if p["sessions"]]
    median_engagement = median([p["engagement_rate"] for p in ga_values]) if ga_values else 0.0
    median_duration = median([p["average_session_duration_seconds"] for p in ga_values]) if ga_values else 0.0
    opportunities = []
    anomalies = []
    for path, page in pages.items():
        ga = ga_pages.get(path, {})
        ph = posthog.get("by_path", {}).get(path)
        sessions = int(ga.get("sessions", 0))
        target = baselines.get(band(page["position"]), page["ctr"])
        gap = max(0.0, target - page["ctr"])
        modeled_clicks = page["impressions"] * gap
        engagement = float(ga.get("engagement_rate", 0) or 0)
        duration = float(ga.get("average_session_duration_seconds", 0) or 0)
        if sessions:
            quality = max(0.5, min(2.0, ((engagement / (median_engagement or 1)) + (duration / (median_duration or 1))) / 2))
            sample = 1.0 if sessions >= 20 else 0.8 if sessions >= 5 else 0.6
        else:
            quality, sample = 0.75, 0.5
        conversion_boost = 1.0
        if ph and ph.get("cta_sessions", 0) >= 5:
            conversion_boost += min(0.5, max((ph.get(f"{event}_sessions", 0) for event in CONVERSION_EVENTS), default=0) / ph["cta_sessions"])
        updated = content_update(root, path)
        recently_changed = bool(updated and updated >= start.isoformat())
        is_anomaly = sessions >= 5 and sessions > max(5.0, page["clicks"] * 1.5)
        if is_anomaly:
            action = "audit_tracking_before_ctr_action"
        elif gap <= 0:
            action = "no_ctr_gap_against_site_baseline"
        elif recently_changed:
            action = "monitor_recent_change"
        elif sessions >= 5 and (engagement >= median_engagement or duration >= median_duration):
            action = "test_title_and_description"
        elif sessions >= 5:
            action = "repair_intent_or_opening_before_more_clicks"
        elif gap:
            action = "inspect_snippet_and_collect_more_engagement_data"
        else:
            action = "inspect_snippet_and_collect_more_engagement_data"
        if is_anomaly:
            anomalies.append({
                "path": path,
                "gsc_clicks": page["clicks"],
                "ga4_google_organic_sessions": sessions,
                "reason": "GA4 sessions materially exceed GSC web clicks; inspect attribution or Google-surface differences",
            })
        if page["impressions"] < args.min_impressions or page["position"] > args.max_position:
            continue
        opportunities.append({
            "path": path,
            **page,
            "position_band": band(page["position"]),
            "site_band_median_ctr": target,
            "ctr_gap": gap,
            "modeled_additional_clicks_at_site_median": modeled_clicks,
            "ga4": ga or None,
            "posthog": ph,
            "confidence": confidence(sessions, ph),
            "updated_at": updated,
            "changed_after_window": recently_changed,
            "recommended_action": action,
            "priority_score": modeled_clicks * quality * sample * conversion_boost * (0.1 if is_anomaly else 1.0),
            "top_queries": queries.get(path, [])[:5],
        })
    opportunities.sort(key=lambda item: (item["priority_score"], item["impressions"]), reverse=True)
    gsc_clicks = sum(p["clicks"] for p in pages.values())
    ga_sessions = sum(p["sessions"] for p in ga_pages.values())
    ga_event_names = {item["event"] for item in ga_events}
    return {
        "schema_version": "site-conversion-aware-ctr/v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "period": {"start_date": start.isoformat(), "end_date": end.isoformat(), "days": args.days, "data_state": "final"},
        "filters": {"min_impressions": args.min_impressions, "max_position": args.max_position},
        "summary": {
            "gsc_pages": len(pages),
            "gsc_clicks": gsc_clicks,
            "gsc_impressions": sum(p["impressions"] for p in pages.values()),
            "ga4_google_organic_landing_pages": len(ga_pages),
            "ga4_google_organic_sessions": ga_sessions,
            "ga4_to_gsc_click_coverage": ga_sessions / gsc_clicks if gsc_clicks else None,
            "ga4_key_events": sum(p["key_events"] for p in ga_pages.values()),
            "ga4_rich_funnel_events_present": sorted(ga_event_names & (CTA_EVENTS | CONVERSION_EVENTS)),
            "ga4_median_engagement_rate": median_engagement,
            "ga4_median_average_session_duration_seconds": median_duration,
            "posthog_status": posthog.get("status"),
            "posthog_reason": posthog.get("reason"),
            "position_band_median_ctr": baselines,
        },
        "ga4_event_inventory": ga_events,
        "tracking_anomalies": anomalies,
        "opportunities": opportunities,
    }


def percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.2f}%"


def markdown(report: dict[str, Any], top: int) -> str:
    summary = report["summary"]
    lines = [
        "# Conversion-aware CTR analysis",
        "",
        f"Generated: {report['generated_at']}",
        f"Period: {report['period']['start_date']} to {report['period']['end_date']} ({report['period']['data_state']} data)",
        "",
        "## Measurement summary",
        "",
        f"- GSC: {summary['gsc_impressions']:,.0f} impressions and {summary['gsc_clicks']:,.0f} clicks across {summary['gsc_pages']} pages.",
        f"- GA4: {summary['ga4_google_organic_sessions']:,} measured Google-organic landing sessions across {summary['ga4_google_organic_landing_pages']} pages.",
        f"- GA4/GSC observed coverage: {percent(summary['ga4_to_gsc_click_coverage'])}. GA4 is consent-limited and directional.",
        f"- GA4 key events from Google-organic landing sessions: {summary['ga4_key_events']:,.0f}.",
        f"- PostHog funnel evidence: {summary['posthog_status']}" + (f" — {summary['posthog_reason']}." if summary.get("posthog_reason") else "."),
        "",
        "## Position-band baselines",
        "",
        "These are the site's empirical median CTRs among eligible pages earning at least one click, not external forecasts.",
        "",
        "| Position band | Median CTR |",
        "|---|---:|",
    ]
    for label, value in summary["position_band_median_ctr"].items():
        lines.append(f"| {label} | {percent(value)} |")
    lines += [
        "",
        "## Prioritized opportunities",
        "",
        "| Page | GSC | GA4 post-click sample | Confidence | Action | Modeled clicks to site median |",
        "|---|---:|---:|---|---|---:|",
    ]
    for item in report["opportunities"][:top]:
        ga = item.get("ga4") or {}
        ga_text = "none" if not ga else f"{ga['sessions']} sessions; {percent(ga['engagement_rate'])} engaged; {ga['average_session_duration_seconds']:.0f}s avg"
        gsc = f"{item['impressions']:,.0f} imp; {percent(item['ctr'])}; pos {item['position']:.1f}"
        lines.append(
            f"| `{item['path']}` | {gsc} | {ga_text} | {item['confidence']} | {item['recommended_action']} | "
            f"{item['modeled_additional_clicks_at_site_median']:.1f} |"
        )
    lines += ["", "## Query-language clues", ""]
    for item in report["opportunities"][: min(top, 15)]:
        if item["top_queries"]:
            clues = "; ".join(
                f"{q['query']} ({q['impressions']:,.0f} impressions, position {q['position']:.1f})"
                for q in item["top_queries"][:4]
            )
            lines.append(f"- `{item['path']}`: {clues}")
    lines += ["", "## Tracking diagnostics", ""]
    if summary["ga4_key_events"] == 0:
        lines.append("- GA4 has no observed key events for Google-organic landing sessions, so it cannot yet support conversion-aware ranking by itself.")
    if not summary["ga4_rich_funnel_events_present"]:
        lines.append("- GA4 has no events matching the supplied CTA/conversion taxonomy. Check event configuration and optional PostHog evidence.")
    for anomaly in report["tracking_anomalies"]:
        lines.append(
            f"- `{anomaly['path']}`: {anomaly['ga4_google_organic_sessions']} GA4 Google-organic sessions versus "
            f"{anomaly['gsc_clicks']:.0f} GSC clicks. {anomaly['reason']}."
        )
    if not report["tracking_anomalies"]:
        lines.append("- No page-level GA4-over-GSC anomalies crossed the configured threshold.")
    lines += [
        "",
        "## Interpretation rules",
        "",
        "- GSC is authoritative for Google search impressions, clicks, CTR, position, and query wording.",
        "- GA4 is a consent-limited post-click sample; low sample sizes lower confidence.",
        "- A page changed during or after the measurement window should be monitored before another snippet rewrite.",
        "- Modeled click gains show the gap to the site's own position-band median and are not forecasts.",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    args = arguments()
    CTA_EVENTS.update(args.cta_event)
    CONVERSION_EVENTS.update(args.conversion_event)
    if args.days < 1 or args.end_lag_days < 0 or args.min_impressions < 0 or args.top < 1:
        raise SystemExit("days/top must be positive; lag/impressions cannot be negative")
    root = repository_root()
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "seo-machine/data_sources/modules"))
    load_configuration(root)
    from types import SimpleNamespace
    try:
        from google_search_console import GoogleSearchConsole
        from google_analytics import GoogleAnalytics
        aggregator = SimpleNamespace(gsc=GoogleSearchConsole(), ga=GoogleAnalytics())
    except (ImportError, ValueError, OSError) as exc:
        raise SystemExit(f"CTR setup blocked: GSC and GA4 packages, property IDs and readable credential files are required ({type(exc).__name__}).") from exc
    end = (datetime.now() - timedelta(days=args.end_lag_days)).date()
    start = end - timedelta(days=args.days - 1)
    pages, queries = fetch_gsc(aggregator, start, end)
    ga_pages, ga_events = fetch_ga4(aggregator, start, end)
    posthog = fetch_posthog(start, end)
    report = analyze(root, pages, queries, ga_pages, ga_events, posthog, start, end, args)
    rendered = markdown(report, args.top)
    if args.no_write:
        print(rendered)
        return 0
    output = Path(args.output_dir)
    if not output.is_absolute():
        output = root / output
    output.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().date().isoformat()
    md_path = output / f"conversion-aware-ctr-{stamp}.md"
    json_path = output / f"conversion-aware-ctr-{stamp}.json"
    md_path.write_text(rendered, encoding="utf-8")
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(md_path)
    print(json_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
