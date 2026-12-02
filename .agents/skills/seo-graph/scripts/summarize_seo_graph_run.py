#!/usr/bin/env python3
"""Summarize dated SEO graph analysis artifacts into concise markdown KPIs."""

from __future__ import annotations

import argparse
import csv
import re
from collections import Counter
from pathlib import Path
from typing import Any


DATE_RE = re.compile(r"^20\d{2}-\d{2}-\d{2}$")

ARTIFACTS: dict[str, tuple[str, str]] = {
    "report": ("seo-graph-report-", ".md"),
    "nodes": ("seo-graph-nodes-", ".csv"),
    "edges": ("seo-graph-edges-", ".csv"),
    "cannibalization": ("seo-cannibalization-", ".csv"),
    "canonical_conflicts": ("seo-canonical-conflicts-", ".csv"),
    "anchor_relevance": ("seo-anchor-relevance-", ".csv"),
    "hub_link_opportunities": ("seo-hub-link-opportunities-", ".csv"),
    "serp_semantic_gap": ("seo-serp-semantic-gap-", ".csv"),
    "dataforseo_enrichment": ("seo-dataforseo-enrichment-", ".csv"),
    "keyword_expansion": ("seo-keyword-expansion-", ".csv"),
    "opportunities": ("seo-opportunities-", ".csv"),
}

PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Summarize SEO graph run artifacts for a single report date."
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Run date in YYYY-MM-DD format. Defaults to latest complete artifact date.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path to write markdown summary.",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=10,
        help="Number of top keyword/SERP rows to include in summary tables.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="Override repository root path.",
    )
    return parser.parse_args()


def find_repo_root(start: Path | None = None) -> Path:
    return Path.cwd().resolve()


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        return [dict(row) for row in reader]


def safe_float(value: Any) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return 0.0


def safe_int(value: Any) -> int:
    text = str(value or "").strip()
    if not text:
        return 0
    if text.isdigit():
        return int(text)
    return int(safe_float(text))


def parse_bool(value: Any) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "t", "yes", "y"}


def collect_dates_by_artifact(research_dir: Path) -> dict[str, set[str]]:
    dates_by_artifact: dict[str, set[str]] = {}
    for key, (prefix, suffix) in ARTIFACTS.items():
        matches: set[str] = set()
        regex = re.compile(rf"^{re.escape(prefix)}(20\d{{2}}-\d{{2}}-\d{{2}}){re.escape(suffix)}$")
        for path in research_dir.glob(f"{prefix}*{suffix}"):
            result = regex.match(path.name)
            if result:
                matches.add(result.group(1))
        dates_by_artifact[key] = matches
    return dates_by_artifact


def resolve_run_date(date_arg: str | None, dates_by_artifact: dict[str, set[str]]) -> str:
    if date_arg:
        if not DATE_RE.fullmatch(date_arg):
            raise SystemExit(f"Invalid --date value '{date_arg}'. Expected YYYY-MM-DD.")
        return date_arg

    complete_dates: set[str] | None = None
    for dates in dates_by_artifact.values():
        complete_dates = set(dates) if complete_dates is None else (complete_dates & dates)

    if complete_dates:
        return max(sorted(complete_dates))

    any_dates = sorted({item for dates in dates_by_artifact.values() for item in dates})
    if any_dates:
        return any_dates[-1]

    raise SystemExit(
        "No dated SEO graph artifacts found in `research/`. "
        "Run `python3 .agents/skills/seo-graph/scripts/analyze_seo_graph.py` first."
    )


def build_artifact_paths(research_dir: Path, run_date: str) -> dict[str, Path]:
    return {
        key: research_dir / f"{prefix}{run_date}{suffix}"
        for key, (prefix, suffix) in ARTIFACTS.items()
    }


def missing_artifacts(paths: dict[str, Path]) -> list[Path]:
    return [path for path in paths.values() if not path.exists()]


def counter_from_column(
    rows: list[dict[str, str]],
    column: str,
    *,
    split_pipe: bool = False,
) -> Counter[str]:
    counter: Counter[str] = Counter()
    for row in rows:
        value = str(row.get(column, "") or "").strip()
        if not value:
            continue
        if split_pipe:
            for part in value.split("|"):
                token = part.strip()
                if token:
                    counter[token] += 1
        else:
            counter[value] += 1
    return counter


def markdown_counter_table(counter: Counter[str], headers: tuple[str, str]) -> str:
    if not counter:
        return "_None found._"
    lines = [f"| {headers[0]} | {headers[1]} |", "| --- | ---: |"]
    for key, count in sorted(counter.items(), key=lambda item: (-item[1], item[0])):
        lines.append(f"| {escape_md(key)} | {count} |")
    return "\n".join(lines)


def escape_md(value: Any) -> str:
    return str(value).replace("\n", " ").replace("|", "\\|").strip()


