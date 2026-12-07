# Performance Review

Start with `scripts/preflight.py` and inspect actual GSC/GA4 connection scope.
For saved query/page rows use `scripts/score_seo_opportunities.py`. For a live
GSC-first review run `scripts/run_performance_review.py --dry-run`; it fetches GSC
but makes no paid calls. Supply brand/topical terms with repeatable `--brand-term`
and `--topical-term`; the target domain comes from workspace `COMPANY_DOMAIN`.

The shortlist protects top-five results, separates low CTR, decline, commercial
intent and cannibalization, and checks current versus previous query/page evidence.
Use adjacent `conversion-aware-ctr` for GA4 engagement and optional configured
PostHog conversion evidence. Missing providers are setup blockers, never zeros.

Paid enrichment is optional and bounded by `--enable-paid`, `--budget-usd`,
`--max-requests`, `DATAFORSEO_PAID_ENABLED=true`, direct credentials and current
endpoint unit prices plus `DATAFORSEO_PRICING_AS_OF`. The budget-aware client plans
and caps each request; deeper SERPs and backlinks need explicit opt-in. Prefer
[connected data](../connected-data.md) when the owner uses host connectors or `treg`;
those exported observations can be scored locally without raw local API keys.

Write evidence, data windows, opportunity scores/components, recommended owner,
competing URLs, unknowns, provider cost/errors and next actions into workspace
research artifacts. A score prioritizes editorial review and does not forecast
ranking or traffic gains. Read [sourcing and GEO](../sourcing-and-geo.md) before
refreshing claims. Use [the conversion link audit](../../../seo-graph/SKILL.md)
to inspect whether high-impression posts support the money pages before expanding
informational content. Never publish or contact third parties without owner approval.
