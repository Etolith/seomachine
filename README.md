# SEO Machine

Portable SEO content engineering, site-analysis, and marketing **Agent Skills** for **Antigravity, Codex, Claude Code, Cursor, OpenCode**, and any host compatible with the `.agents/skills/` standard.

Forked and modernized from [TheCraigHewitt/seomachine](https://github.com/TheCraigHewitt/seomachine) (MIT), replacing Claude-only slash commands with portable Agent Skills plus Python site-analysis modules for SEO graphs, cannibalization diagnostics, Search Console health, conversion-aware CTR, and novel topic discovery.

## Quick Install

### Universal (Antigravity, Codex, Claude Code, Cursor, OpenCode, Windsurf)

Install all skills or pick specific skills with the open `skills` CLI:

```bash
# Install the full suite
npx skills add Etolith/seomachine

# Or install only the core SEO skills
npx skills add Etolith/seomachine --skill seo-machine --skill seo-graph --skill gsc-health --skill conversion-aware-ctr --skill novel-topic-discovery
```

### Antigravity (`agy`)

Antigravity automatically discovers `.agents/skills/*/SKILL.md` and `AGENTS.md` when you open a cloned workspace, or install globally into `~/.gemini/skills/`:

```bash
git clone https://github.com/Etolith/seomachine.git
cp -R seomachine/.agents/skills/seo-machine ~/.gemini/skills/
```

### Codex

Codex automatically discovers `.agents/skills/*/SKILL.md` and `AGENTS.md` in any workspace, or install globally into `~/.codex/skills/`:

```bash
cp -R seomachine/.agents/skills/seo-machine ~/.codex/skills/
```

### Claude Code

Install via `npx skills add Etolith/seomachine`, via the Claude Code plugin marketplace (`.claude-plugin/marketplace.json`), or directly into `~/.claude/skills/`:

```bash
# Option 1: Claude Code plugin marketplace
/plugin marketplace add Etolith/seomachine
/plugin install seomachine@etolith-seomachine

# Option 2: Copy directly to personal Claude skills
cp -R seomachine/.agents/skills/seo-machine ~/.claude/skills/
```

Opening a cloned copy directly in Claude Code also loads `CLAUDE.md` (which delegates to `AGENTS.md` and `.agents/skills/`).

### Cursor / OpenCode / Workspace Mode

Clone the repo or copy `.agents/skills/` into your project's `.agents/skills/` folder. Both `AGENTS.md` and `.agents/skills/*/SKILL.md` are discovered automatically.

---

## Included Skills

### Core SEO & Site Analysis (5 skills with Python CLIs)

| Skill | Purpose | Key Outputs |
| --- | --- | --- |
| [`seo-machine`](.agents/skills/seo-machine/SKILL.md) | Research, draft, review, rewrite, and audit long-form SEO articles using supplied brand context | Local quality/intent/humanizer/passage audits (`analyze_file.py`, `audit_content.py`, `compare_keyword_targets.py`, `score_seo_opportunities.py`) |
| [`seo-graph`](.agents/skills/seo-graph/SKILL.md) | Internal-link, topical, and entity graph modeling, PageRank, canonical conflicts, cannibalization diagnostics, metadata what-if simulation, and passage retrieval | CSV, GEXF, interactive HTML and money-page internal-link audits |
| [`gsc-health`](.agents/skills/gsc-health/SKILL.md) | Resumable Google Search Console URL Inspection, redirect audits, query cannibalization, decay, HTTPS/rich results, and sampled CWV | Structured health & decay reports |
| [`conversion-aware-ctr`](.agents/skills/conversion-aware-ctr/SKILL.md) | Join GSC search exposure with GA4 engagement and optional configured PostHog conversion events | CTR and conversion opportunity triage |
| [`novel-topic-discovery`](.agents/skills/novel-topic-discovery/SKILL.md) | Deduplicate cross-source topic candidates against published and queued inventory with novelty and evidence gates | Deduplicated candidate queue |

### Content Assets & Growth Operations (7 skills)

| Skill | Purpose |
| --- | --- |
| [`nano-banana-blog-image`](.agents/skills/nano-banana-blog-image/SKILL.md) | Editorial blog covers, prompt previews, optional teaching assets and logo overlays |
| [`nano-banana-infographic-image`](.agents/skills/nano-banana-infographic-image/SKILL.md) | Infographics and optional teaching cards with configurable structure, aspect and size |
| [`nano-banana-og-image`](.agents/skills/nano-banana-og-image/SKILL.md) | OG imagery and explicit workspace TSV batch manifests |
| [`cwv-local`](.agents/skills/cwv-local/SKILL.md) | Local Lighthouse/Chrome lab diagnostics for supplied URLs, with unavailable INP reported explicitly |
| [`reddit-monitor-drafts`](.agents/skills/reddit-monitor-drafts/SKILL.md) | Community discovery, bounded monitoring, rule/account preflight and local reply drafts |
| [`roundup-outreach`](.agents/skills/roundup-outreach/SKILL.md) | Roundup research, budgeted backlink inventories, verified unlinked mentions and outreach drafts |
| [`directory-submission-playwright`](.agents/skills/directory-submission-playwright/SKILL.md) | Local listing validation and duplicate checks, then owner-approved browser submissions with receipts |

Image scripts read workspace `context/style-guide.md` (or `--style-guide`), use
neutral editorial defaults, and write to `output/images/` (or `--output` /
`SEO_IMAGE_OUTPUT_DIR`). Preview with `--dry-run`; fal generation needs `FAL_API_KEY`,
`curl`, `jq` and optional ImageMagick. No branding, logos, languages or routes are
assumed. Outreach helpers need the adjacent `seo-machine` skill plus `requests`
and `python-dotenv`. Local CWV needs Node/npx, Lighthouse and Chrome. Directory
browser actions use the host's supported Playwright/browser tooling. Posting,
sending outreach and directory submission require explicit owner approval.

### Companion Marketing & CRO Skills (26 skills)

All individually selectable under `.agents/skills/`:

- **Strategy & SEO:** `content-strategy`, `programmatic-seo`, `seo-audit`, `schema-markup`, `competitor-alternatives`, `product-marketing-context`, `launch-strategy`, `pricing-strategy`, `free-tool-strategy`, `growth-lead`, `marketing-ideas`, `marketing-psychology`
- **Copy & Channels:** `copywriting`, `copy-editing`, `email-sequence`, `paid-ads`, `social-content`, `referral-program`
- **Conversion & Measurement:** `page-cro`, `signup-flow-cro`, `onboarding-cro`, `form-cro`, `popup-cro`, `paywall-upgrade-cro`, `ab-test-setup`, `analytics-tracking`

---

## Local CLI Usage

Run commands from your project workspace (never store customer files inside an installed skill bundle). `<skills>` below refers to your installed `.agents/skills` directory:

```bash
# 1. Inspect local Python, packages, workspace context, and configured providers
python3 <skills>/seo-machine/scripts/preflight.py

# 2. Local article analysis (zero network calls, refuses to overwrite existing reports)
python3 <skills>/seo-machine/scripts/analyze_file.py article.md --keyword "content planning" --output output/report.json
python3 <skills>/seo-machine/scripts/audit_content.py article.md --keyword "content planning" --output output/audit.json
python3 <skills>/seo-machine/scripts/compare_keyword_targets.py --files article.md --keywords "content planning" --json

# 3. Site-wide SEO graph and cannibalization diagnostics
python3 <skills>/seo-graph/scripts/build_seo_graph.py --config seo-graph.json
python3 <skills>/seo-graph/scripts/analyze_seo_graph.py --diagnose-cannibalization

# 4. Provider-backed diagnostics (requires your own GSC / GA4 credentials in .env)
python3 <skills>/gsc-health/scripts/run_full_health.py --max-urls 25 --skip-cwv
python3 <skills>/conversion-aware-ctr/scripts/run_ctr_analysis.py --days 28
python3 <skills>/novel-topic-discovery/scripts/run_novel_topic_discovery.py --source search-demand=research/candidates.json
```

The graph also supports a local **money-keyword / conversion-page link audit**:

```bash
python3 <skills>/seo-graph/scripts/audit_conversion_links.py \
  --graph research/seo-graph-DATE.json --gsc-pages research/gsc-pages.json \
  --target /pricing --target /tools/planner --min-impressions 100 --max-inbound 2 \
  --output research/conversion-links.json
```

This flags conversion pages with zero/few contextual links from high-impression
informational posts. Counts describe the supplied graph and GSC window; they do
not establish lost conversions or ranking lift.

See [`.agents/skills/seo-graph/references/config.example.json`](.agents/skills/seo-graph/references/config.example.json) for graph configuration and [`data-sources-setup.md`](data-sources-setup.md) for optional GA4, GSC, DataForSEO, and WordPress setup.

## Sources & Optional Connected Providers

The [sourcing/GEO guide](.agents/skills/seo-machine/references/sourcing-and-geo.md)
requires primary-source verification, meaningful dates for volatile facts and a
private citation log, without fabricated inline access dates or article-process
boilerplate. Research, write, rewrite, optimize and review workflows share it.

Use [host connectors or an installed `treg` CLI](.agents/skills/seo-machine/references/connected-data.md)
for connected `google-search-console`, `dataforseo.google.domain.ranked_keywords`
and `dataforseo.google.keywords.ideas` queries when available. Normalize exports
for local analysis. This optional path avoids raw local provider keys; direct
GSC/GA4 credentials and DataForSEO API keys remain supported. Charged calls always
need an approved bounded scope and spend allowance.

## Workspace Layout & Guardrails

- **Keep brand context in your workspace:** Store `context/`, `drafts/`, `research/`, `output/`, `.env`, and `credentials/` in your project workspace, outside the installed skill directory. Templates live in `.agents/skills/seo-machine/references/context-templates/` (with a reference example under [`examples/castos/`](examples/castos/)).
- **Local-first by default:** Local audits, graph analysis, scoring, and simulations make zero provider calls.
- **Budget-controlled paid APIs:** `dataforseo_audit.py` enforces explicit scope, allowance, and confirmation before charged calls. Missing credentials or optional packages are reported as unavailable, never as observed zero.
- **No ranking guarantees:** Local quality, passage, and graph scores are editorial heuristics, not proof of Google rankings, AI citations, or traffic lift.

## Verification

Core supplied-text analysis requires only Python 3.11+. The complete test suite
uses `pytest` and the optional provider/graph packages; install `requirements-test.txt`
in a virtual environment. Tests use lexical semantics to avoid model downloads. Install optional provider/NLP requirements from `.agents/skills/seo-machine/data_sources/requirements.txt` (or use the included `Dockerfile`) before running dependency-backed suites:

```bash
SEO_GRAPH_SEMANTIC_MODE=lexical python3 -m pytest
python3 -m unittest discover -s tests
SEO_GRAPH_SEMANTIC_MODE=lexical python3 -m unittest discover -s .agents/skills/seo-graph/tests
python3 -m unittest discover -s .agents/skills/gsc-health/tests
python3 -m unittest discover -s .agents/skills/conversion-aware-ctr/tests
python3 -m unittest discover -s .agents/skills/novel-topic-discovery/tests
```

For the file-level comparison and port decisions, see [the generic sync audit](docs/generic-skill-sync-audit.md).

## License & Attribution

MIT License. Adapted from [TheCraigHewitt/seomachine](https://github.com/TheCraigHewitt/seomachine).
