#!/usr/bin/env python3
"""Run redirect-focused URL inspection audit for a path prefix."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from gsc_health_lib import (
    SCHEMA_VERSION,
    load_environment,
    runtime_preflight,
    validate_environment,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Audit redirect-related URL Inspection outcomes for prefix-matched sitemap URLs, "
            "plus live redirect traces for slash/non-slash and HTTP/HTTPS variants."
        )
    )
    parser.add_argument(
        "--prefix",
        default="/blog",
        help="Path prefix to inspect (default: /blog).",
    )
    parser.add_argument(
        "--max-urls",
        type=int,
        default=200,
        help="Maximum sitemap URLs to inspect before filtering (default: 200).",
    )
    parser.add_argument(
        "--skip-variants",
        action="store_true",
        help="Skip explicit slash/non-slash and HTTP/HTTPS variant traces.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output JSON path. Defaults to research/gsc-redirect-audit-YYYY-MM-DD.json",
    )
    parser.add_argument(
        "--site-url",
        default=None,
        help="Optional override for GSC site URL.",
    )
    parser.add_argument(
        "--credentials-path",
        default=None,
        help="Optional override for GSC credentials JSON path.",
    )
    return parser.parse_args()


def repo_root() -> Path:
    return Path.cwd().resolve()


def normalize_prefix(prefix: str) -> str:
    value = prefix.strip()
    if not value:
        return "/"
    if not value.startswith("/"):
        value = "/" + value
    if value != "/" and value.endswith("/"):
        value = value[:-1]
    return value


def path_matches_prefix(url: str, prefix: str) -> bool:
    path = urlparse(url).path or "/"
    if prefix == "/":
        return True
    return path == prefix or path.startswith(prefix + "/")


def site_host(site_url: str) -> str:
    if site_url.startswith("sc-domain:"):
        return site_url.split(":", 1)[1].strip()
    parsed = urlparse(site_url)
    return parsed.hostname or ""


def build_variants(host: str, prefix: str) -> list[str]:
    if not host:
        return []
    no_slash = prefix
    with_slash = "/" if prefix == "/" else prefix + "/"
    variants = [
        f"https://{host}{no_slash}",
        f"https://{host}{with_slash}",
        f"http://{host}{no_slash}",
        f"http://{host}{with_slash}",
    ]
    deduped: list[str] = []
    seen: set[str] = set()
    for url in variants:
        if url in seen:
            continue
        seen.add(url)
        deduped.append(url)
    return deduped


def resolve_output_path(args: argparse.Namespace, repo: Path) -> Path:
    if args.output:
        return args.output if args.output.is_absolute() else repo / args.output
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return repo / "research" / f"gsc-redirect-audit-{stamp}.json"


def fetch_redirect_trace(url: str, timeout_sec: int = 20) -> dict[str, Any]:
    headers = {"User-Agent": "Mozilla/5.0 (gsc-health-redirect-audit)"}
    try:
        response = requests.get(
            url,
            headers=headers,
            timeout=timeout_sec,
            allow_redirects=True,
            stream=True,
        )
        try:
            chain: list[dict[str, Any]] = []
            for hop in response.history:
                chain.append(
                    {
                        "url": hop.url,
                        "status": hop.status_code,
                        "location": hop.headers.get("Location"),
                    }
                )
            chain.append(
                {
                    "url": response.url,
                    "status": response.status_code,
                    "location": None,
                }
            )
            return {
                "url": url,
                "ok": True,
                "redirect_count": len(response.history),
                "final_url": response.url,
                "chain": chain,
            }
        finally:
            response.close()
    except Exception as exc:
        return {"url": url, "ok": False, "error": str(exc)}


def main() -> int:
    args = parse_args()
    repo = repo_root()
    load_environment(repo)
    if args.site_url:
        os.environ["GSC_SITE_URL"] = args.site_url
    if args.credentials_path:
        os.environ["GSC_CREDENTIALS_PATH"] = args.credentials_path
    preflight = runtime_preflight()
    env_check = validate_environment(repo)
    if not preflight['ok'] or not env_check['ok']:
        for message in preflight['errors'] + env_check['errors']:
            print(f"SETUP_ERROR={message}", file=sys.stderr)
        return 2
    os.environ['GSC_CREDENTIALS_PATH'] = env_check['credentials_path']

    module_dir = Path(__file__).resolve().parents[2] / "seo-machine/data_sources/modules"
    if not (module_dir / "google_search_console.py").exists():
        print(
            "Missing adjacent seo-machine/data_sources/modules/google_search_console.py. "
            "Install integrations first.",
            file=sys.stderr,
        )
        return 2

    sys.path.insert(0, str(module_dir))
    from google_search_console import GoogleSearchConsole  # type: ignore

    prefix = normalize_prefix(args.prefix)
    gsc = GoogleSearchConsole(
        site_url=args.site_url,
        credentials_path=env_check["credentials_path"],
    )

    discovery = gsc.discover_sitemap_urls(max_urls=args.max_urls)
    sitemap_urls = discovery['urls']
    scoped_urls = [url for url in sitemap_urls if path_matches_prefix(url, prefix)]

    variants = [] if args.skip_variants else build_variants(site_host(gsc.site_url), prefix)
    inspect_urls = list(dict.fromkeys(scoped_urls + variants))

    if not inspect_urls:
        print(
            "No URLs to inspect after prefix filtering. "
            f"prefix={prefix}",
            file=sys.stderr,
        )
        return 2

    batch = gsc.inspect_urls_batch(inspect_urls)
    results = batch.get("results", [])

    redirect_findings: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for row in results:
        url = row.get("url", "")
        if row.get("error"):
            errors.append({"url": url, "error": str(row["error"])})
            continue

        coverage = str(row.get("coverage_state", "UNKNOWN"))
        indexing = str(row.get("indexing_state", "UNKNOWN"))
        if "redirect" in coverage.lower() or "redirect" in indexing.lower():
            redirect_findings.append(
                {
                    "url": url,
                    "index_status": row.get("index_status"),
                    "coverage_state": coverage,
                    "indexing_state": indexing,
                    "last_crawl_time": row.get("last_crawl_time"),
                }
            )

    variant_traces = [fetch_redirect_trace(url) for url in variants]

    output = {
        "schema_version": SCHEMA_VERSION,
        "run_at_utc": datetime.now(timezone.utc).isoformat(),
        "site_url": gsc.site_url,
        "prefix": prefix,
        "max_urls_requested": args.max_urls,
        "sitemap_urls_collected": len(sitemap_urls),
        "scoped_sitemap_urls": len(scoped_urls),
        "variants_checked": variants,
        "urls_inspected": len(inspect_urls),
        "summary": batch.get("summary", {}),
        "redirect_findings_count": len(redirect_findings),
        "error_count": len(errors),
        "redirect_findings": redirect_findings,
        "inspection_errors": errors,
        "variant_redirect_traces": variant_traces,
        "sitemaps": discovery.get("sitemaps", []),
        "sitemap_failures": discovery.get("failures", []),
        "records": redirect_findings,
    }

    out_path = resolve_output_path(args, repo)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(output, indent=2), encoding="utf-8")

    print(f"RUN_AT={output['run_at_utc']}")
    print(f"SITE={output['site_url']}")
    print(f"PREFIX={output['prefix']}")
    print(f"SITEMAP_URLS={output['sitemap_urls_collected']}")
    print(f"SCOPED_URLS={output['scoped_sitemap_urls']}")
    print(f"URLS_INSPECTED={output['urls_inspected']}")
    print(f"SUMMARY={json.dumps(output['summary'])}")
    print(f"REDIRECT_FINDINGS={output['redirect_findings_count']}")
    print(f"ERRORS={output['error_count']}")
    print(f"OUTPUT_PATH={out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
