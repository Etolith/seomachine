# SEO Machine for Codex and portable skill hosts

A portable adaptation of [TheCraigHewitt/SEOMachine](https://github.com/TheCraigHewitt/seomachine), licensed under MIT. The original content workflows and analysis modules are retained. Claude-specific discovery and invocation have been replaced with standard skill directories and host-neutral instructions.

The main package is [`.agents/skills/seo-machine`](.agents/skills/seo-machine/SKILL.md). It includes workflow references, customer-context templates, Python modules and optional provider integrations. The other marketing skills remain individually selectable in `.agents/skills/`.

## Use in Codex

Clone this repository and open it in Codex. Select `seo-machine` or request the relevant content workflow. Codex discovers `.agents/skills/*/SKILL.md`. Other hosts can import the main directory as one pinned skill package; source paths and installed paths are different. Run Python with the customer's workspace as the working directory. Store customer files in `context/`, `drafts/`, `research/` and `output/`, outside the installed package.

```sh
python3 .agents/skills/seo-machine/scripts/preflight.py
python3 .agents/skills/seo-machine/scripts/analyze_file.py article.md --keyword "content planning" --output output/report.json
```

The local report uses the existing quality, intent and text-scrubbing modules. It makes no provider calls and refuses to overwrite a report. Scores are heuristics, not proof of ranking or citation improvement. Readability, clustering and live-provider workflows require the additional packages reported by preflight. Provider setup examples are under `.agents/skills/seo-machine/data_sources/config/`; never commit credentials. Host-managed connections are inspected through the host, independently of this environment check.

## Site analysis capabilities

The portable site-analysis skills run from the customer's workspace using their
installed script paths. Configure inputs and keep reports outside the skill bundle.

| Capability | Skill or helper | Evidence and output |
| --- | --- | --- |
| Cannibalization and SEO graph | [seo-graph](.agents/skills/seo-graph/SKILL.md) | Internal links, topical/entity coverage, PageRank, canonical conflicts, overlap diagnostics and metadata simulations; CSV/GEXF/HTML reports |
| Authority and passage retrieval | [seo-graph](.agents/skills/seo-graph/SKILL.md) | Separate authority, relevance, consensus and distinctiveness scores; lexical/semantic passage diagnostics and evidence replay |
| Search Console health | [gsc-health](.agents/skills/gsc-health/SKILL.md) | Resumable sitemap URL Inspection, redirects, cannibalization, decay, HTTPS, rich results and sampled CWV |
| Conversion-aware CTR | [conversion-aware-ctr](.agents/skills/conversion-aware-ctr/SKILL.md) | GSC CTR joined to GA4 engagement and optional configured PostHog events |
| Novel topic discovery | [novel-topic-discovery](.agents/skills/novel-topic-discovery/SKILL.md) | Deduplicated cross-source candidates checked against content/queue history, with novelty and evidence gates |
| Keyword target comparison | `seo-machine/scripts/compare_keyword_targets.py` | Supplied target phrases across title, description, headings, opening and body |
| Content audits | `seo-machine/scripts/audit_content.py` | Style and passage-readiness heuristics from supplied Markdown/MDX |
| GSC opportunity scoring | `seo-machine/scripts/score_seo_opportunities.py` | Local scoring of exported query/page rows, with owner-supplied brand/topical terms |

For example, after selecting a Python environment with the relevant requirements:

```sh
# Run from your content workspace; <skills> is the installed .agents/skills path.
python3 <skills>/seo-graph/scripts/build_seo_graph.py --config seo-graph.json
python3 <skills>/seo-graph/scripts/analyze_seo_graph.py --diagnose-cannibalization
python3 <skills>/gsc-health/scripts/run_full_health.py --max-urls 25 --skip-cwv
python3 <skills>/conversion-aware-ctr/scripts/run_ctr_analysis.py --days 28
python3 <skills>/novel-topic-discovery/scripts/run_novel_topic_discovery.py --source search-demand=research/candidates.json
python3 <skills>/seo-machine/scripts/compare_keyword_targets.py --files article.md --keywords "inventory planning" --json
python3 <skills>/seo-machine/scripts/audit_content.py article.md --keyword "inventory planning" --output output/audit.json
python3 <skills>/seo-machine/scripts/score_seo_opportunities.py research/gsc-query-pages.json --brand-term "Your Brand"
```

Graph routes, content globs and optional context paths are configured in workspace
`seo-graph.json`; see [the synthetic example](.agents/skills/seo-graph/references/config.example.json).
No customer domains, topic lists or event names are supplied. Graph models and
optional packages must be installed before their modes can run. Explicit
`SEO_GRAPH_SEMANTIC_MODE=lexical` selects a deterministic lexical diagnostic with
no NER; reports label this mode. GSC/GA4 require the owner's actual property and
credentials. Missing setup blocks provider work. Optional unavailable evidence is
reported as unavailable, never as observed zero.

Local graph analysis, scoring, simulations and supplied-content audits make no
provider calls by default. The separate budget-aware DataForSEO client
`dataforseo_audit.py` supports bounded collection without changing the existing
client interface. Paid runs require reviewed scope, dated pricing, a positive
allowance, explicit enablement and the owner's credentials. A skill grants no
account access. None of the scores establishes ranking, citation visibility,
AI authorship or causal lift. External publication requires owner approval.

## Customer context and memory

Supply your own brand voice, audience, product claims and target terms. Templates contain no customer facts. On hosts with durable memory, explicitly ask to remember a lasting preference and review the exact statement and scope. The skill requires a real save receipt before claiming persistence. A request for one draft does not change future preferences. Account permissions, approvals and memory storage belong to the host.

Original workflows are references under `.agents/skills/seo-machine/references/commands/`; slash-command names describe procedures rather than installed executable commands. Specialist procedures are under `references/agents/`. Tool availability is determined by the host. Publication requires an authorized destination and explicit approval.

## Verify

```sh
python3 -m unittest discover -s tests
SEO_GRAPH_SEMANTIC_MODE=lexical python3 -m unittest discover -s .agents/skills/seo-graph/tests
python3 -m unittest discover -s .agents/skills/gsc-health/tests
python3 -m unittest discover -s .agents/skills/conversion-aware-ctr/tests
python3 -m unittest discover -s .agents/skills/novel-topic-discovery/tests
```

Use an environment with `requests` for the core compatibility tests and install
each skill's `requirements.txt` before its dependency-backed tests. The graph CLI
regression tests use real libraries, explicit lexical mode and block network calls.

The optional Docker image installs the original provider requirements; the core supplied-text analysis needs only Python 3.11+. Provider-backed workflows require your own account configuration and may incur charges.