def markdown_table(rows: list[dict[str, Any]], columns: list[str]) -> str:
    if not rows:
        return "_None found._"
    header = "| " + " | ".join(columns) + " |"
    divider = "| " + " | ".join(["---"] * len(columns)) + " |"
    lines = [header, divider]
    for row in rows:
        values: list[str] = []
        for column in columns:
            value = row.get(column, "")
            if isinstance(value, float):
                text = f"{value:.4f}".rstrip("0").rstrip(".")
            else:
                text = str(value)
            values.append(escape_md(text))
        lines.append("| " + " | ".join(values) + " |")
    return "\n".join(lines)


def summarize_run(run_date: str, paths: dict[str, Path], top_n: int) -> str:
    nodes_rows = read_csv_rows(paths["nodes"])
    edges_rows = read_csv_rows(paths["edges"])
    cannibalization_rows = read_csv_rows(paths["cannibalization"])
    canonical_rows = read_csv_rows(paths["canonical_conflicts"])
    anchor_rows = read_csv_rows(paths["anchor_relevance"])
    hub_rows = read_csv_rows(paths["hub_link_opportunities"])
    serp_rows = read_csv_rows(paths["serp_semantic_gap"])
    dfs_rows = read_csv_rows(paths["dataforseo_enrichment"])
    keyword_rows = read_csv_rows(paths["keyword_expansion"])
    opportunity_rows = read_csv_rows(paths["opportunities"])

    page_count = sum(
        1
        for row in nodes_rows
        if (str(row.get("node_type", "")).strip().lower() == "page")
        or (str(row.get("page_type", "")).strip().lower() in {"blog", "compare", "intent"})
    )
    node_count = len(nodes_rows)
    edge_count = len(edges_rows)

    cannibalization_risk = counter_from_column(cannibalization_rows, "risk")
    cannibalization_actions = counter_from_column(cannibalization_rows, "recommended_action")
    canonical_severity = counter_from_column(canonical_rows, "severity")
    canonical_actions = counter_from_column(canonical_rows, "suggested_action")

    weak_anchor_count = sum(1 for row in anchor_rows if parse_bool(row.get("is_weak_anchor", "")))
    total_anchor_count = len(anchor_rows)
    weak_anchor_pct = (weak_anchor_count / total_anchor_count * 100) if total_anchor_count else 0.0

    hub_priority_counts = counter_from_column(hub_rows, "priority")
    dfs_status_counts = counter_from_column(dfs_rows, "status")
    dfs_source_counts = counter_from_column(dfs_rows, "source")

    keyword_action_counts = counter_from_column(keyword_rows, "recommended_action")
    keyword_source_counts = counter_from_column(keyword_rows, "source", split_pipe=True)
    opportunity_priority_counts = counter_from_column(opportunity_rows, "priority")
    keyword_top = sorted(
        keyword_rows,
        key=lambda row: (
            -safe_float(row.get("confidence", 0.0)),
            -safe_float(row.get("semantic_score", 0.0)),
            -safe_int(row.get("volume", 0)),
            str(row.get("candidate_term", "")),
        ),
    )[: max(1, top_n)]

    serp_top = sorted(
        serp_rows,
        key=lambda row: (
            PRIORITY_RANK.get(str(row.get("priority", "")).strip().lower(), 99),
            -safe_float(row.get("gap_score", 0.0)),
            -safe_float(row.get("confidence", 0.0)),
            -safe_int(row.get("query_volume", 0)),
            str(row.get("query", "")),
            str(row.get("term", "")),
        ),
    )[: max(1, top_n)]
    opportunity_top = sorted(
        opportunity_rows,
        key=lambda row: (
            PRIORITY_RANK.get(str(row.get("priority", "")).strip().lower(), 99),
            -safe_float(row.get("opportunity_score", 0.0)),
            -safe_int(row.get("query_volume", 0)),
            str(row.get("query", "")),
            str(row.get("term", "")),
        ),
    )[: max(1, top_n)]

    keyword_top_rows = [
        {
            "candidate_term": row.get("candidate_term", ""),
            "source": row.get("source", ""),
            "recommended_action": row.get("recommended_action", ""),
            "confidence": safe_float(row.get("confidence", 0.0)),
            "semantic_score": safe_float(row.get("semantic_score", 0.0)),
            "volume": safe_int(row.get("volume", 0)),
            "linked_pages": row.get("linked_pages", ""),
        }
        for row in keyword_top
    ]
    serp_top_rows = [
        {
            "query": row.get("query", ""),
            "dimension": row.get("dimension", ""),
            "term": row.get("term", ""),
            "gap_score": safe_float(row.get("gap_score", 0.0)),
            "priority": row.get("priority", ""),
            "confidence": safe_float(row.get("confidence", 0.0)),
            "source": row.get("source", ""),
        }
        for row in serp_top
    ]
    opportunity_top_rows = [
        {
            "query": row.get("query", ""),
            "term": row.get("term", ""),
            "priority": row.get("priority", ""),
            "opportunity_score": safe_float(row.get("opportunity_score", 0.0)),
            "query_volume": safe_int(row.get("query_volume", 0)),
            "recommended_action": row.get("recommended_action", ""),
        }
        for row in opportunity_top
    ]

    lines = [
        f"# SEO Graph Run Summary ({run_date})",
        "",
        "## KPI Snapshot",
        f"- Pages: {page_count}",
        f"- Nodes: {node_count}",
        f"- Edges: {edge_count}",
        f"- Cannibalization rows: {len(cannibalization_rows)}",
        f"- Canonical conflict rows: {len(canonical_rows)}",
        f"- Weak anchors: {weak_anchor_count}/{total_anchor_count} ({weak_anchor_pct:.1f}%)",
        f"- Hub-link opportunities: {len(hub_rows)}",
        f"- Keyword expansion rows: {len(keyword_rows)}",
        f"- SERP semantic-gap rows: {len(serp_rows)}",
        f"- DataForSEO enrichment rows: {len(dfs_rows)}",
        f"- Opportunity rows: {len(opportunity_rows)}",
        "",
        "## Cannibalization Counts By Risk",
        markdown_counter_table(cannibalization_risk, ("risk", "count")),
        "",
        "## Cannibalization Counts By Action",
        markdown_counter_table(cannibalization_actions, ("recommended_action", "count")),
        "",
        "## Canonical Conflict Counts By Severity",
        markdown_counter_table(canonical_severity, ("severity", "count")),
        "",
        "## Canonical Conflict Counts By Action",
        markdown_counter_table(canonical_actions, ("suggested_action", "count")),
        "",
        "## Hub-Link Opportunities By Priority",
        markdown_counter_table(hub_priority_counts, ("priority", "count")),
        "",
        "## DataForSEO Enrichment Status",
        markdown_counter_table(dfs_status_counts, ("status", "count")),
        "",
        "## DataForSEO Enrichment Sources",
        markdown_counter_table(dfs_source_counts, ("source", "count")),
        "",
        "## Keyword Expansion Counts By Action",
        markdown_counter_table(keyword_action_counts, ("recommended_action", "count")),
        "",
        "## Keyword Expansion Counts By Source",
        markdown_counter_table(keyword_source_counts, ("source", "count")),
        "",
        "## Opportunity Queue By Priority",
        markdown_counter_table(opportunity_priority_counts, ("priority", "count")),
        "",
        f"## Top Keyword Expansion Opportunities (Top {max(1, top_n)})",
        markdown_table(
            keyword_top_rows,
            [
                "candidate_term",
                "source",
                "recommended_action",
                "confidence",
                "semantic_score",
                "volume",
                "linked_pages",
            ],
        ),
        "",
        f"## Top SERP Semantic Gaps (Top {max(1, top_n)})",
        markdown_table(
            serp_top_rows,
            ["query", "dimension", "term", "gap_score", "priority", "confidence", "source"],
        ),
        "",
        f"## Top Opportunity Queue Rows (Top {max(1, top_n)})",
        markdown_table(
            opportunity_top_rows,
            ["query", "term", "priority", "opportunity_score", "query_volume", "recommended_action"],
        ),
        "",
    ]
    return "\n".join(lines).strip() + "\n"


