# Generic skill sync audit

The comparison used the local source skill and integration snapshots against the
clean `feat/sync-generic-skills` baseline. Digests below identify exact compared
bytes (SHA-256, first 12 hex characters). Customer context, credentials, generated
images, caches and repository-specific automation were excluded from the port.

## Missing skills

| Skill | Baseline/source finding | Port decision |
| --- | --- | --- |
| nano-banana-blog-image | Missing; two image scripts and prompt guidance | Port cover and teaching-asset modes; configurable workspace style, output and optional logo |
| nano-banana-infographic-image | Missing; infographic/card generation | Port structure, aspect, crop and optional logo controls; generic examples |
| nano-banana-og-image | Missing; single and TSV batch generation | Port both modes; explicit owner manifest, no customer page inventory |
| cwv-local | Missing; Lighthouse runner | Port with workspace output; correct incomplete INP semantics |
| reddit-monitor-drafts | Missing; monitor/discovery runner and tests | Port bounded requests/cache/dedup, rules, eligibility, personas and draft review; neutral fallback advice |
| roundup-outreach | Missing; backlink and mention helpers plus tests | Port evidence reports and local drafts; use existing budget client and explicit dated prices |
| directory-submission-playwright | Source directory has no SKILL.md or implementation, only empty runtime directories | Implement generic Playwright workflow and offline listing/duplicate-plan validator; do not claim a source script was ported |

## Shared skill decisions

- **seo-graph:** retain workspace JSON configuration, optional entity registry,
  explicit NLP modes, portable model cache, budget gate, strict missing-input
  handling and existing tests. The source's extra graph-test bulk is dependency
  stubbing, not new behavior. Adapt source route-owner checks to owner-supplied
  `known_routes`, without framework paths. Add the requested conversion-link audit
  using saved graph and page-impression data; this is a new generic implementation.
- **conversion-aware-ctr:** source differences are customer-specific routing,
  conversion taxonomy and update-date inference. Retain the target's configurable
  events, workspace date mapping, generic conversion boost and setup blockers.
- **gsc-health:** retain target generic route classification, environment handling,
  preflight robustness and CLI overrides. Connect the new adjacent local CWV runner
  while preserving `GSC_LOCAL_CWV_SCRIPT`. Source depth-based blog classification
  assumes a particular multilingual route layout and is not portable.
- **novel-topic-discovery:** retain supplied business relevance, neutral clusters,
  configurable inventory and seed-based relevance. Source hardcoded geographic
  families, language/topic heuristics and optimistic inferred dimensions are not
  universal upgrades. Restore the useful generic evidence/novelty/pilot guidance.

### Exact shared-file comparison

| File | Baseline digest | Source digest | Finding |
| --- | --- | --- | --- |
| `seo-graph/SKILL.md` | e083660889fd | a14df898ccc6 | differs |
| `seo-graph/agents/openai.yaml` | absent | e6d1ddcd6d1d | source-only UI metadata |
| `seo-graph/references/authority-consensus.md` | 6fb272f5123c | 5f5b95bb0ac8 | differs |
| `seo-graph/references/passage-retrieval.md` | 3031f1250d6e | c518ff3987a5 | differs |
| `seo-graph/references/schema.md` | 344b08369ec9 | 9385c67df505 | differs |
| `seo-graph/requirements.txt` | 750e8ff2935c | 750e8ff2935c | identical |
| `seo-graph/scripts/analyze_seo_graph.py` | 861f82d5b48a | 21f108c1e003 | differs |
| `seo-graph/scripts/build_seo_graph.py` | 216fec9da0f1 | 759e396a1506 | differs |
| `seo-graph/scripts/nlp_semantics.py` | 32e61a5fe8eb | 57a11a9c3b3d | differs |
| `seo-graph/scripts/render_seo_graph_html.py` | a07bae2c087e | 208ae5297386 | differs |
| `seo-graph/scripts/run_authority_consensus_audit.py` | 2c93697bb39b | 34b9da15384b | differs |
| `seo-graph/scripts/run_passage_retrieval_audit.py` | 4019c7a310d4 | 450caa479457 | differs |
| `seo-graph/scripts/simulate_cannibalization_whatif.py` | 0c5307d1c9e0 | ff826fe2a07a | differs |
| `seo-graph/scripts/summarize_seo_graph_run.py` | d72a55000a1f | 6d9c42e868b1 | differs |
| `seo-graph/tests/test_authority_consensus_audit.py` | de4b41b353b9 | 0a8cf027d4a7 | differs |
| `seo-graph/tests/test_passage_retrieval_audit.py` | f98ae5b283a5 | 521c465710f0 | differs |
| `seo-graph/tests/test_seo_graph_v2.py` | 608d1b326350 | 79fb5e63aec2 | differs |
| `seo-graph/tests/test_summarize_seo_graph_run.py` | 28f43aab036f | 0ff6beaa2520 | differs |
| `conversion-aware-ctr/SKILL.md` | 4d519c86b92e | fd0b8a727e63 | differs |
| `conversion-aware-ctr/agents/openai.yaml` | absent | 6ec1d8d3293e | source-only UI metadata |
| `conversion-aware-ctr/scripts/run_ctr_analysis.py` | 25a164ddddac | 79026dae782b | differs |
| `gsc-health/SKILL.md` | 9a05837929f3 | 032ab2e3ae66 | differs |
| `gsc-health/agents/openai.yaml` | absent | 7abea3692fcf | source-only UI metadata |
| `gsc-health/references/dashboard-snapshot.example.json` | 5164789ed0ed | e6663bdbfabe | differs |
| `gsc-health/scripts/gsc-health` | a93b20e050e4 | e0984ad8050f | differs |
| `gsc-health/scripts/gsc_health_lib.py` | 671c5a091f42 | ffd54b89a40f | differs |
| `gsc-health/scripts/run_full_health.py` | 4890ee6f9ff8 | 68e9a5beba03 | differs |
| `gsc-health/scripts/run_indexing_export.py` | 61db95545654 | 2c775c55a25f | differs |
| `gsc-health/scripts/run_redirect_audit.py` | 1f2ceb9c714f | 905b6a2d04c9 | differs |
| `gsc-health/tests/test_gsc_health.py` | b006c75a7b7f | 9bb6cf793c9c | differs |
| `novel-topic-discovery/SKILL.md` | d69d7b134837 | 47a66cde4052 | differs |
| `novel-topic-discovery/agents/openai.yaml` | absent | 7a1763de5dc8 | source-only UI metadata |
| `novel-topic-discovery/references/candidate-schema.json` | 7f9c8ec0d5d5 | cac458316af5 | differs |
| `novel-topic-discovery/references/scoring-model.md` | 2d8aa3269bf0 | a38cc459dd0e | differs |
| `novel-topic-discovery/references/source-playbook.md` | 7f7a2301434a | 4b937df3c784 | differs |
| `novel-topic-discovery/scripts/collect_dataforseo_candidates.py` | 3e0d6f2107ed | 7fa66d732bc7 | differs |
| `novel-topic-discovery/scripts/run_novel_topic_discovery.py` | dab8f180ff7f | b32e4e70ea75 | differs |
| `novel-topic-discovery/tests/test_collect_dataforseo_candidates.py` | a38631d25d83 | d55c6870cc14 | differs |
| `novel-topic-discovery/tests/test_novel_topic_discovery.py` | 397e5b43c08e | 65f40ee1bc51 | differs |

