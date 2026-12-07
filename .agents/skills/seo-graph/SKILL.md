---
name: seo-graph
description: Build portable internal-link and topical SEO graphs; diagnose cannibalization, query ownership, authority, consensus and passage retrieval from supplied content.
---

# SEO Graph

Run helpers by their installed paths with the customer's workspace as CWD.
`<skill>` below means this installed seo-graph directory. All generated CSV,
Markdown, JSON, GEXF and HTML artifacts go under workspace `research/`.
`--repo-root` selects another customer workspace; it never selects installed code.

## Readiness and inputs

Install `<skill>/requirements.txt` in the user's chosen Python environment.
The default semantic mode requires a spaCy model (`SEO_GRAPH_SPACY_MODEL`, default
`en_core_web_sm`) and sentence-transformers model (`SEO_GRAPH_EMBED_MODEL`, default
`all-MiniLM-L6-v2`). Missing packages or models block that mode. To explicitly
choose a lower fidelity, deterministic lexical diagnostic with no NER, set
`SEO_GRAPH_SEMANTIC_MODE=lexical`. Label its results as lexical heuristics.
Model caches use the OS temporary directory or `SEO_GRAPH_MODEL_CACHE_DIR`.

By default, the builder reads Markdown/MDX under workspace `content/`. Supply
`seo-graph.json` or `--config PATH` for your actual content globs, URL prefixes,
site domain and context paths. Copy and adapt [the example](references/config.example.json).
No customer domain or keywords are bundled. Frontmatter `url` overrides the
mapped path and must be site-relative. Absolute links count as internal only
when their hostname exactly matches configured `site_domain`. Relative links
beginning with `/` work without a configured domain.

Optional customer-authored context includes `context/target-keywords.md`,
`context/internal-links-map.md`, `context/entity-registry.json`, `topics/queue.md`
and `topics/used.md`. Missing optional context disables those evidence classes;
no content or no matching content globs is an input error. A registry must be
supplied to resolve curated identities. Do not invent sameAs identities.
See [schema](references/schema.md) for node, edge and input fields.

## Local workflow

```sh
python3 <skill>/scripts/build_seo_graph.py --write-json
python3 <skill>/scripts/analyze_seo_graph.py --diagnose-cannibalization --diagnose-limit 15
python3 <skill>/scripts/simulate_cannibalization_whatif.py --url-path /product-guide --title "Candidate title"
python3 <skill>/scripts/summarize_seo_graph_run.py --output research/graph-summary.md
python3 <skill>/scripts/render_seo_graph_html.py --view clean
```

The analyzer computes internal PageRank, orphan/weak pages, cluster coverage,
reciprocal link gaps, entity quality, canonical conflicts, anchor relevance,
keyword expansion and probable cannibalization pairs. Diagnose shared keywords
and metadata triggers before proposing consolidation. The simulation changes an
in-memory copy; it does not edit content. Queue suggestions exclude used and checked topics. The analyzer does not publish
or edit content drafts.

Artifacts include `seo-graph-report-*`, nodes/edges CSVs, `seo-cannibalization-*`,
`seo-canonical-conflicts-*`, `seo-anchor-relevance-*`,
`seo-hub-link-opportunities-*`, keyword expansion/opportunity CSVs and GEXF.
The renderer writes an interactive HTML view, static by default. Scores identify
review candidates; overlapping queries alone do not prove harmful competition.

## Authority and passage audits

Read [authority/consensus](references/authority-consensus.md) and
[passage retrieval](references/passage-retrieval.md) for evidence interpretation.

```sh
python3 <skill>/scripts/run_authority_consensus_audit.py --query "your query" --dry-run --budget-usd 0.10
python3 <skill>/scripts/run_authority_consensus_audit.py --query "your query" --serp-json research/serps.json --backlinks-csv research/backlinks.csv
python3 <skill>/scripts/run_passage_retrieval_audit.py --query "your query" --owner "your query=/product-guide"
```

Local evidence reuse makes no paid calls. Before any paid collection, inspect
readiness, review endpoints, locale, limits, pricing date and maximum allowance,
and obtain the owner's approval of that scope and cost. Paid execution requires
`--enable-paid`, positive `--budget-usd`, `DATAFORSEO_PAID_ENABLED=true`,
`DATAFORSEO_LOGIN` and `DATAFORSEO_PASSWORD`. The client is installed alongside
SEO Machine in `data_sources/modules/dataforseo_audit.py`; it grants no access.
Never run a paid example as routine validation. API failures remain errors.

Keep internal authority, external authority, relevance, distinctiveness and
consensus separate. SERP agreement is not factual corroboration. Passage windows
are diagnostic units, not writing-length requirements. These heuristics do not
emulate Google Search or establish ranking, citation visibility or lift.

## Validate changes

```sh
python3 -m unittest discover -s <skill>/tests
```

## Money-page / conversion-page link audit

Run `scripts/audit_conversion_links.py --graph research/seo-graph-DATE.json
--gsc-pages research/gsc-pages.json --target /pricing --target /tools/planner
--min-impressions 100 --max-inbound 2 --output research/conversion-links.json`.
The graph is the builder's JSON artifact. Supply normalized GSC page rows
or page-dimension API `keys` rows, one aggregate per page and measurement window;
CSV `page,impressions` also works. The local helper counts distinct contextual
inbound pages, flags zero/few high-impression blog referrers and proposes missing
links for topical review. It reports absent graph targets and empty exports
explicitly. It excludes navigation or routes outside the graph and cannot establish
ranking or conversion lift. Choose target paths from actual business context.

Use optional `known_routes` in `seo-graph.json` for owner-confirmed canonical
entity routes outside the Markdown inventory (for example app pages). This avoids
framework-specific route paths. It confirms configured route existence only;
those pages still need inclusion in the graph to count their contextual links.

## Dense-embedding overlap, H2 cannibalization & competitor whitespace audit

For long-form libraries where 256-token local models truncate article bodies or where you want to compare your content against exported competitor keywords in the same embedding space, run:

```sh
python3 <skill>/scripts/run_embedding_cluster_audit.py \
  --content-dir blog=content/blog \
  --content-dir compare=content/compare \
  --ignore-same-collection compare \
  --competitor-keywords research/competitor-keywords.json \
  --embed-provider auto \
  --cache-dir .cache/seo-embeddings \
  --output-json research/embedding-cluster-audit.json \
  --output-md research/embedding-cluster-audit.md
```

- **Providers:** `auto` uses OpenAI `text-embedding-3-small` when `OPENAI_API_KEY` is present (8,192-token context, multilingual), or falls back to deterministic `hash` mode for offline tests; `sentence-transformers` is also supported locally. Zero third-party Python packages are required (NumPy accelerates matrix products when installed).
- **Disk cache:** Vectors are cached by `(model, sha256(text))` under `--cache-dir` so repeated runs incur zero API cost.
- **Outputs:** Article-level cannibalization pairs, cross-article H2 section overlap pairs, and competitor keyword clusters classified into `missing`, `adjacent`, and `covered` buckets ranked by `total_volume * max(avg_cpc, 0.5) / (avg_kd + 10)`.
- Use `--ignore-same-collection <label>` to suppress expected template similarity among programmatic comparison pages while still comparing them against editorial posts and competitor clusters.
