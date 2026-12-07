# Source collection and normalization

## Collection order

1. Repository inventory and current SEO graph
2. GSC hidden demand and comparable movement
3. Audience-language evidence
4. Proprietary corpus/practice evidence
5. Budgeted DataForSEO and live SERPs for the shortlisted questions

This order prevents paid tools from driving an unbounded crawl and prevents competitor calendars from defining the site's strategy.

## Track-specific evidence

### Search demand

Collect exact date windows, locale, device, query, page, clicks, impressions, CTR, position, and comparable movement. Preserve anonymization/row-limit limitations.

Useful existing artifacts:

- `research/seo-opportunities-YYYY-MM-DD.json`
- GSC query/page CSV or JSON exports
- `research/gsc-health-YYYY-MM-DD.json`

For DataForSEO, use the adjacent client in `seo-machine/data_sources/modules/dataforseo_audit.py`. Follow
[the performance review workflow](../../seo-machine/references/commands/performance-review.md) and approve scope, dated pricing and allowance before charged calls. Relevant methods include:

- `related_keywords`
- `keyword_suggestions`
- `keyword_ideas`
- `keyword_overview`
- `historical_keyword_data`
- `ranked_keywords`
- `competitors_domain`
- `domain_intersection`
- `page_intersection`
- `serp_batch`

DataForSEO Live SERP, Related Keywords, and Keyword Suggestions accept one task per Live request. Send individual keyword tasks from the start; keep the same total budget and request cap. Keyword Ideas instead accepts one task containing a `keywords` array.

### Competitors

Start with no more than eight relevant domains. Record why each domain is a product competitor, content competitor, SERP competitor, or format inspiration. These are not interchangeable.

Normalize evidence into:

- keyword/topic
- competitor domains and ranking URLs
- intersection count
- recurring page type
- missing angle or reader outcome
- freshness and source timestamp

Do not recommend a topic solely because one competitor ranks for it.

### Audience language

Use Reddit monitoring, community searches, YouTube comments, reviews, support messages supplied by the user, and GSC oddities. Record exact wording without retaining personal identifiers.

Normalize:

- problem/question
- frequency or repeated-source count
- attempted workaround
- dissatisfaction or missing outcome
- community/source URL
- observed date
- promotional sensitivity

Audience evidence may justify a social-first experiment even when keyword volume is unavailable.

### Proprietary evidence

Use authorized read-only exports of aggregated product usage, support questions,
tasks, user goals and quality/error measurements. Minimum useful fields are the
reader task, context, aggregate evidence, collection window and methodology.
Never include personal identifiers or small cohorts that could identify a person.
Research claims need a documented sample, exclusions, aggregation method and review.

## Input files

The runner accepts repeated `--source TRACK=PATH` arguments. Supported formats are JSON, JSONL/NDJSON, and CSV.

Preferred track names:

- `search-demand`
- `competitor`
- `audience`
- `proprietary`

Existing reports are adapted best-effort. For reliable results, emit records following `candidate-schema.json`.

## Provenance minimum

Every candidate should retain:

- source/track
- source URL or artifact path
- collection date
- data window, if relevant
- locale/language/device, if relevant
- endpoint/provider, if relevant
- cache status and actual cost for paid evidence
- known limitations or partial failures

The final report must not combine GSC, DataForSEO, Reddit, web, and first-party metrics as though they were measured the same way.

Use [SEO Machine's connected-data guide](../../seo-machine/references/connected-data.md)
when the owner supplies broker/connector exports. Business relevance, clusters and
proprietary claims remain supplied evidence; no niche heuristics are assumed.
