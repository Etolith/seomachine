#!/usr/bin/env python3
"""Simulate cannibalization impact for title/description changes before editing files."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any


def _missing_dependency(pkg: str, import_name: str | None = None) -> None:
    dep = import_name or pkg
    raise SystemExit(
        f"Missing dependency '{dep}'. Install skill deps with: "
        f"pip install -r {Path(__file__).resolve().parents[1] / 'requirements.txt'}"
    )


try:
    import pandas as pd
except ImportError:
    _missing_dependency("pandas")

from analyze_seo_graph import detect_cannibalization
import build_seo_graph as build
from build_seo_graph import (
    build_dataset,
    find_repo_root,
    match_clusters_for_page,
    match_keywords_for_page,
    normalize_topic,
    semantic_text_from_fields,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Simulate cannibalization impact for a URL using candidate title/description values."
    )
    parser.add_argument("--config", type=Path, help="Workspace graph JSON configuration")
    parser.add_argument("--repo-root", type=Path, default=None, help="Override repository root path")
    parser.add_argument("--keyword-csv", type=Path, default=None, help="Optional keyword planner CSV export")
    parser.add_argument("--url-path", required=True, help="Target page URL path (for example: /product-guide)")
    parser.add_argument("--title", default=None, help="Candidate replacement title for the target URL")
    parser.add_argument("--description", default=None, help="Candidate replacement description for the target URL")
    parser.add_argument(
        "--focus",
        choices=["all", "blog", "compare", "intent"],
        default="all",
        help="Filter cannibalization scope by page type",
    )
    parser.add_argument("--top", type=int, default=10, help="Top N target-pair rows to print from before/after snapshots")
    return parser.parse_args()


def normalized_keyword_set(terms: list[str]) -> set[str]:
    return {normalize_topic(term) for term in terms if normalize_topic(term)}


def format_keyword_set(values: set[str]) -> str:
    if not values:
        return "_none_"
    return ", ".join(f"`{item}`" for item in sorted(values))


def rows_for_target(cannibalization: pd.DataFrame, target_url: str) -> list[dict[str, Any]]:
    if cannibalization.empty:
        return []

    mask = (cannibalization["page_a"] == target_url) | (cannibalization["page_b"] == target_url)
    scoped = cannibalization[mask].copy()
    if scoped.empty:
        return []

    scoped.sort_values(["score", "keyword_overlap", "title_similarity"], ascending=False, inplace=True)
    rows = scoped.to_dict(orient="records")

    for row in rows:
        row["other_url"] = row["page_b"] if row["page_a"] == target_url else row["page_a"]

    return rows


def row_by_other_url(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        result[str(row["other_url"])] = row
    return result


def summarize_pair_row(row: dict[str, Any]) -> str:
    return (
        f"`{row['other_url']}` | risk={row['risk']} | score={row['score']} | "
        f"semantic={row.get('semantic_similarity', 0.0)} | "
        f"overlap={row['keyword_overlap']} | title_sim={row['title_similarity']}"
    )


def main() -> None:
    args = parse_args()
    script_path = Path(__file__).resolve()
    repo_root = args.repo_root.resolve() if args.repo_root else find_repo_root(script_path)
    build.configure_workspace(repo_root, args.config)

    if args.title is None and args.description is None:
        raise SystemExit("Pass at least one candidate field: --title and/or --description")

    dataset = build_dataset(repo_root=repo_root, keyword_csv=args.keyword_csv)
    target_url = args.url_path.strip()
    target_page = dataset["url_to_page"].get(target_url)
    if target_page is None:
        raise SystemExit(f"Target URL not found in dataset: {target_url}")

    before_pairs = detect_cannibalization(dataset, focus=args.focus)
    before_target_rows = rows_for_target(before_pairs, target_url)
    before_map = row_by_other_url(before_target_rows)
    before_keywords = normalized_keyword_set(target_page.matched_keywords)

    original_title = target_page.title
    original_description = target_page.description

    if args.title is not None:
        target_page.title = args.title
    if args.description is not None:
        target_page.description = args.description

    target_page.semantic_text = semantic_text_from_fields(
        {
            "title": target_page.title,
            "description": target_page.description,
            "url_path": target_page.url_path,
            "body": getattr(target_page, "body_text", ""),
        },
        weights=dataset.get("semantic_weights"),
    )
    target_page.matched_keywords = match_keywords_for_page(
        target_page,
        dataset["keywords"],
        semantic_weights=dataset.get("semantic_weights"),
    )
    target_page.matched_clusters = match_clusters_for_page(
        target_page,
        target_page.matched_keywords,
        dataset["clusters"],
        semantic_weights=dataset.get("semantic_weights"),
    )

    after_keywords = normalized_keyword_set(target_page.matched_keywords)
    after_pairs = detect_cannibalization(dataset, focus=args.focus)
    after_target_rows = rows_for_target(after_pairs, target_url)
    after_map = row_by_other_url(after_target_rows)

    before_urls = set(before_map.keys())
    after_urls = set(after_map.keys())
    removed_urls = sorted(before_urls - after_urls)
    added_urls = sorted(after_urls - before_urls)
    shared_urls = sorted(before_urls & after_urls)

    changed_rows: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for other_url in shared_urls:
        before_row = before_map[other_url]
        after_row = after_map[other_url]
        changed = (
            float(before_row["score"]) != float(after_row["score"])
            or float(before_row["keyword_overlap"]) != float(after_row["keyword_overlap"])
            or str(before_row["risk"]) != str(after_row["risk"])
            or float(before_row["title_similarity"]) != float(after_row["title_similarity"])
            or float(before_row.get("semantic_similarity", 0.0))
            != float(after_row.get("semantic_similarity", 0.0))
        )
        if changed:
            changed_rows.append((other_url, before_row, after_row))

    print("# Cannibalization What-If")
    print("")
    print(f"- target_url: `{target_url}`")
    print(f"- focus: `{args.focus}`")
    print("")
    print(f"- original_title: {original_title}")
    print(f"- candidate_title: {target_page.title}")
    print(f"- original_description: {original_description}")
    print(f"- candidate_description: {target_page.description}")
    print("")
    print(f"- keyword_set_before ({len(before_keywords)}): {format_keyword_set(before_keywords)}")
    print(f"- keyword_set_after ({len(after_keywords)}): {format_keyword_set(after_keywords)}")
    print(
        f"- keywords_added ({len(after_keywords - before_keywords)}): "
        f"{format_keyword_set(after_keywords - before_keywords)}"
    )
    print(
        f"- keywords_removed ({len(before_keywords - after_keywords)}): "
        f"{format_keyword_set(before_keywords - after_keywords)}"
    )
    print("")
    print(f"- target_pairs_before: {len(before_target_rows)}")
    print(f"- target_pairs_after: {len(after_target_rows)}")
    print(f"- pairs_removed: {len(removed_urls)}")
    print(f"- pairs_added: {len(added_urls)}")
    print(f"- pairs_changed: {len(changed_rows)}")
    print("")

    if removed_urls:
        print("## Removed Pairs")
        for other_url in removed_urls:
            print(f"- {summarize_pair_row(before_map[other_url])}")
        print("")

    if added_urls:
        print("## Added Pairs")
        for other_url in added_urls:
            print(f"- {summarize_pair_row(after_map[other_url])}")
        print("")

    if changed_rows:
        print("## Changed Pairs")
        for other_url, before_row, after_row in changed_rows:
            print(
                "- "
                f"`{other_url}` | "
                f"score {before_row['score']} -> {after_row['score']} | "
                f"semantic {before_row.get('semantic_similarity', 0.0)} -> {after_row.get('semantic_similarity', 0.0)} | "
                f"overlap {before_row['keyword_overlap']} -> {after_row['keyword_overlap']} | "
                f"title_sim {before_row['title_similarity']} -> {after_row['title_similarity']} | "
                f"risk {before_row['risk']} -> {after_row['risk']}"
            )
        print("")

    print(f"## Top {max(1, int(args.top))} Target Pairs After")
    if not after_target_rows:
        print("_none_")
        return
    for row in after_target_rows[: max(1, int(args.top))]:
        print(f"- {summarize_pair_row(row)}")


if __name__ == "__main__":
    main()
