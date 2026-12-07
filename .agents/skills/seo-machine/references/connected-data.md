# Optional connected data path

Prefer host-managed GSC and DataForSEO connectors when available. Teams already
using the `treg` CLI can use its connected accounts without storing raw provider
API keys in the project. This is optional; the direct GSC/GA4 credential and
DataForSEO API-key paths remain supported.

Inspect the installed CLI's help, available connections and tool schemas before
constructing commands. Tool IDs and parameter names vary with the installed
registry. Discover the connected `google-search-console` tools for page/query
performance, and `dataforseo.google.domain.ranked_keywords` and
`dataforseo.google.keywords.ideas` for competitor rankings and topic expansion.
Use the actual registered schemas, property/account scope, date range, locale,
device, result limit and pagination controls; do not guess a runnable CLI command.

Before charged queries, confirm the concrete domains/seeds, request and row caps,
current pricing, currency and spend allowance. A broker connection does not waive
provider charges. Use a provider-enforced cap when supported; otherwise stop at
the approved request bounds and report uncertain costs. Do not run both broker
and direct paid paths for the same planned evidence without approval.

Save normalized JSON/CSV in workspace `research/` with provider/tool, collection
time, data window, locale/device, limits, cache state, partial failures and actual
cost if reported. GSC page rows for link audits contain `page,impressions`; query/
page rows for opportunity scoring contain `query,page,clicks,impressions,position`.
Raw Google API `keys` depend on the requested dimensions: normalize explicitly.
Keyword idea records follow the novel-topic-discovery candidate schema. Broker
exports are supplied evidence, not automatically interchangeable raw API responses.

The packaged Python clients do not call `treg`; use saved normalized exports for
local analysis. `preflight.py` checks local packages/environment configuration;
host connections must be inspected separately. Missing setup or access is blocked/
unavailable, not an observed zero. The direct budget-aware DataForSEO client stays
available at `data_sources/modules/dataforseo_audit.py` with explicit paid opt-in.
