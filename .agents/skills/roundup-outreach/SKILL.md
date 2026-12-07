---
name: roundup-outreach
description: Research relevant roundup inclusion opportunities, inventory backlinks, and verify unlinked brand mentions; prepare evidence-backed outreach drafts.
---

# Roundup Outreach

Use owner-supplied product facts, target audience, domain and competitor list.
Inspect `seo-machine/scripts/preflight.py` and prefer host-managed search/data
connectors when available. Run helpers by installed path from the workspace. The
helpers depend on adjacent `seo-machine/data_sources/modules/dataforseo_audit.py`,
`requests` and `python-dotenv`; install both skills together. Missing provider setup
blocks live research. Do not claim inaccessible pages contain no links or mentions.

Discover relevant editorial roundups using explicit topic/category queries. Verify
the live page's audience fit, recency, inclusion criteria, existing product mention,
link destination, author and contact route. Exclude duplicate listings, irrelevant
pages and undisclosed paid placements. Record evidence URL, date, opportunity type,
proposed reader value, destination and confidence in a workspace outreach ledger.

```bash
# Cost-plan preview, no provider calls
python3 <skill>/scripts/run_backlink_inventory.py --target example.com --dry-run
python3 <skill>/scripts/run_unlinked_mention_audit.py --brand "Example Brand" --site-domain example.com --context-terms review software --dry-run
# Audit supplied candidate pages without paid discovery (fetches their HTML)
python3 <skill>/scripts/run_unlinked_mention_audit.py --brand "Example Brand" --site-domain example.com --urls-file research/candidates.txt
# Regenerate backlink artifacts from a saved provider response, no calls
python3 <skill>/scripts/run_backlink_inventory.py --target example.com --from-json research/backlinks.json
```

Backlink inventory preserves referring page/domain, anchor, dofollow status, first/
last seen and provider totals, then emits JSON/CSV/Markdown plus a domain summary.
It is a provider snapshot, not an exhaustive map of the web. Unlinked-mention audits
check visible brand text, direct/redirected links, social pages, canonical URLs and
metadata, distinguishing observed unlinked mentions from ambiguous manual-review
cases. Both support configurable workspace output directories.

For paid discovery, first review the plan with the owner, verify current provider
pricing, then pass `--enable-paid --budget-usd N --pricing-as-of YYYY-MM-DD` plus
`--request-price-usd` and `--row-price-usd` for backlinks, or `--serp-price-usd` per
ten results for mentions. `DATAFORSEO_PAID_ENABLED=true` and direct credentials are
also required. No embedded price is a current quote. Requests are bounded by the
plan and hard client budget; inspect errors and actual costs before a retry.

Prepare a short outreach draft describing the specific page, why inclusion helps
its readers, accurate product fit and one relevant link. Save drafts and evidence
locally. Do not send email, post, submit forms or buy placement without explicit
owner approval. After an authorized action, record the observed receipt/status;
verify uncertain outcomes before retrying.