## Workflow and integration decisions

| Source area | Target result |
| --- | --- |
| optimize | Preserve existing passage-readiness module/tests; add shared primary-source/GEO review, frontmatter/link synchronization and money-page linking guidance |
| research | Add bounded competitor top-page CLI and its tests; parameterize content inventory and workspace outputs |
| rewrite / write | Backport natural claim-level citations, private verification logs, meaningful dates, no fabricated access-date/process boilerplate and natural query coverage |
| scrub | Add file/code modes, frontmatter preservation, link-integrity guard and wrapper CLIs; retain target phrase cleanup; preserve executable code and fenced snippets |
| analyze-existing | Keep existing keyword-target CLI; share sourcing/GEO rules and live verification requirements |
| performance-review | Add GSC-first bounded live opportunity CLI, configurable business/brand terms and truthful provider errors; keep local export scoring |
| integration dataforseo | Existing additive `dataforseo_audit.py` already contains source generic API, request shape, retry, caching, pricing and budget behavior; retain legacy client compatibility |
| integration data_aggregator | Backport provider status, explicit paid opt-in, GSC-first workflow and site-health aggregation while retaining optional Exa support; remove implicit paid ranking calls |
| other integrations | Analysis modules already equal or target contains generic improvements (notably GA4 compatibility); retain them |
| optional treg | Document schema discovery for connected GSC, ranked keywords and keyword ideas, bounded costs and normalized workspace exports; preserve direct credentials |

### Exact integration-module comparison

The source DataForSEO implementation is compared with the additive budget client,
which is the corresponding modern target implementation. The legacy client remains
available for existing callers.

| Source module | Corresponding baseline digest | Source digest | Finding |
| --- | --- | --- | --- |
| `content_humanizer_audit.py` | 2acc7846f026 | d51e123fb074 | differs |
| `content_length_comparator.py` | 1ba8c476c5a5 | 1ba8c476c5a5 | identical |
| `content_scrubber.py` | fa81b535a69c | f497ba69f53e | differs |
| `data_aggregator.py` | e929c0dfd802 | f0583a5f6d7f | differs |
| `dataforseo.py` | 13e2d1620b95 | 901f443481fd | differs |
| `google_analytics.py` | 261dd1044626 | b91164f28885 | differs |
| `google_search_console.py` | 537dac4e884c | 05dc4fcdbcfc | differs |
| `keyword_analyzer.py` | 9fdc69965648 | 9fdc69965648 | identical |
| `readability_scorer.py` | ebe744ca9ae4 | ebe744ca9ae4 | identical |
| `search_intent_analyzer.py` | 161908b2a520 | 161908b2a520 | identical |
| `seo_opportunities.py` | 61a8c60e4d7a | 5cfb929f1710 | differs |
| `seo_quality_rater.py` | da93d3798c3d | da93d3798c3d | identical |

## Exclusions and validation scope

Repository-specific admin publishing, issue triage and session-history skills were
excluded as requested, along with customer assets/configuration, secrets and
runtime state. No external submissions, outreach sends, model generations or paid
provider calls were performed. Tests use synthetic inputs and mocked queue HTTP.

`pytest.ini` explicitly collects root and nested skill tests, excluding standalone
provider demonstration scripts. Run with `SEO_GRAPH_SEMANTIC_MODE=lexical` to avoid
NLP model downloads. Unit tests, Python compilation, shell syntax, skill metadata,
workspace smoke runs and brand/path scans form the final verification.
