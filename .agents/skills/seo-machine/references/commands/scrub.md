# Scrub Content

Review style and formatting using the packaged helpers. Invisible characters and
punctuation do not establish AI authorship; these are editorial cleanup operations,
not watermark detection or removal guarantees.

```bash
python3 <skill>/scripts/run_humanizer_audit.py --help
python3 <skill>/scripts/run_content_scrubber.py article.md --output output/cleaned.md --audit --keywords "content planning"
```

Run from the user workspace by installed path. Default `scrub_file` behavior is
in-place; prefer an explicit output for review. The file wrapper checks link targets
before writing and preserves Markdown frontmatter, inline/fenced code and links
through prose cleanup. Code mode leaves executable source unchanged; use a code
formatter/compiler for syntax changes. Humanizer scores describe style heuristics,
not authorship. Read the actual diff before accepting replacements; keep important
terminology, citations, punctuation semantics and the owner's voice.

For full article checks use `scripts/audit_content.py` or `scripts/analyze_file.py`.
After approved cleanup, synchronize final word count and link metadata when the
workspace requires it. Follow [sourcing and GEO](../sourcing-and-geo.md) for citations
and keep customer content outside the installed bundle.
