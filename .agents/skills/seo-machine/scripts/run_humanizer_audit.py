#!/usr/bin/env python3
"""Run humanizer audit checks on one file or an entire directory."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

sys.dont_write_bytecode = True


def _parse_keywords(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [token.strip() for token in raw.split(",") if token.strip()]


def _print_table(results: Sequence[dict], top: int) -> None:
    print("risk | type | overall | humanity | specificity | readability | emdash/1k | bursty | lex.den | file")
    for item in results[:top]:
        scores = item["scores"]
        bursty = "low" if item["sentence_metrics"]["low_burstiness_flag"] else "ok"
        lexical = item["style_signals"]["lexical_density"]["value"]
        print(
            f"{item['risk_level']:<6} | "
            f"{item.get('source_type', 'plain'):<4} | "
            f"{scores['overall']:>7.2f} | "
            f"{scores['humanity']:>8.2f} | "
            f"{scores['specificity']:>11.2f} | "
            f"{scores['readability']:>11.2f} | "
            f"{item['cleaning_signals']['emdash_per_1k_words']:>9.2f} | "
            f"{bursty:>6} | "
            f"{lexical:>7.3f} | "
            f"{item['file']}"
        )


def _print_details(results: Sequence[dict], top: int) -> None:
    print("\nTop findings:")
    shown = 0
    for item in results:
        if shown >= top:
            break
        if item["risk_level"] == "low":
            continue

        shown += 1
        print(
            f"- {item['file']} "
            f"({item['risk_level']}, {item.get('source_type', 'plain')}, "
            f"overall {item['scores']['overall']:.2f})"
        )
        print(
            f"  emdash={item['cleaning_signals']['emdash_count']}, "
            f"emdash/1k={item['cleaning_signals']['emdash_per_1k_words']}, "
            f"flesch={item['readability_metrics']['flesch_reading_ease']}, "
            f"fog={item['readability_metrics']['gunning_fog']}"
        )
        print(
            f"  sandwich={item['style_signals']['sandwich_structure']['sandwich_flag']}, "
            f"list_ratio={item['style_signals']['sandwich_structure']['list_line_ratio']}, "
            f"low_burstiness={item['sentence_metrics']['low_burstiness_flag']}, "
            f"lexical_density={item['style_signals']['lexical_density']['value']}"
        )

        hit_names = [name for name, payload in item["pattern_hits"].items() if payload.get("count", 0) > 0]
        if hit_names:
            print(f"  patterns: {', '.join(hit_names)}")
            first_name = hit_names[0]
            sample = item["pattern_hits"][first_name]["samples"][0]
            print(f"  sample [{first_name}] line {sample['line']}: {sample['text']}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run data_sources/modules/content_humanizer_audit.py on markdown or code content."
    )
    parser.add_argument("target", help="Path to a content file or directory")
    parser.add_argument(
        "--glob",
        action="append",
        dest="globs",
        default=[],
        help="Glob pattern(s) when target is a directory. Can be repeated.",
    )
    parser.add_argument(
        "--keywords",
        default=None,
        help='Comma-separated keywords to validate SEO preservation (example: "content planning,briefs").',
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print full JSON output.",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional file path to save JSON output.",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=10,
        help="Rows to print in table/details output.",
    )
    parser.add_argument(
        "--min-overall",
        type=float,
        default=None,
        help="Fail with exit code 2 if any scanned file has overall score below this threshold.",
    )
    args = parser.parse_args()

    module_dir = Path(__file__).resolve().parents[1] / "data_sources/modules"
    module_file = module_dir / "content_humanizer_audit.py"
    if not module_file.exists():
        print(
            "Missing data_sources/modules/content_humanizer_audit.py. Install dependencies first.",
            file=sys.stderr,
        )
        return 1

    target = Path(args.target)
    if not target.exists():
        print(f"Target path not found: {target}", file=sys.stderr)
        return 1

    sys.path.insert(0, str(module_dir))
    from content_humanizer_audit import audit_path, to_json  # noqa: WPS433

    globs = args.globs if args.globs else ["*.mdx", "*.md", "*.tsx", "*.jsx"]
    keywords = _parse_keywords(args.keywords)
    result = audit_path(str(target), globs=globs, target_keywords=keywords)

    if args.output:
        output_path = Path(args.output)
        output_path.write_text(to_json(result), encoding="utf-8")

    if args.json:
        print(to_json(result))
        return 0

    summary = result["summary"]
    print(
        "Humanizer audit summary: "
        f"files={summary['files_scanned']}, "
        f"high={summary['risk_counts']['high']}, "
        f"medium={summary['risk_counts']['medium']}, "
        f"low={summary['risk_counts']['low']}, "
        f"avg_overall={summary['avg_overall_score']}"
    )
    print(
        "Cleaning signals: "
        f"total_emdashes={summary['total_emdashes']}, "
        f"total_hidden_unicode={summary['total_hidden_unicode']}, "
        f"sandwich_flags={summary['sandwich_flags']}, "
        f"low_burstiness_flags={summary['low_burstiness_flags']}, "
        f"high_lexical_density_flags={summary['high_lexical_density_flags']}"
    )
    _print_table(result["results"], top=max(1, args.top))
    _print_details(result["results"], top=max(1, min(args.top, 10)))

    if args.min_overall is not None:
        below_threshold = [
            item for item in result["results"] if float(item["scores"]["overall"]) < float(args.min_overall)
        ]
        if below_threshold:
            print(
                f"\nThreshold check failed: {len(below_threshold)} file(s) scored below overall {args.min_overall:.2f}.",
                file=sys.stderr,
            )
            for item in below_threshold[: max(1, min(args.top, 10))]:
                print(
                    f"- {item['file']}: overall {item['scores']['overall']:.2f}, risk {item['risk_level']}",
                    file=sys.stderr,
                )
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
