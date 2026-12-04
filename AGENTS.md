# SEO Machine workspace

Portable Agent Skills for SEO content engineering, site-wide graph/cannibalization analysis, Google Search Console health, conversion-aware CTR, and marketing workflows. Compatible with Antigravity, Codex, Claude Code, Cursor, OpenCode, and any host supporting `.agents/skills/*/SKILL.md`.

The main workflow is `.agents/skills/seo-machine/SKILL.md`. Site-analysis skills (`seo-graph`, `gsc-health`, `conversion-aware-ctr`, `novel-topic-discovery`) and companion marketing skills live alongside it under `.agents/skills/`.

## Working rules

- Run Python helpers by their installed skill-directory path, with the user's project workspace as the working directory.
- Keep customer context (`context/`, `drafts/`, `research/`, `output/`, `.env`, `credentials/`) inside the project workspace, never inside an installed skill bundle.
- Never fill brand templates with invented customer facts. Ask for missing facts or read explicitly provided context.
- Inspect readiness (`preflight.py`) before provider-dependent work. Missing credentials or packages are setup blockers, not zero-value analytics results.
- Use host-managed connectors or MCP servers when available. Confirm scope and spend limits before charged DataForSEO calls. External publishing requires explicit owner approval.
- Heuristic content scores do not establish ranking, citation visibility, or traffic lift.
- Run the unit test suites (`python3 -m unittest discover -s tests`) after changing Python behavior.
