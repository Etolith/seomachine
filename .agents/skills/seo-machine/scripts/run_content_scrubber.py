#!/usr/bin/env python3
"""Run the repository content scrubber on markdown or JSX/TSX source files."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.dont_write_bytecode = True


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run data_sources/modules/content_scrubber.py on a file."
    )
    parser.add_argument("file_path", help="Path to the file to scrub (.md/.mdx/.tsx/.jsx/.ts/.js)")
    parser.add_argument(
        "--output",
        dest="output_path",
        default=None,
        help="Optional output path. Defaults to overwriting input file.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress verbose scrub stats output.",
    )
    parser.add_argument(
        "--audit",
        action="store_true",
        help="Run humanizer audit on the output file after scrubbing.",
    )
    parser.add_argument(
        "--keywords",
        default=None,
        help='Optional comma-separated keywords for the audit step (example: "content planning,briefs").',
    )
    parser.add_argument(
        "--no-link-guard",
        action="store_true",
        help="Disable link-integrity validation (not recommended).",
    )
    parser.add_argument(
        "--mode",
        choices=("auto", "markdown", "code", "plain"),
        default="auto",
        help="Scrub mode. Defaults to auto-detect from file extension.",
    )
    args = parser.parse_args()

    target = Path(args.file_path)
    if not target.exists():
        print(f"Target file not found: {target}", file=sys.stderr)
        return 1

    module_dir = Path(__file__).resolve().parents[1] / "data_sources/modules"
    module_file = module_dir / "content_scrubber.py"
    if not module_file.exists():
        print(
            "Missing data_sources/modules/content_scrubber.py. Install dependencies first.",
            file=sys.stderr,
        )
        return 1

    sys.path.insert(0, str(module_dir))
    from content_scrubber import scrub_file  # noqa: WPS433

    try:
        scrub_file(
            str(target),
            output_path=args.output_path,
            verbose=not args.quiet,
            validate_links=not args.no_link_guard,
            mode=None if args.mode == "auto" else args.mode,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.audit:
        audit_module = module_dir / "content_humanizer_audit.py"
        if not audit_module.exists():
            print(
                "Missing data_sources/modules/content_humanizer_audit.py for --audit.",
                file=sys.stderr,
            )
            return 1

        from content_humanizer_audit import analyze_file  # noqa: WPS433

        keywords = []
        if args.keywords:
            keywords = [token.strip() for token in args.keywords.split(",") if token.strip()]

        output_path = str(Path(args.output_path) if args.output_path else target)
        audit = analyze_file(output_path, target_keywords=keywords)
        scores = audit["scores"]
        print(
            "Humanizer audit scores: "
            f"overall={scores['overall']}, "
            f"humanity={scores['humanity']}, "
            f"specificity={scores['specificity']}, "
            f"structure={scores['structure']}, "
            f"seo={scores['seo']}, "
            f"readability={scores['readability']}"
        )
        print(
            "Audit signals: "
            f"risk={audit['risk_level']}, "
            f"emdashes={audit['cleaning_signals']['emdash_count']}, "
            f"emdash_per_1k={audit['cleaning_signals']['emdash_per_1k_words']}, "
            f"mini_stories={audit['mini_story_count']}, "
            f"cta_total={audit['cta_distribution']['total']}, "
            f"sandwich_flag={audit['style_signals']['sandwich_structure']['sandwich_flag']}, "
            f"low_burstiness={audit['sentence_metrics']['low_burstiness_flag']}, "
            f"lexical_density={audit['style_signals']['lexical_density']['value']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