def main() -> None:
    args = parse_args()
    script_path = Path(__file__).resolve()
    repo_root = args.repo_root.resolve() if args.repo_root else find_repo_root(script_path.parent)
    research_dir = repo_root / "research"

    if not research_dir.exists():
        raise SystemExit(
            f"Missing research directory at {research_dir}. "
            "Run `python3 .agents/skills/seo-graph/scripts/analyze_seo_graph.py` first."
        )

    dates_by_artifact = collect_dates_by_artifact(research_dir)
    run_date = resolve_run_date(args.date, dates_by_artifact)
    paths = build_artifact_paths(research_dir, run_date)
    missing = missing_artifacts(paths)
    if missing:
        missing_list = "\n".join(f"- {path}" for path in sorted(missing))
        raise SystemExit(
            "Missing required artifacts for the selected run date.\n"
            f"run_date: {run_date}\n"
            "missing:\n"
            f"{missing_list}\n"
            "Re-run analyzer for that date, for example:\n"
            f"python3 .agents/skills/seo-graph/scripts/analyze_seo_graph.py --date {run_date}"
        )

    summary = summarize_run(run_date, paths, top_n=args.top)
    print(summary)

    if args.output is not None:
        output_path = args.output
        if not output_path.is_absolute():
            output_path = (repo_root / output_path).resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(summary, encoding="utf-8")
        print(f"summary_output: {output_path}")


if __name__ == "__main__":
    main()
