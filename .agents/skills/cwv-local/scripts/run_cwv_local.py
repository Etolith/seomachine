#!/usr/bin/env python3
"""Run local Core Web Vitals lab audits with Lighthouse and emit markdown report."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

CWV_THRESHOLDS: dict[str, tuple[float, float]] = {
    "lcp": (2500.0, 4000.0),  # ms
    "inp": (200.0, 500.0),  # ms
    "cls": (0.1, 0.25),  # unitless
}


@dataclass
class Metrics:
    lcp_ms: float | None
    inp_ms: float | None
    cls: float | None
    fcp_ms: float | None
    tbt_ms: float | None
    speed_index_ms: float | None
    perf_score: float | None


@dataclass
class RunResult:
    url: str
    strategy: str
    metrics: Metrics
    cwv_status: dict[str, str]
    pass_fail: str
    diagnostics: list[dict[str, Any]]


class CWVLocalError(RuntimeError):
    """Raised for explicit runner errors."""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run local Lighthouse CWV audits (mobile + desktop) and write a markdown report."
    )
    parser.add_argument("urls", nargs="*", help="HTTP/HTTPS URLs to audit.")
    parser.add_argument(
        "--urls-file",
        type=Path,
        default=None,
        help="Optional file with one URL per line.",
    )
    parser.add_argument(
        "--strategies",
        default="mobile,desktop",
        help="Comma-separated strategies: mobile, desktop, or both (default: mobile,desktop).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional output markdown file path. Defaults to research/cwv-local-YYYY-MM-DD-HHMMSS.md",
    )
    parser.add_argument(
        "--chrome-path",
        default="",
        help="Optional explicit Chrome executable path.",
    )
    parser.add_argument(
        "--max-wait-ms",
        type=int,
        default=45000,
        help="Lighthouse max wait for load in milliseconds (default: 45000).",
    )
    parser.add_argument(
        "--timeout-sec",
        type=int,
        default=180,
        help="Timeout per URL/strategy run in seconds (default: 180).",
    )
    parser.add_argument(
        "--top-diagnostics",
        type=int,
        default=5,
        help="Max diagnostics entries per URL/strategy section (default: 5).",
    )
    return parser.parse_args()


def repo_root() -> Path:
    return Path.cwd().resolve()


def read_urls(args: argparse.Namespace) -> list[str]:
    urls: list[str] = []
    for raw in args.urls:
        value = raw.strip()
        if value:
            urls.append(value)

    if args.urls_file:
        if not args.urls_file.exists():
            raise CWVLocalError(f"URLs file not found: {args.urls_file}")
        for raw in args.urls_file.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            urls.append(line)

    if not urls:
        raise CWVLocalError("No URLs supplied. Provide positional URLs or --urls-file.")

    invalid = [url for url in urls if not is_valid_http_url(url)]
    if invalid:
        joined = ", ".join(invalid)
        raise CWVLocalError(f"Invalid URL(s). Use full http/https URLs: {joined}")

    unique_urls: list[str] = []
    seen: set[str] = set()
    for url in urls:
        if url not in seen:
            seen.add(url)
            unique_urls.append(url)
    return unique_urls


def is_valid_http_url(value: str) -> bool:
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def parse_strategies(value: str) -> list[str]:
    parts = [item.strip().lower() for item in value.split(",") if item.strip()]
    if not parts:
        raise CWVLocalError("No strategies provided. Allowed values: mobile,desktop")
    allowed = {"mobile", "desktop"}
    invalid = [part for part in parts if part not in allowed]
    if invalid:
        joined = ", ".join(invalid)
        raise CWVLocalError(f"Unsupported strategy value(s): {joined}. Allowed: mobile, desktop")

    ordered: list[str] = []
    for strategy in ("mobile", "desktop"):
        if strategy in parts:
            ordered.append(strategy)
    return ordered


def require_node_tooling() -> str:
    if not shutil.which("npx"):
        raise CWVLocalError("Missing prerequisite: `npx` not found in PATH. Install Node.js 18+.")

    cmd = ["npx", "--yes", "lighthouse", "--version"]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=60)
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        raise CWVLocalError(
            "Unable to run Lighthouse via npx. Ensure Node/npm can install and execute Lighthouse.\n"
            f"Command: {' '.join(cmd)}\n"
            f"Details: {stderr or 'no stderr output'}"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise CWVLocalError(
            "Timeout while checking Lighthouse version. Verify network access and npm registry availability."
        ) from exc

    version = (result.stdout or result.stderr or "").strip().splitlines()
    if not version:
        return "unknown"
    return version[-1].strip()


def resolve_chrome_path(explicit_path: str) -> str:
    candidates: list[str] = []
    if explicit_path:
        candidates.append(explicit_path)

    for env_key in ("LIGHTHOUSE_CHROMIUM_PATH", "CHROME_PATH"):
        env_value = os.environ.get(env_key, "").strip()
        if env_value and env_value not in candidates:
            candidates.append(env_value)

    binary_candidates = [
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "chrome",
        "msedge",
    ]
    for binary in binary_candidates:
        found = shutil.which(binary)
        if found and found not in candidates:
            candidates.append(found)

    mac_app_paths = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ]
    for app_path in mac_app_paths:
        if Path(app_path).exists() and app_path not in candidates:
            candidates.append(app_path)

    for candidate in candidates:
        path = Path(candidate).expanduser()
        if path.exists() and path.is_file():
            return str(path)

    raise CWVLocalError(
        "Missing prerequisite: Chrome/Chromium executable not found.\n"
        "Provide --chrome-path or set CHROME_PATH/LIGHTHOUSE_CHROMIUM_PATH."
    )


def run_lighthouse(
    url: str,
    strategy: str,
    chrome_path: str,
    max_wait_ms: int,
    timeout_sec: int,
    output_json: Path,
) -> None:
    command = [
        "npx",
        "--yes",
        "lighthouse",
        url,
        "--only-categories=performance",
        "--quiet",
        "--output=json",
        f"--output-path={output_json}",
        f"--max-wait-for-load={max_wait_ms}",
        f"--chrome-path={chrome_path}",
        "--throttling-method=simulate",
        "--chrome-flags=--headless=new --no-sandbox --disable-dev-shm-usage --disable-gpu",
    ]

    if strategy == "desktop":
        command.append("--preset=desktop")
    else:
        command.append("--form-factor=mobile")

    try:
        subprocess.run(command, capture_output=True, text=True, check=True, timeout=timeout_sec)
    except subprocess.TimeoutExpired as exc:
        raise CWVLocalError(
            f"Lighthouse timeout after {timeout_sec}s for {url} ({strategy}). "
            "Try increasing --timeout-sec or check target/network responsiveness."
        ) from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        stdout = (exc.stdout or "").strip()
        details = stderr or stdout or "no output captured"
        raise CWVLocalError(
            f"Lighthouse failed for {url} ({strategy}).\n"
            f"Command: {' '.join(command)}\n"
            f"Details: {details}"
        ) from exc


def parse_lighthouse_json(path: Path, url: str, strategy: str, top_diagnostics: int) -> RunResult:
    payload = json.loads(path.read_text(encoding="utf-8"))
    audits = payload.get("audits", {})
    categories = payload.get("categories", {})

    metrics = Metrics(
        lcp_ms=read_numeric(audits, "largest-contentful-paint"),
        inp_ms=read_numeric(audits, "interaction-to-next-paint"),
        cls=read_numeric(audits, "cumulative-layout-shift"),
        fcp_ms=read_numeric(audits, "first-contentful-paint"),
        tbt_ms=read_numeric(audits, "total-blocking-time"),
        speed_index_ms=read_numeric(audits, "speed-index"),
        perf_score=read_perf_score(categories),
    )

    cwv_status = {
        "lcp": classify_cwv("lcp", metrics.lcp_ms),
        "inp": classify_cwv("inp", metrics.inp_ms),
        "cls": classify_cwv("cls", metrics.cls),
    }
    known_statuses = [status for status in cwv_status.values() if status != "unknown"]
    pass_fail = "FAIL" if any(status not in {"good", "unknown"} for status in cwv_status.values()) else "INCOMPLETE" if len(known_statuses) < 3 else "PASS"
    diagnostics = collect_diagnostics(audits, limit=top_diagnostics)

    return RunResult(
        url=url,
        strategy=strategy,
        metrics=metrics,
        cwv_status=cwv_status,
        pass_fail=pass_fail,
        diagnostics=diagnostics,
    )


def read_numeric(audits: dict[str, Any], key: str) -> float | None:
    entry = audits.get(key)
    if not isinstance(entry, dict):
        return None
    value = entry.get("numericValue")
    if isinstance(value, (int, float)):
        return float(value)
    return None


def read_perf_score(categories: dict[str, Any]) -> float | None:
    perf = categories.get("performance")
    if not isinstance(perf, dict):
        return None
    score = perf.get("score")
    if isinstance(score, (int, float)):
        return float(score)
    return None


def classify_cwv(metric: str, value: float | None) -> str:
    if value is None:
        return "unknown"
    good_max, ni_max = CWV_THRESHOLDS[metric]
    if value <= good_max:
        return "good"
    if value <= ni_max:
        return "needs-improvement"
    return "poor"


def collect_diagnostics(audits: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for audit_id, audit in audits.items():
        if not isinstance(audit, dict):
            continue

        details = audit.get("details")
        details_type = details.get("type") if isinstance(details, dict) else ""
        score = audit.get("score")
        score_value = float(score) if isinstance(score, (int, float)) else None
        numeric_value = audit.get("numericValue")
        numeric = float(numeric_value) if isinstance(numeric_value, (int, float)) else None

        is_opportunity = details_type == "opportunity" and numeric is not None and numeric >= 50
        is_actionable_audit = (
            score_value is not None
            and score_value < 0.9
            and audit.get("scoreDisplayMode") not in {"notApplicable", "manual", "informative"}
        )
        if not (is_opportunity or is_actionable_audit):
            continue

        title = sanitize_text(str(audit.get("title") or audit_id))
        display_value = sanitize_text(str(audit.get("displayValue") or ""))
        explanation = sanitize_text(str(audit.get("description") or ""))

        findings.append(
            {
                "audit_id": audit_id,
                "title": title,
                "type": "opportunity" if is_opportunity else "audit",
                "score": score_value,
                "impact_ms": numeric if numeric is not None else 0.0,
                "display_value": display_value,
                "explanation": explanation,
            }
        )

    findings.sort(
        key=lambda item: (
            -item["impact_ms"],
            item["score"] if item["score"] is not None else 2.0,
            item["title"],
        )
    )
    return findings[: max(limit, 0)]


def sanitize_text(value: str) -> str:
    return " ".join(value.replace("|", "/").split())


def truncate_text(value: str, max_len: int) -> str:
    if len(value) <= max_len:
        return value
    return value[: max_len - 3].rstrip() + "..."


def fmt_seconds(ms: float | None) -> str:
    if ms is None:
        return "N/A"
    return f"{(ms / 1000.0):.2f}s"


def fmt_ms(ms: float | None) -> str:
    if ms is None:
        return "N/A"
    return f"{ms:.0f}ms"


def fmt_cls(value: float | None) -> str:
    if value is None:
        return "N/A"
    return f"{value:.3f}"


def fmt_perf(score: float | None) -> str:
    if score is None:
        return "N/A"
    return f"{round(score * 100):.0f}"


def fmt_status(status: str) -> str:
    if status == "needs-improvement":
        return "needs-improvement"
    return status


def build_report(
    *,
    results: list[RunResult],
    output_path: Path,
    generated_at: datetime,
    lighthouse_version: str,
    strategies: list[str],
    chrome_path: str,
) -> str:
    urls = sorted({result.url for result in results})
    lines: list[str] = []
    lines.append("# Local Core Web Vitals Report")
    lines.append("")
    lines.append(f"- Generated (UTC): {generated_at.strftime('%Y-%m-%d %H:%M:%S')} UTC")
    lines.append(f"- URL count: {len(urls)}")
    lines.append(f"- Strategies: {', '.join(strategies)}")
    lines.append(f"- Lighthouse version: {lighthouse_version}")
    lines.append(f"- Chrome path: `{chrome_path}`")
    lines.append("- Data source: Local Lighthouse lab run (no GSC/PageSpeed API/CrUX dependency)")
    lines.append("")
    lines.append(
        "> Lab-only note: This report uses synthetic Lighthouse runs. "
        "Field data (real-user CWV from CrUX/GSC) is not included."
    )
    lines.append("")

    lines.append("## Summary")
    lines.append("")
    lines.append(
        "| URL | Strategy | LCP | INP | CLS | FCP | TBT | Speed Index | Perf | CWV Status (LCP/INP/CLS) | Pass/Fail |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")

    for result in sorted(results, key=lambda item: (item.url, item.strategy)):
        metric = result.metrics
        lines.append(
            "| "
            + " | ".join(
                [
                    result.url,
                    result.strategy,
                    fmt_seconds(metric.lcp_ms),
                    fmt_ms(metric.inp_ms),
                    fmt_cls(metric.cls),
                    fmt_seconds(metric.fcp_ms),
                    fmt_ms(metric.tbt_ms),
                    fmt_seconds(metric.speed_index_ms),
                    fmt_perf(metric.perf_score),
                    f"{fmt_status(result.cwv_status['lcp'])}/{fmt_status(result.cwv_status['inp'])}/{fmt_status(result.cwv_status['cls'])}",
                    result.pass_fail,
                ]
            )
            + " |"
        )

    grouped: dict[str, list[RunResult]] = {}
    for result in results:
        grouped.setdefault(result.url, []).append(result)

    for url in sorted(grouped.keys()):
        lines.append("")
        lines.append(f"## URL: {url}")
        lines.append("")

        for result in sorted(grouped[url], key=lambda item: item.strategy):
            metric = result.metrics
            lines.append(f"### Strategy: {result.strategy}")
            lines.append("")
            lines.append(f"- CWV status: `{result.pass_fail}`")
            lines.append(
                f"- Metric buckets: LCP `{result.cwv_status['lcp']}`, INP `{result.cwv_status['inp']}`, CLS `{result.cwv_status['cls']}`"
            )
            lines.append("")
            lines.append("| Metric | Value |")
            lines.append("| --- | --- |")
            lines.append(f"| LCP | {fmt_seconds(metric.lcp_ms)} |")
            lines.append(f"| INP | {fmt_ms(metric.inp_ms)} |")
            lines.append(f"| CLS | {fmt_cls(metric.cls)} |")
            lines.append(f"| FCP | {fmt_seconds(metric.fcp_ms)} |")
            lines.append(f"| TBT | {fmt_ms(metric.tbt_ms)} |")
            lines.append(f"| Speed Index | {fmt_seconds(metric.speed_index_ms)} |")
            lines.append(f"| Performance Score | {fmt_perf(metric.perf_score)} |")
            lines.append("")

            lines.append("Top regressions/opportunities:")
            lines.append("")
            lines.append("| Audit | Type | Estimated Impact | Score | Display | Recommendation |")
            lines.append("| --- | --- | --- | --- | --- | --- |")
            if result.diagnostics:
                for finding in result.diagnostics:
                    score = finding["score"]
                    score_cell = "N/A" if score is None else f"{score:.2f}"
                    impact_ms = finding["impact_ms"]
                    if impact_ms > 0:
                        impact_cell = f"{impact_ms:.0f}ms"
                    else:
                        impact_cell = "N/A"
                    lines.append(
                        "| "
                        + " | ".join(
                            [
                                finding["title"],
                                finding["type"],
                                impact_cell,
                                score_cell,
                                truncate_text(finding["display_value"] or "N/A", 96),
                                truncate_text(
                                    finding["explanation"] or "Review the Lighthouse audit details.",
                                    180,
                                ),
                            ]
                        )
                        + " |"
                    )
            else:
                lines.append("| None | - | - | - | - | - |")

            lines.append("")

    lines.append("## Output")
    lines.append("")
    lines.append(f"- Report file: `{output_path}`")

    return "\n".join(lines) + "\n"


def default_output_path(root: Path, generated_at: datetime) -> Path:
    token = generated_at.strftime("%Y-%m-%d-%H%M%S")
    return root / "research" / f"cwv-local-{token}.md"


def main() -> int:
    args = parse_args()
    root = repo_root()
    generated_at = datetime.now(timezone.utc)

    try:
        urls = read_urls(args)
        strategies = parse_strategies(args.strategies)
        lighthouse_version = require_node_tooling()
        chrome_path = resolve_chrome_path(args.chrome_path)
    except CWVLocalError as exc:
        print(f"[cwv-local] ERROR: {exc}", file=sys.stderr)
        return 2

    output_path = args.output if args.output else default_output_path(root, generated_at)
    if not output_path.is_absolute():
        output_path = root / output_path
    output_path.parent.mkdir(parents=True, exist_ok=True)

    results: list[RunResult] = []

    with tempfile.TemporaryDirectory(prefix="cwv-local-") as temp_dir:
        temp_root = Path(temp_dir)
        for url_idx, url in enumerate(urls):
            for strategy_idx, strategy in enumerate(strategies):
                json_out = temp_root / f"{url_idx:03d}-{strategy_idx:02d}-{strategy}.json"
                try:
                    run_lighthouse(
                        url=url,
                        strategy=strategy,
                        chrome_path=chrome_path,
                        max_wait_ms=args.max_wait_ms,
                        timeout_sec=args.timeout_sec,
                        output_json=json_out,
                    )
                    result = parse_lighthouse_json(
                        path=json_out,
                        url=url,
                        strategy=strategy,
                        top_diagnostics=args.top_diagnostics,
                    )
                    results.append(result)
                except CWVLocalError as exc:
                    print(f"[cwv-local] ERROR: {exc}", file=sys.stderr)
                    return 4
                except json.JSONDecodeError as exc:
                    print(
                        f"[cwv-local] ERROR: Failed parsing Lighthouse JSON for {url} ({strategy}): {exc}",
                        file=sys.stderr,
                    )
                    return 4

    report = build_report(
        results=results,
        output_path=output_path,
        generated_at=generated_at,
        lighthouse_version=lighthouse_version,
        strategies=strategies,
        chrome_path=chrome_path,
    )
    output_path.write_text(report, encoding="utf-8")

    print(f"[cwv-local] Wrote report: {output_path}")
    print(f"[cwv-local] Audited {len(urls)} URL(s) across {len(strategies)} strategy(ies).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
