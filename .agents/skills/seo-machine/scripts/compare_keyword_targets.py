#!/usr/bin/env python3
"""Compare keyword-target coverage across Markdown/MDX files.

Run from the customer's workspace using this installed script's path.
Example: python3 <skill>/scripts/compare_keyword_targets.py --files article.md --keywords "inventory planning" --json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List

FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---\n?", re.DOTALL)
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)
WORD_RE = re.compile(r"\b[\w'.-]+\b")


@dataclass
class DocumentSections:
    title: str
    description: str
    body: str
    first_100_words: str
    h1: List[str]
    h2_h3: List[str]


def parse_frontmatter(raw: str) -> Dict[str, str]:
    match = FRONTMATTER_RE.match(raw)
    if not match:
        return {}

    text = match.group(1)
    data: Dict[str, str] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        data[key] = value
    return data


def strip_frontmatter(raw: str) -> str:
    return FRONTMATTER_RE.sub("", raw, count=1)


def normalize(text: str) -> str:
    text = text.lower()
    # Treat punctuation and separators as spaces so brand variants match
    # (e.g., "example.net" ~= "example net").
    text = re.sub(r"[^\w]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def tokenize_first_words(text: str, count: int = 100) -> str:
    words = WORD_RE.findall(text)
    return " ".join(words[:count])


def get_sections(path: Path) -> DocumentSections:
    raw = path.read_text(encoding="utf-8")
    fm = parse_frontmatter(raw)
    body = strip_frontmatter(raw)

    h1: List[str] = []
    h2_h3: List[str] = []

    for m in HEADING_RE.finditer(body):
        level = len(m.group(1))
        heading = m.group(2).strip()
        if level == 1:
            h1.append(heading)
        elif level in (2, 3):
            h2_h3.append(heading)

    return DocumentSections(
        title=fm.get("title", ""),
        description=fm.get("description", ""),
        body=body,
        first_100_words=tokenize_first_words(body, 100),
        h1=h1,
        h2_h3=h2_h3,
    )


def count_phrase(text: str, phrase: str) -> int:
    # Substring count with normalized whitespace; robust for multi-word keywords.
    normalized_phrase = normalize(phrase)
    return normalize(text).count(normalized_phrase) if normalized_phrase else 0


def has_phrase(text: str, phrase: str) -> bool:
    return count_phrase(text, phrase) > 0


def compare_file(path: Path, keywords: List[str]) -> Dict:
    sections = get_sections(path)
    body_words = len(WORD_RE.findall(sections.body))

    rows = []
    for kw in keywords:
        heading_hits = [h for h in sections.h1 + sections.h2_h3 if has_phrase(h, kw)]

        rows.append(
            {
                "keyword": kw,
                "in_title": has_phrase(sections.title, kw),
                "in_description": has_phrase(sections.description, kw),
                "in_h1": any(has_phrase(h, kw) for h in sections.h1),
                "in_h2_h3": any(has_phrase(h, kw) for h in sections.h2_h3),
                "in_first_100_words": has_phrase(sections.first_100_words, kw),
                "body_mentions": count_phrase(sections.body, kw),
                "heading_hits": heading_hits,
            }
        )

    return {
        "file": str(path),
        "word_count": body_words,
        "title": sections.title,
        "description": sections.description,
        "results": rows,
    }


def load_keywords_from_file(path: Path) -> List[str]:
    raw = path.read_text(encoding="utf-8")
    lines = [line.strip() for line in raw.splitlines()]
    return [line for line in lines if line and not line.startswith("#")]


def print_report(report: List[Dict]) -> None:
    for item in report:
        print(f"\n=== {item['file']} ===")
        print(f"Word count: {item['word_count']}")
        for row in item["results"]:
            checks = [
                f"title={'Y' if row['in_title'] else 'N'}",
                f"desc={'Y' if row['in_description'] else 'N'}",
                f"h1={'Y' if row['in_h1'] else 'N'}",
                f"h2/h3={'Y' if row['in_h2_h3'] else 'N'}",
                f"first100={'Y' if row['in_first_100_words'] else 'N'}",
                f"mentions={row['body_mentions']}",
            ]
            print(f"- {row['keyword']}: " + ", ".join(checks))
            if row["heading_hits"]:
                print("  headings: " + " | ".join(row["heading_hits"]))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compare keyword coverage across Markdown/MDX files")
    parser.add_argument("--files", nargs="+", required=True, help="One or more .md/.mdx files")
    parser.add_argument("--keywords", nargs="*", default=[], help="Keyword phrases to check")
    parser.add_argument("--keywords-file", help="File with one keyword phrase per line")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    files = [Path(p) for p in args.files]
    missing = [str(p) for p in files if not p.exists()]
    if missing:
        print(f"Missing files: {', '.join(missing)}", file=sys.stderr)
        return 2

    keywords: List[str] = list(args.keywords)
    if args.keywords_file:
        keywords.extend(load_keywords_from_file(Path(args.keywords_file)))

    keywords = [k.strip() for k in keywords if k.strip()]
    if not keywords:
        print("No keywords provided. Use --keywords or --keywords-file.", file=sys.stderr)
        return 2

    report = [compare_file(path, keywords) for path in files]

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=True))
    else:
        print_report(report)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
