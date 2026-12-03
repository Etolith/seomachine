#!/usr/bin/env python3
"""Shared utilities for repeatable Google Search Console health audits."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional
from urllib.parse import urlparse


SCHEMA_VERSION = "gsc-health/v2"
MIN_PYTHON = (3, 10)
REQUIRED_MODULES = (
    "googleapiclient",
    "google.oauth2",
    "requests",
    "dotenv",
)


def repo_root() -> Path:
    return Path.cwd().resolve()


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse simple dotenv assignments without executing shell syntax."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values

    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[key] = value
    return values


def load_environment(root: Path, environ: Optional[dict[str, str]] = None) -> dict[str, Any]:
    """Load root .env first, then integration .env, without exposing values."""
    target = environ if environ is not None else os.environ
    sources = [root / ".env", root / "config" / ".env"]
    loaded: list[str] = []
    present: list[str] = []

    for source in sources:
        if not source.is_file():
            continue
        present.append(str(source))
        for key, value in parse_env_file(source).items():
            if key not in target:
                target[key] = value
                loaded.append(key)

    return {
        "sources_checked": [str(path) for path in sources],
        "sources_present": present,
        "loaded_keys": sorted(set(loaded)),
    }


def validate_environment(root: Path, environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """Validate GSC configuration while returning no secret values."""
    source = environ if environ is not None else os.environ
    errors: list[str] = []
    site_url = (source.get("GSC_SITE_URL") or "").strip()
    raw_credentials = (source.get("GSC_CREDENTIALS_PATH") or "").strip()

    if not site_url:
        errors.append("GSC_SITE_URL is not configured.")

    credentials_path: Optional[Path] = None
    if not raw_credentials:
        errors.append("GSC_CREDENTIALS_PATH is not configured.")
    else:
        credentials_path = Path(raw_credentials).expanduser()
        if not credentials_path.is_absolute():
            credentials_path = root / credentials_path
        credentials_path = credentials_path.resolve()
        if not credentials_path.is_file():
            errors.append("GSC_CREDENTIALS_PATH does not resolve to an existing file.")
        elif not os.access(credentials_path, os.R_OK):
            errors.append("GSC_CREDENTIALS_PATH is not readable.")

    return {
        "ok": not errors,
        "errors": errors,
        "site_url_configured": bool(site_url),
        "credentials_path_configured": bool(raw_credentials),
        "credentials_file_exists": bool(credentials_path and credentials_path.is_file()),
        "credentials_file_readable": bool(
            credentials_path and credentials_path.is_file() and os.access(credentials_path, os.R_OK)
        ),
        "credentials_path": str(credentials_path) if credentials_path else None,
    }


def runtime_preflight() -> dict[str, Any]:
    """Check Python, required modules, and working XML support."""
    errors: list[str] = []
    if sys.version_info < MIN_PYTHON:
        errors.append(
            f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+ is required; found "
            f"{sys.version_info.major}.{sys.version_info.minor}."
        )

    missing = []
    for name in REQUIRED_MODULES:
        try:
            if importlib.util.find_spec(name) is None:
                missing.append(name)
        except ModuleNotFoundError:
            missing.append(name)
    if missing:
        errors.append("Missing required modules: " + ", ".join(missing))

    xml_ok = True
    try:
        from xml.etree import ElementTree as ET

        ET.fromstring(b"<urlset />")
    except Exception as exc:  # pragma: no cover - depends on local runtime damage
        xml_ok = False
        errors.append(f"Python XML support is unavailable: {exc}")

    return {
        "ok": not errors,
        "errors": errors,
        "python_executable": sys.executable,
        "python_version": ".".join(map(str, sys.version_info[:3])),
        "missing_modules": missing,
        "xml_support": xml_ok,
    }


def atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
    ) as handle:
        json.dump(payload, handle, indent=2, sort_keys=False)
        handle.write("\n")
        temp_path = Path(handle.name)
    temp_path.replace(path)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def classify_segment(url: str) -> str:
    path = urlparse(url).path or "/"
    if path == "/":
        return "home"
    if path.startswith("/blog/") and "/tag/" in path:
        return "blog_tag"
    if path.startswith("/blog/"):
        return "blog_content"
    if path == "/compare" or path.startswith("/compare/"):
        return "compare"
    if path.startswith("/visuals/"):
        return "visual"
    return path.strip("/").split("/", 1)[0]


def classify_url_type(url: str) -> str:
    """Generic route hints; classify custom core landing paths with GSC_CORE_PATHS."""
    path = urlparse(url).path.rstrip("/") or "/"
    if path == "/": return "core_page"
    if path == "/compare" or path.startswith("/compare/"): return "commercial_comparison"
    if is_core_url(url): return "commercial_landing"
    if path in {"/privacy", "/terms", "/cookies", "/refunds", "/subprocessors"}: return "legal"
    if path == "/blog": return "blog_index"
    if "/tag/" in path: return "tag_archive"
    if path.endswith("/series"): return "series_index"
    if "/series/" in path: return "series_archive"
    if path.startswith("/blog/"): return "article"
    if path.startswith("/visuals/"): return "visual"
    return "other"


def is_core_url(url: str) -> bool:
    path = urlparse(url).path.rstrip("/") or "/"
    exact = {
        "/",
        "/pricing",
        "/trial",
        "/how-it-works",
        "/methodology",
        "/compare",
    }
    if path in exact or path.startswith("/compare/"):
        return True
    configured = {item.strip() for item in os.getenv("GSC_CORE_PATHS", "").split(",") if item.strip()}
    return path in configured


def canonical_reason(row: Mapping[str, Any]) -> str:
    if row.get("error"):
        return row.get("error_type") or "inspection_error"
    return str(row.get("coverage_state") or row.get("indexing_state") or "UNKNOWN")


def summarize_indexing(records: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    rows = list(records)
    summary = {
        "total": len(rows),
        "indexed": 0,
        "not_indexed": 0,
        "errors": 0,
        "core_exclusions": 0,
    }
    reason_counts: Counter[str] = Counter()
    segment_counts: Counter[str] = Counter()
    url_type_counts: Counter[str] = Counter()
    excluded_by_url_type: Counter[str] = Counter()
    categories: Counter[str] = Counter()

    for row in rows:
        url = str(row.get("url") or "")
        segment_counts[classify_segment(url)] += 1
        url_type = classify_url_type(url)
        url_type_counts[url_type] += 1
        if row.get("error"):
            summary["errors"] += 1
            reason_counts[canonical_reason(row)] += 1
            categories["inspection_api_error"] += 1
            continue
        if row.get("index_status") == "PASS":
            summary["indexed"] += 1
            categories["indexed"] += 1
            continue

        summary["not_indexed"] += 1
        excluded_by_url_type[url_type] += 1
        if is_core_url(url):
            summary["core_exclusions"] += 1
        reason = canonical_reason(row)
        reason_counts[reason] += 1
        lowered = reason.lower()
        if "discovered" in lowered:
            categories["discovered_currently_not_indexed"] += 1
        elif "crawled" in lowered:
            categories["crawled_currently_not_indexed"] += 1
        elif "duplicate" in lowered or "canonical" in lowered:
            categories["duplicate_or_canonical"] += 1
        elif "robots" in lowered:
            categories["blocked_by_robots"] += 1
        elif "noindex" in lowered:
            categories["noindex"] += 1
        elif "redirect" in lowered:
            categories["redirect"] += 1
        elif "soft 404" in lowered:
            categories["soft_404"] += 1
        elif "unknown to google" in lowered:
            categories["unknown_to_google"] += 1
        else:
            categories["other_exclusion"] += 1

    return {
        "summary": summary,
        "reason_counts": dict(reason_counts.most_common()),
        "category_counts": dict(categories.most_common()),
        "segment_counts": dict(segment_counts.most_common()),
        "url_type_counts": dict(url_type_counts.most_common()),
        "excluded_by_url_type": dict(excluded_by_url_type.most_common()),
    }


def normalize_audit(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Read v2 and practical historical report shapes without treating them as current."""
    sections = payload.get("sections") if isinstance(payload.get("sections"), Mapping) else {}
    indexing = sections.get("indexing") if isinstance(sections.get("indexing"), Mapping) else {}

    record_candidates = (
        indexing.get("records"),
        payload.get("records"),
        payload.get("issues"),
        payload.get("indexing_issues"),
    )
    records: list[dict[str, Any]] = []
    for candidate in record_candidates:
        if isinstance(candidate, list):
            records = [dict(row) for row in candidate if isinstance(row, Mapping)]
            break

    sitemap_candidates = sections.get("sitemaps"), payload.get("sitemaps")
    sitemaps: list[dict[str, Any]] = []
    for candidate in sitemap_candidates:
        if isinstance(candidate, list):
            sitemaps = [dict(row) for row in candidate if isinstance(row, Mapping)]
            break

    performance = sections.get("performance") if isinstance(sections.get("performance"), Mapping) else {}
    cwv = sections.get("core_web_vitals") if isinstance(
        sections.get("core_web_vitals"), Mapping
    ) else {}

    return {
        "schema_version": payload.get("schema_version") or "legacy",
        "run_at_utc": payload.get("run_at_utc") or payload.get("generated_at"),
        "site_url": payload.get("site_url"),
        "records": records,
        "indexing_summary": indexing.get("summary") or payload.get("summary") or {},
        "sitemaps": sitemaps,
        "performance": dict(performance),
        "core_web_vitals": dict(cwv),
    }


def load_audit(path: Path) -> dict[str, Any]:
    return normalize_audit(json.loads(path.read_text(encoding="utf-8")))


def normalize_dashboard_snapshot(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize manually captured dashboard-only evidence and retain its dates."""
    page_indexing = payload.get("page_indexing") if isinstance(payload.get("page_indexing"), Mapping) else {}
    primary_sitemap = (
        page_indexing.get("primary_sitemap")
        if isinstance(page_indexing.get("primary_sitemap"), Mapping)
        else {}
    )
    all_known = page_indexing.get("all_known") if isinstance(page_indexing.get("all_known"), Mapping) else {}
    performance = payload.get("performance") if isinstance(payload.get("performance"), Mapping) else {}
    return {
        "schema_version": payload.get("schema_version") or "gsc-dashboard/v1",
        "source": payload.get("source") or "manual_search_console_dashboard_capture",
        "captured_at": payload.get("captured_at"),
        "account": payload.get("account"),
        "property": payload.get("property"),
        "data_updated": dict(payload.get("data_updated") or {}),
        "page_indexing": {
            "primary_sitemap": dict(primary_sitemap),
            "all_known": dict(all_known),
        },
        "core_web_vitals": dict(payload.get("core_web_vitals") or {}),
        "https": dict(payload.get("https") or {}),
        "enhancements": dict(payload.get("enhancements") or {}),
        "manual_actions": dict(payload.get("manual_actions") or {}),
        "security_issues": dict(payload.get("security_issues") or {}),
        "merchant_listings": dict(payload.get("merchant_listings") or {}),
        "redirect_errors": dict(payload.get("redirect_errors") or {}),
        "performance": dict(performance),
        "low_ctr_opportunities": dict(payload.get("low_ctr_opportunities") or {}),
        "notes": list(payload.get("notes") or []),
    }


def load_dashboard_snapshot(path: Path) -> dict[str, Any]:
    return normalize_dashboard_snapshot(json.loads(path.read_text(encoding="utf-8")))


def reconcile_dashboard_snapshot(
    snapshot: Mapping[str, Any],
    indexing: Mapping[str, Any],
) -> dict[str, Any]:
    """Compare only like-for-like sitemap coverage and keep all-known totals separate."""
    normalized = normalize_dashboard_snapshot(snapshot)
    primary = normalized["page_indexing"]["primary_sitemap"]
    all_known = normalized["page_indexing"]["all_known"]
    inspection_summary = dict(indexing.get("summary") or {})
    discovered = int(primary.get("discovered", 0) or 0)
    inspected = int(inspection_summary.get("total", 0) or 0)
    scope_complete = bool(discovered and inspected >= discovered)

    differences: dict[str, Optional[int]] = {
        "indexed": None,
        "not_indexed": None,
    }
    if scope_complete:
        differences = {
            "indexed": int(inspection_summary.get("indexed", 0) or 0) - int(primary.get("indexed", 0) or 0),
            "not_indexed": int(inspection_summary.get("not_indexed", 0) or 0) - int(primary.get("not_indexed", 0) or 0),
        }

    return {
        **normalized,
        "scope_reconciliation": {
            "dashboard_scope": "primary_sitemap_aggregate",
            "url_inspection_scope": indexing.get("report_scope") or "sitemap_url_inspection",
            "dashboard_discovered": discovered,
            "url_inspection_total": inspected,
            "like_for_like_complete": scope_complete,
            "differences_when_complete": differences,
            "scope_note": (
                "Primary-sitemap dashboard totals are comparable only with a complete inspection of the same sitemap. "
                "All-known page-indexing totals include historical and non-sitemap URLs and are reported separately."
            ),
        },
        "all_known_context": {
            **all_known,
            "comparison_policy": "context_only_not_compared_to_primary_sitemap",
        },
    }


def find_previous_audit(root: Path, current_path: Path) -> Optional[Path]:
    candidates = []
    for pattern in ("gsc-health-*.json", "gsc-indexing-export-*.json", "gsc-indexing-*.json"):
        candidates.extend((root / "research").glob(pattern))
    candidates = [path for path in candidates if path.resolve() != current_path.resolve()]
    return max(candidates, key=lambda path: path.stat().st_mtime) if candidates else None


def compare_audits(previous: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    prev = normalize_audit(previous)
    cur = normalize_audit(current)
    prev_by_url = {row.get("url"): row for row in prev["records"] if row.get("url")}
    cur_by_url = {row.get("url"): row for row in cur["records"] if row.get("url")}

    newly_indexed: list[str] = []
    newly_excluded: list[str] = []
    reason_changed: list[dict[str, str]] = []
    core_lost: list[str] = []
    persistent_exclusions: list[dict[str, Any]] = []

    for url, current_row in cur_by_url.items():
        previous_row = prev_by_url.get(url)
        if not previous_row:
            continue
        previous_pass = previous_row.get("index_status") == "PASS" or previous_row.get("type") == "indexed"
        current_pass = current_row.get("index_status") == "PASS" or current_row.get("type") == "indexed"
        if current_pass and not previous_pass:
            newly_indexed.append(url)
        elif previous_pass and not current_pass and not current_row.get("error"):
            newly_excluded.append(url)
            if is_core_url(url):
                core_lost.append(url)
        elif not current_pass and not previous_pass:
            before = canonical_reason(previous_row)
            after = canonical_reason(current_row)
            persistent_exclusions.append({
                "url": url,
                "url_type": classify_url_type(url),
                "previous_reason": before,
                "current_reason": after,
                "observed_since_at_least": prev.get("run_at_utc"),
            })
            if before != after:
                reason_changed.append({"url": url, "before": before, "after": after})

    def sitemap_error_map(rows: Iterable[Mapping[str, Any]]) -> dict[str, int]:
        result = {}
        for row in rows:
            url = row.get("url") or row.get("path")
            if url:
                result[str(url)] = int(row.get("gsc_errors", row.get("errors", 0)) or 0)
        return result

    prev_sitemaps = sitemap_error_map(prev["sitemaps"])
    cur_sitemaps = sitemap_error_map(cur["sitemaps"])
    new_sitemap_errors = [
        {"url": url, "before": prev_sitemaps.get(url, 0), "after": errors}
        for url, errors in cur_sitemaps.items()
        if errors > prev_sitemaps.get(url, 0)
    ]
    resolved_sitemap_errors = [
        {"url": url, "before": errors, "after": cur_sitemaps.get(url, 0)}
        for url, errors in prev_sitemaps.items()
        if errors > 0 and cur_sitemaps.get(url, 0) == 0
    ]

    performance_change = {}
    prev_total = prev["performance"].get("recent_total", {})
    cur_total = cur["performance"].get("recent_total", {})
    if prev_total and cur_total:
        performance_change = {
            "clicks": cur_total.get("clicks", 0) - prev_total.get("clicks", 0),
            "impressions": cur_total.get("impressions", 0) - prev_total.get("impressions", 0),
        }

    def cwv_status_map(section: Mapping[str, Any]) -> dict[tuple[str, str, str], str]:
        statuses: dict[tuple[str, str, str], str] = {}
        for row in section.get("results", []):
            url = row.get("url")
            strategy = row.get("strategy")
            if not url or not strategy:
                continue
            for metric in ("lcp", "inp", "cls"):
                status = row.get(metric, {}).get("status")
                if status:
                    statuses[(url, strategy, metric)] = status
        for row in section.get("lab_fallback_results", []):
            url = row.get("url")
            strategy = row.get("strategy")
            buckets = str(row.get("cwv_status") or "").split("/")
            if not url or not strategy:
                continue
            for metric, status in zip(("lcp", "inp", "cls"), buckets):
                if status:
                    statuses[(url, strategy, metric)] = status
        return statuses

    previous_cwv = cwv_status_map(prev["core_web_vitals"])
    current_cwv = cwv_status_map(cur["core_web_vitals"])
    rank = {"unknown": 0, "good": 1, "needs-improvement": 2, "poor": 3}
    cwv_regressions = []
    cwv_improvements = []
    for key, current_status in current_cwv.items():
        previous_status = previous_cwv.get(key)
        if not previous_status or previous_status == current_status:
            continue
        item = {
            "url": key[0],
            "strategy": key[1],
            "metric": key[2],
            "before": previous_status,
            "after": current_status,
        }
        if rank.get(current_status, 0) > rank.get(previous_status, 0):
            cwv_regressions.append(item)
        elif rank.get(current_status, 0) < rank.get(previous_status, 0):
            cwv_improvements.append(item)

    return {
        "previous_run_at_utc": prev.get("run_at_utc"),
        "newly_indexed": sorted(newly_indexed),
        "newly_excluded": sorted(newly_excluded),
        "exclusion_reason_changed": reason_changed,
        "core_pages_lost_index_coverage": sorted(core_lost),
        "persistent_exclusions": persistent_exclusions,
        "resolved_sitemap_errors": resolved_sitemap_errors,
        "new_sitemap_errors": new_sitemap_errors,
        "performance_change": performance_change,
        "cwv_regressions": cwv_regressions,
        "cwv_improvements": cwv_improvements,
    }


def finding(
    severity: str,
    title: str,
    evidence: str,
    impact: str,
    action: str,
    urls: Optional[list[str]] = None,
) -> dict[str, Any]:
    return {
        "severity": severity,
        "title": title,
        "evidence": evidence,
        "impact": impact,
        "recommended_action": action,
        "affected_urls": urls or [],
    }


def build_findings(audit: Mapping[str, Any]) -> list[dict[str, Any]]:
    sections = audit.get("sections", {})
    indexing = sections.get("indexing", {})
    records = indexing.get("records", [])
    summary = summarize_indexing(records)["summary"]
    findings: list[dict[str, Any]] = []

    total = summary["total"]
    if total >= 20 and summary["indexed"] / max(total, 1) < 0.2:
        findings.append(finding(
            "P0",
            "Severe indexing loss",
            f"Only {summary['indexed']} of {total} inspected URLs are indexed.",
            "Organic visibility may be impaired sitewide.",
            "Check robots, noindex, canonicals, server errors, and recent deployment changes immediately.",
        ))

    core_excluded = [
        row.get("url") for row in records
        if row.get("url") and row.get("index_status") != "PASS" and not row.get("error") and is_core_url(row["url"])
    ]
    if core_excluded:
        findings.append(finding(
            "P1",
            "Core or money pages excluded",
            f"{len(core_excluded)} core/commercial URL(s) failed URL Inspection.",
            "High-intent landing pages may not be eligible to rank.",
            "Resolve the exact coverage reason before lower-priority content work.",
            core_excluded,
        ))

    for sitemap in sections.get("sitemaps", []):
        url = str(sitemap.get("url") or "")
        broken = sitemap.get("reachable") is False or sitemap.get("error_type")
        if not broken:
            continue
        is_primary = urlparse(url).path.rstrip("/") == "/sitemap.xml"
        findings.append(finding(
            "P1" if is_primary else "P2",
            "Broken primary sitemap" if is_primary else "Stale or unavailable submitted sitemap",
            f"{url} returned {sitemap.get('http_status') or sitemap.get('error_type')}; "
            f"GSC errors: {sitemap.get('gsc_errors', 0)}.",
            "Discovery is impaired." if is_primary else "Search Console remains noisy and audit discovery can fail.",
            "Fix the primary sitemap immediately." if is_primary else (
                "Remove the stale Search Console submission after explicit confirmation; keep valid sitemaps submitted."
            ),
            [url],
        ))

    excluded_records = [
        row for row in records
        if row.get("url") and row.get("index_status") != "PASS" and not row.get("error")
    ]
    article_excluded = [row["url"] for row in excluded_records if classify_url_type(row["url"]) == "article"]
    archive_types = {"tag_archive", "series_archive", "series_index", "section_index", "topic_index", "blog_index"}
    archive_excluded = [row["url"] for row in excluded_records if classify_url_type(row["url"]) in archive_types]
    other_content_excluded = [
        row["url"] for row in excluded_records
        if not is_core_url(row["url"])
        and classify_url_type(row["url"]) not in archive_types | {"article"}
    ]
    if article_excluded:
        findings.append(finding(
            "P2",
            "Articles crawled but not indexed",
            f"{len(article_excluded)} article URL(s) failed sitemap URL Inspection.",
            "Pillar and supporting content cannot earn organic traffic while excluded.",
            "Prioritize strong pillar candidates; review uniqueness, intent overlap, internal links, and consolidation.",
            article_excluded[:25],
        ))
    if archive_excluded:
        findings.append(finding(
            "P2",
            "Archive and section-index pages need an indexing decision",
            f"{len(archive_excluded)} tag, series, topic, or section-index URL(s) are excluded.",
            "Thin archives consume sitemap attention without necessarily adding search value.",
            "Either improve each archive enough to deserve indexing, or remove it from the sitemap and consider noindex.",
            archive_excluded[:25],
        ))
    if other_content_excluded:
        findings.append(finding(
            "P2",
            "Other sitemap content excluded",
            f"{len(other_content_excluded)} additional non-core sitemap URL(s) are not indexed.",
            "Potentially useful pages may not receive organic traffic.",
            "Review the exact exclusion reasons and decide whether to improve, consolidate, or remove them from the sitemap.",
            other_content_excluded[:25],
        ))

    dashboard = sections.get("dashboard", {})
    primary_dashboard = dashboard.get("page_indexing", {}).get("primary_sitemap", {})
    dashboard_not_indexed = int(primary_dashboard.get("not_indexed", 0) or 0)
    dashboard_excluded_types = dict(primary_dashboard.get("excluded_url_types") or {})
    dashboard_priority_urls = [str(url) for url in primary_dashboard.get("priority_urls", []) if url]
    dashboard_persistent = [
        dict(row)
        for row in primary_dashboard.get("persistent_exclusions", [])
        if isinstance(row, Mapping) and row.get("url")
    ]
    reconciliation = dashboard.get("scope_reconciliation", {})
    if dashboard_not_indexed and not reconciliation.get("like_for_like_complete"):
        dashboard_updated = (
            primary_dashboard.get("updated_at")
            or dashboard.get("data_updated", {}).get("page_indexing")
            or "unknown"
        )
        commercial_count = int(dashboard_excluded_types.get("commercial_comparison", 0) or 0)
        article_count = int(dashboard_excluded_types.get("article", 0) or 0)
        archive_count = sum(
            int(dashboard_excluded_types.get(url_type, 0) or 0)
            for url_type in archive_types
        )
        commercial_urls = [url for url in dashboard_priority_urls if "/compare/" in url]
        article_urls = [url for url in dashboard_priority_urls if classify_url_type(url) == "article"]

        if commercial_count:
            findings.append(finding(
                "P1",
                "Commercial comparison pages are crawled but not indexed",
                f"The primary-sitemap dashboard reports {commercial_count} commercial comparison URL(s) "
                f"among {dashboard_not_indexed} exclusions, updated {dashboard_updated}.",
                "High-intent comparison pages cannot compete in organic search while excluded.",
                "Review uniqueness, search intent, canonical signals, internal links, and content depth first.",
                commercial_urls,
            ))
        if article_count:
            findings.append(finding(
                "P1" if article_count >= 10 else "P2",
                "Dashboard confirms a material article-indexing backlog",
                f"The primary-sitemap dashboard classifies {article_count} crawled-not-indexed URLs as articles.",
                "Pillar and supporting content cannot earn organic traffic while excluded.",
                "Start with the strongest pillar candidates; improve differentiation and internal linking, then request recrawl selectively.",
                article_urls,
            ))
        archive_title_conflicts = list(primary_dashboard.get("archive_title_conflicts") or [])
        if archive_count:
            findings.append(finding(
                "P1" if archive_count >= 5 or archive_title_conflicts else "P2",
                "Archive and section-index pages need an indexing decision",
                f"The dashboard classifies {archive_count} exclusions as tag, series, topic, or section-index pages; "
                f"{len(archive_title_conflicts)} archive-title conflict group(s) were also observed.",
                "Thin archives consume sitemap attention without necessarily adding search value.",
                "Either improve each archive enough to deserve indexing, or remove it from the sitemap and consider noindex.",
            ))
        if not dashboard_excluded_types:
            findings.append(finding(
                "P2",
                "Primary-sitemap exclusions reported by the dashboard",
                f"Search Console reports {dashboard_not_indexed} of {primary_dashboard.get('discovered', 'unknown')} "
                f"primary-sitemap URLs not indexed, updated {dashboard_updated}.",
                "This aggregate indicates a real content-indexing backlog even when a URL Inspection run is sampled.",
                "Complete the sitemap URL Inspection sweep and prioritize commercial pages, articles, then archive decisions.",
                dashboard_priority_urls,
            ))
        if dashboard_persistent:
            oldest = min(
                (str(row.get("observed_since_at_least")) for row in dashboard_persistent if row.get("observed_since_at_least")),
                default="unknown",
            )
            findings.append(finding(
                "P2",
                "Persistent sitemap exclusions",
                f"{len(dashboard_persistent)} dashboard-confirmed URL(s) remain excluded since at least {oldest}.",
                "Long-lived crawled-not-indexed states are less likely to be normal indexing delay.",
                "Escalate persistent commercial and pillar URLs for differentiation, consolidation, or an indexing-intent change.",
                [str(row["url"]) for row in dashboard_persistent[:25]],
            ))

    low_ctr = dashboard.get("low_ctr_opportunities", {})
    low_ctr_queries = [
        dict(row)
        for row in low_ctr.get("queries", [])
        if isinstance(row, Mapping)
        and int(row.get("impressions", 0) or 0) >= 10000
        and float(row.get("ctr_percent", 100) or 0) < 1.0
    ]
    if low_ctr_queries:
        findings.append(finding(
            "P2",
            "Large high-impression, low-CTR opportunities",
            f"{len(low_ctr_queries)} query-page pair(s) have 10,000+ impressions and under 1% CTR in the dated dashboard window.",
            "Small snippet and intent-alignment gains could produce meaningful incremental clicks from existing rankings.",
            "Preserve the identified page owner; improve title alignment, the concise opening answer, snippet wording, intent coverage, and internal links before broader rewrites.",
            list(dict.fromkeys(str(row.get("page")) for row in low_ctr_queries if row.get("page"))),
        ))

    decays = sections.get("content_decay", [])
    meaningful = [row for row in decays if row.get("change_percent", 0) <= -25 and row.get("previous_clicks", 0) >= 10]
    if meaningful:
        findings.append(finding(
            "P2",
            "Meaningful content decay",
            f"{len(meaningful)} page(s) lost at least 25% of clicks from a prior comparable period.",
            "Existing organic traffic is declining on proven pages.",
            "Inspect lost queries and refresh intent alignment, titles, content, and internal links.",
            [row.get("page") for row in meaningful[:20] if row.get("page")],
        ))

    cannibalization = sections.get("cannibalization", [])
    meaningful_cann = [row for row in cannibalization if row.get("page_count", 0) >= 2 and row.get("total_impressions", 0) >= 100]
    if meaningful_cann:
        findings.append(finding(
            "P2",
            "Meaningful keyword overlap",
            f"{len(meaningful_cann)} query cluster(s) have 100+ impressions split across pages.",
            "Google may receive mixed intent and page-ownership signals.",
            "Assign a primary page per intent and align titles, anchors, canonicals, or consolidation decisions.",
        ))

    cwv = sections.get("core_web_vitals", {})
    dashboard_cwv = dashboard.get("core_web_vitals", {})
    dashboard_cwv_problem_groups = sum(
        int(strategy.get("poor", 0) or 0) + int(strategy.get("needs_improvement", 0) or 0)
        for strategy in dashboard_cwv.values()
        if isinstance(strategy, Mapping)
    )
    poor_rows = []
    for row in cwv.get("results", []):
        statuses = [row.get(metric, {}).get("status") for metric in ("lcp", "inp", "cls")]
        if "poor" in statuses or "needs-improvement" in statuses:
            poor_rows.append(row)
    for row in cwv.get("lab_fallback_results", []):
        statuses = str(row.get("cwv_status") or "").split("/")
        if "poor" in statuses or "needs-improvement" in statuses:
            poor_rows.append(row)
    if dashboard_cwv_problem_groups:
        findings.append(finding(
            "P2",
            "Search Console field Core Web Vitals need improvement",
            f"The dashboard reports {dashboard_cwv_problem_groups} non-good mobile/desktop URL groups.",
            "Real-user performance issues can affect usability and search competitiveness.",
            "Open the affected Search Console groups, fix representative URLs, and validate the improvement.",
        ))
    elif poor_rows and not dashboard_cwv:
        findings.append(finding(
            "P2",
            "Core Web Vitals need improvement",
            f"{len(poor_rows)} PageSpeed result(s) include poor or needs-improvement metrics.",
            "Slower experiences can weaken usability and search performance.",
            "Prioritize LCP/INP/CLS diagnostics and re-measure; keep field and lab evidence separate.",
            list(dict.fromkeys(row.get("url") for row in poor_rows if row.get("url"))),
        ))

    comparison = audit.get("comparison") or {}
    if comparison.get("core_pages_lost_index_coverage"):
        findings.append(finding(
            "P1",
            "Core pages lost index coverage since the prior audit",
            f"{len(comparison['core_pages_lost_index_coverage'])} core page(s) newly failed inspection.",
            "A confirmed regression affects high-value pages.",
            "Investigate recent technical and content changes immediately.",
            comparison["core_pages_lost_index_coverage"],
        ))
    persistent = comparison.get("persistent_exclusions", [])
    if persistent and not dashboard_persistent:
        findings.append(finding(
            "P2",
            "Persistent sitemap exclusions",
            f"{len(persistent)} URL(s) remain excluded across consecutive audits; earliest comparison evidence is "
            f"{comparison.get('previous_run_at_utc') or 'unknown'}.",
            "Long-lived crawled-not-indexed states are less likely to be normal indexing delay.",
            "Escalate persistent commercial and pillar URLs for content differentiation, consolidation, or indexing-intent changes.",
            [row["url"] for row in persistent[:25]],
        ))

    manual_actions = dashboard.get("manual_actions", {}).get("status")
    security_issues = dashboard.get("security_issues", {}).get("status")
    if manual_actions and str(manual_actions).lower() not in {"none", "clear", "no_issues"}:
        findings.append(finding(
            "P0", "Manual action reported", f"Dashboard status: {manual_actions}.",
            "A manual action can suppress search visibility sitewide or by section.",
            "Open the Manual Actions report and resolve the cited violation immediately.",
        ))
    if security_issues and str(security_issues).lower() not in {"none", "clear", "no_issues"}:
        findings.append(finding(
            "P0", "Security issue reported", f"Dashboard status: {security_issues}.",
            "Security warnings can remove trust and visibility.",
            "Open the Security Issues report, remediate the compromise, and request review.",
        ))

    redirect_dashboard = dashboard.get("redirect_errors", {})
    if redirect_dashboard.get("assessment") == "resolved_unvalidated":
        findings.append(finding(
            "P2",
            "Redirect errors appear resolved but remain unvalidated",
            f"{redirect_dashboard.get('resolved_examples', 0)} live example(s) now complete in one redirect to HTTP 200.",
            "Search Console may continue showing stale historical errors until validation or recrawl.",
            "Run Validate fix in Search Console when convenient; do not present these examples as active redirect failures.",
            redirect_dashboard.get("example_urls", [])[:25],
        ))

    order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
    return sorted(findings, key=lambda row: order.get(row["severity"], 9))


def markdown_table(headers: list[str], rows: Iterable[Iterable[Any]]) -> str:
    output = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        output.append("| " + " | ".join(str(value).replace("|", "\\|") for value in row) + " |")
    return "\n".join(output)


def render_markdown(audit: Mapping[str, Any]) -> str:
    sections = audit.get("sections", {})
    indexing = sections.get("indexing", {})
    summary = indexing.get("summary", {})
    findings = audit.get("findings", [])
    dashboard = sections.get("dashboard", {})
    lines = [
        f"# Google Search Console Health Report — {str(audit.get('run_at_utc', ''))[:10]}",
        "",
        f"- Site: `{audit.get('site_url', 'unknown')}`",
        f"- Schema: `{audit.get('schema_version', SCHEMA_VERSION)}`",
        f"- Generated: {audit.get('run_at_utc', 'unknown')}",
        f"- Status: `{audit.get('status', 'unknown')}`",
        "",
        "## Executive health summary",
        "",
        (
            f"The sitemap URL Inspection report checked {summary.get('total', 0)} URLs: "
            f"{summary.get('indexed', 0)} indexed, {summary.get('not_indexed', 0)} excluded, "
            f"and {summary.get('errors', 0)} inspection/API errors."
        ),
        "",
    ]

    if dashboard and not any(item.get("severity") == "P0" for item in findings):
        lines.extend([
            "No P0 SEO emergency is present in the available evidence. Manual Actions, Security Issues, HTTPS, "
            "field Core Web Vitals, structured-data enhancements, and the primary sitemap are healthy; indexing "
            "quality is the urgent work.",
            "",
        ])
    lines.extend(["## Urgent warnings and prioritized findings", ""])

    if not findings:
        lines.append("No P0–P2 findings were detected in the available data.")
    for item in findings:
        lines.extend([
            f"### {item['severity']} — {item['title']}",
            "",
            f"- Evidence: {item['evidence']}",
            f"- Likely impact: {item['impact']}",
            f"- Recommended action: {item['recommended_action']}",
        ])
        if item.get("affected_urls"):
            lines.append("- Affected URLs: " + ", ".join(f"`{url}`" for url in item["affected_urls"][:20]))
        lines.append("")

    lines.extend(["## Sitemap status", ""])
    sitemaps = sections.get("sitemaps", [])
    if sitemaps:
        lines.append(markdown_table(
            ["Sitemap", "GSC", "robots.txt", "HTTP", "URLs", "GSC errors"],
            [
                (
                    row.get("url", ""),
                    "yes" if row.get("submitted_in_gsc") else "no",
                    "yes" if row.get("advertised_in_robots") else "no",
                    row.get("http_status") or row.get("error_type") or "unknown",
                    row.get("url_count", 0),
                    row.get("gsc_errors", 0),
                )
                for row in sitemaps
            ],
        ))
        lines.extend([
            "",
            "> Search Console sitemap-level indexed counters can be delayed or incomplete. "
            "This report reconciles them with URL Inspection and does not raise an indexing emergency from the counter alone.",
        ])
    else:
        lines.append("Sitemap data was unavailable.")

    lines.extend(["", "## Dashboard reconciliation", ""])
    if dashboard:
        primary = dashboard.get("page_indexing", {}).get("primary_sitemap", {})
        all_known = dashboard.get("all_known_context", {})
        scope = dashboard.get("scope_reconciliation", {})
        lines.extend([
            f"- Dashboard captured: {dashboard.get('captured_at') or 'unknown'}",
            f"- Dashboard page-indexing data updated: {primary.get('updated_at') or dashboard.get('data_updated', {}).get('page_indexing') or 'unknown'}",
            f"- Primary sitemap: {primary.get('discovered', 'unknown')} discovered, "
            f"{primary.get('indexed', 'unknown')} indexed, {primary.get('not_indexed', 'unknown')} not indexed",
            f"- URL Inspection coverage: {scope.get('url_inspection_total', summary.get('total', 0))} inspected; "
            f"like-for-like complete: {scope.get('like_for_like_complete', False)}",
            f"- All-known dashboard context: {all_known.get('indexed', 'unknown')} indexed, "
            f"{all_known.get('not_indexed', 'unknown')} not indexed",
            "",
            f"> {scope.get('scope_note', 'All-known historical totals are not compared directly with sitemap URL Inspection.')}",
        ])
        dashboard_types = primary.get("excluded_url_types", {})
        if dashboard_types:
            lines.extend([
                "",
                "Primary-sitemap exclusions by URL type:",
                "",
                markdown_table(["URL type", "Excluded"], dashboard_types.items()),
            ])
        dashboard_reasons = all_known.get("reason_counts", {})
        if dashboard_reasons:
            lines.extend([
                "",
                "All-known page-indexing reasons (historical/non-sitemap context only):",
                "",
                markdown_table(["Reason", "Count"], dashboard_reasons.items()),
            ])
        priority_urls = primary.get("priority_urls", [])
        if priority_urls:
            lines.extend([
                "",
                "Priority excluded URLs:",
                *[f"- `{url}`" for url in priority_urls],
            ])
        title_conflicts = primary.get("archive_title_conflicts", [])
        if title_conflicts:
            lines.extend(["", "Archive title conflicts:"])
            for conflict in title_conflicts:
                urls = ", ".join(f"`{url}`" for url in conflict.get("urls", []))
                lines.append(f"- {conflict.get('title_scope', 'archive group')}: {urls}")
        persistent_urls = primary.get("persistent_exclusions", [])
        if persistent_urls:
            lines.extend(["", "Persistent exclusions:"])
            for row in persistent_urls:
                lines.append(
                    f"- `{row.get('url', 'unknown')}` — {row.get('reason', 'unknown reason')}; "
                    f"observed since at least {row.get('observed_since_at_least', 'unknown')}"
                )
    else:
        lines.append(
            "No dated dashboard snapshot was supplied. Manually verify page-indexing aggregates, field CWV, "
            "Manual Actions, Security Issues, and enhancement reports in Search Console."
        )

    lines.extend(["", "## Sitemap URL Inspection results", ""])
    lines.append(f"Scope: `{indexing.get('report_scope', 'sitemap_url_inspection')}`.")
    lines.append("")
    breakdown = indexing.get("reason_counts", {})
    lines.append(markdown_table(
        ["Reason", "Count"],
        breakdown.items() if breakdown else [("No exclusions", 0)],
    ))
    excluded_by_type = indexing.get("excluded_by_url_type", {})
    lines.extend(["", "### Exclusions by URL type", ""])
    lines.append(markdown_table(
        ["URL type", "Excluded"],
        excluded_by_type.items() if excluded_by_type else [("No exclusions", 0)],
    ))
    core = [row for row in indexing.get("records", []) if row.get("url") and is_core_url(row["url"]) and row.get("index_status") != "PASS"]
    lines.extend(["", "### Core/money-page exclusions", ""])
    if core:
        lines.extend(f"- `{row['url']}` — {canonical_reason(row)}" for row in core)
    else:
        lines.append("No inspected core or money pages are excluded.")

    lines.extend(["", "## Search performance date ranges", ""])
    performance = sections.get("performance", {})
    if performance:
        recent = performance.get("recent_period", {})
        previous = performance.get("previous_period", {})
        recent_total = performance.get("recent_total", {})
        previous_total = performance.get("previous_total", {})
        lines.extend([
            f"- Recent API window: {recent.get('start', 'unknown')} to {recent.get('end', 'unknown')} — "
            f"{recent_total.get('clicks', 'unknown')} clicks, {recent_total.get('impressions', 'unknown')} impressions",
            f"- Previous API window: {previous.get('start', 'unknown')} to {previous.get('end', 'unknown')} — "
            f"{previous_total.get('clicks', 'unknown')} clicks, {previous_total.get('impressions', 'unknown')} impressions",
        ])
    dashboard_performance = dashboard.get("performance", {})
    if dashboard_performance:
        lines.append(
            f"- Dashboard window: {dashboard_performance.get('start_date', 'unknown')} to "
            f"{dashboard_performance.get('end_date', 'unknown')} — "
            f"{dashboard_performance.get('clicks', 'unknown')} clicks, "
            f"{dashboard_performance.get('impressions', 'unknown')} impressions, "
            f"{dashboard_performance.get('ctr', 'unknown')} CTR, average position "
            f"{dashboard_performance.get('position', 'unknown')}"
        )
    low_ctr = dashboard.get("low_ctr_opportunities", {})
    low_ctr_queries = low_ctr.get("queries", [])
    if low_ctr_queries:
        lines.extend([
            "",
            "### High-impression, low-CTR query ownership",
            "",
            f"Window: {low_ctr.get('start_date', 'unknown')} to {low_ctr.get('end_date', 'unknown')}.",
            "",
            markdown_table(
                ["Query", "Owning page", "Clicks", "Impressions", "CTR", "Position"],
                [
                    (
                        row.get("query"),
                        row.get("page"),
                        row.get("clicks"),
                        row.get("impressions"),
                        f"{row.get('ctr_percent', 'unknown')}%",
                        row.get("position"),
                    )
                    for row in low_ctr_queries
                ],
            ),
        ])
        if low_ctr.get("ownership_note"):
            lines.extend(["", f"> {low_ctr['ownership_note']}"])
    if not performance and not dashboard_performance:
        lines.append("Performance data was unavailable.")

    lines.extend(["", "## Content decay", ""])
    decays = sections.get("content_decay", [])
    if decays:
        lines.append(markdown_table(
            ["Page", "Recent clicks", "Previous clicks", "Change"],
            [
                (row.get("page"), row.get("recent_clicks"), row.get("previous_clicks"), f"{row.get('change_percent', 0)}%")
                for row in decays[:20]
            ],
        ))
    else:
        lines.append("No meaningful decay was detected or the data was unavailable.")

    lines.extend(["", "## Keyword cannibalization", ""])
    cann = sections.get("cannibalization", [])
    if cann:
        lines.append(markdown_table(
            ["Query", "Pages", "Clicks", "Impressions"],
            [(row.get("query"), row.get("page_count"), row.get("total_clicks"), row.get("total_impressions")) for row in cann[:20]],
        ))
    else:
        lines.append("No meaningful query overlap was detected or the data was unavailable.")

    https = sections.get("https", {})
    lines.extend(["", "## HTTPS and TLS", ""])
    if https:
        redirect = https.get("root_redirect_check", {})
        cert = https.get("tls_certificate", {})
        lines.extend([
            f"- HTTPS URLs sampled: {https.get('https_url_count', 0)} of {https.get('inspected_urls', 0)}",
            f"- HTTP root redirects to HTTPS: {redirect.get('redirects_to_https', 'unknown')}",
            f"- TLS expiry: {cert.get('expires_at', 'unknown')} ({cert.get('days_to_expiry', 'unknown')} days)",
        ])
    else:
        lines.append("HTTPS/TLS data was unavailable.")
    dashboard_https = dashboard.get("https", {})
    if dashboard_https:
        lines.append(
            f"- Search Console HTTPS report: {dashboard_https.get('https', 'unknown')} HTTPS, "
            f"{dashboard_https.get('non_https', 'unknown')} non-HTTPS; updated "
            f"{dashboard_https.get('updated_at') or dashboard.get('data_updated', {}).get('https') or 'unknown'}."
        )

    lines.extend(["", "## Core Web Vitals", ""])
    cwv = sections.get("core_web_vitals", {})
    dashboard_cwv = dashboard.get("core_web_vitals", {})
    if dashboard_cwv:
        lines.append("Search Console field-data URL-group counts:")
        lines.append("")
        lines.append(markdown_table(
            ["Strategy", "Good", "Needs improvement", "Poor", "Updated"],
            [
                (
                    strategy,
                    values.get("good", 0),
                    values.get("needs_improvement", 0),
                    values.get("poor", 0),
                    values.get("updated_at") or dashboard.get("data_updated", {}).get("core_web_vitals") or "unknown",
                )
                for strategy, values in dashboard_cwv.items()
                if isinstance(values, Mapping)
            ],
        ))
        lines.append("")
    if cwv.get("results"):
        lines.append(markdown_table(
            ["URL", "Strategy", "Source", "LCP", "INP", "CLS", "Error"],
            [
                (
                    row.get("url"),
                    row.get("strategy"),
                    row.get("field_source") or cwv.get("data_source") or "PageSpeed",
                    row.get("lcp", {}).get("status", "unknown"),
                    row.get("inp", {}).get("status", "unknown"),
                    row.get("cls", {}).get("status", "unknown"),
                    row.get("error", ""),
                )
                for row in cwv.get("results", [])
            ],
        ))
    if cwv.get("lab_fallback_report"):
        lines.extend([
            "",
            f"Local Lighthouse fallback: `{cwv['lab_fallback_report']}`.",
            "This is synthetic lab data, not real-user Search Console/CrUX field data.",
        ])
    if cwv.get("lab_fallback_results"):
        lines.extend([
            "",
            markdown_table(
                ["URL", "Strategy", "LCP", "INP", "CLS", "Performance", "Lab status"],
                [
                    (
                        row.get("url"),
                        row.get("strategy"),
                        row.get("lcp"),
                        row.get("inp"),
                        row.get("cls"),
                        row.get("performance"),
                        row.get("cwv_status"),
                    )
                    for row in cwv.get("lab_fallback_results", [])
                ],
            ),
        ])
    if not cwv:
        if not dashboard_cwv:
            lines.append("Core Web Vitals data was unavailable.")

    lines.extend(["", "## Device performance", ""])
    devices = sections.get("devices", [])
    if devices:
        lines.append(markdown_table(
            ["Device", "Clicks", "Impressions", "CTR", "Position"],
            [(row.get("device"), row.get("clicks"), row.get("impressions"), row.get("ctr"), row.get("position")) for row in devices],
        ))
    else:
        lines.append("Device data was unavailable.")

    lines.extend(["", "## Country performance", ""])
    countries = sections.get("countries", [])
    if countries:
        lines.append(markdown_table(
            ["Country", "Clicks", "Impressions", "CTR", "Position"],
            [(row.get("country"), row.get("clicks"), row.get("impressions"), row.get("ctr"), row.get("position")) for row in countries[:25]],
        ))
    else:
        lines.append("Country data was unavailable.")

    for title, key in (("Merchant listings", "merchant_listings"), ("Product snippets", "product_snippets")):
        lines.extend(["", f"## {title}", ""])
        section = sections.get(key, {})
        if section:
            totals = section.get("totals", {})
            lines.append(f"Clicks: {totals.get('clicks', 0)}; impressions: {totals.get('impressions', 0)}.")
        else:
            lines.append("Not relevant or unavailable for this audit.")
        if key == "merchant_listings" and dashboard.get("merchant_listings"):
            merchant_dashboard = dashboard["merchant_listings"]
            lines.append(
                f"Search Console dashboard: {merchant_dashboard.get('status', 'unknown')} "
                f"(priority: {merchant_dashboard.get('priority', 'not assessed')})."
            )

    lines.extend(["", "## Enhancements, manual actions, and security", ""])
    if dashboard:
        breadcrumbs = dashboard.get("enhancements", {}).get("breadcrumbs", {})
        lines.extend([
            f"- Breadcrumbs: {breadcrumbs.get('valid', 'unknown')} valid, {breadcrumbs.get('invalid', 'unknown')} invalid",
            f"- Manual actions: {dashboard.get('manual_actions', {}).get('status', 'not checked')}",
            f"- Security issues: {dashboard.get('security_issues', {}).get('status', 'not checked')}",
        ])
        redirects = dashboard.get("redirect_errors", {})
        if redirects:
            lines.append(
                f"- Redirect-error assessment: {redirects.get('assessment', 'not assessed')} "
                f"({redirects.get('resolved_examples', 0)} resolved live examples; "
                f"{redirects.get('active_examples', 0)} active examples)"
            )
        if dashboard.get("notes"):
            lines.extend(["", "Dashboard interpretation notes:"])
            lines.extend(f"- {note}" for note in dashboard["notes"])
    else:
        lines.append("Manual dashboard verification is still required for these reports.")

    comparison = audit.get("comparison") or {}
    lines.extend(["", "## Changes since the previous audit", ""])
    if comparison:
        dashboard_persistent_count = len(
            dashboard.get("page_indexing", {}).get("primary_sitemap", {}).get("persistent_exclusions", [])
        )
        lines.extend([
            f"- Newly indexed URLs: {len(comparison.get('newly_indexed', []))}",
            f"- Newly excluded URLs: {len(comparison.get('newly_excluded', []))}",
            f"- Exclusion reason changes: {len(comparison.get('exclusion_reason_changed', []))}",
            f"- Core pages losing coverage: {len(comparison.get('core_pages_lost_index_coverage', []))}",
            f"- Persistent exclusions: {max(len(comparison.get('persistent_exclusions', [])), dashboard_persistent_count)}",
            f"- Resolved sitemap errors: {len(comparison.get('resolved_sitemap_errors', []))}",
            f"- New sitemap errors: {len(comparison.get('new_sitemap_errors', []))}",
            f"- CWV regressions: {len(comparison.get('cwv_regressions', []))}",
            f"- CWV improvements: {len(comparison.get('cwv_improvements', []))}",
        ])
    else:
        lines.append("No compatible previous structured audit was available.")

    lines.extend(["", "## Audit limitations", ""])
    limitations = audit.get("limitations", [])
    if limitations:
        lines.extend(f"- {item}" for item in limitations)
    else:
        lines.append("No material data limitations were recorded.")

    lines.extend(["", "## Prioritized recommendations", ""])
    if findings:
        lines.extend(
            f"{index}. [{item['severity']}] {item['recommended_action']}"
            for index, item in enumerate(findings, 1)
        )
    else:
        lines.append("1. Continue monthly monitoring and compare against this audit.")

    return "\n".join(lines).rstrip() + "\n"
