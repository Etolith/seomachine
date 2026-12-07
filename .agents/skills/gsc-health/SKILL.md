---
name: gsc-health
description: Audit Google Search Console sitemap indexing, redirects, cannibalization, decay, HTTPS, rich results and sampled Core Web Vitals with resumable evidence reports.
---

# GSC Health

Run the installed helpers with the customer's workspace as CWD. `<skill>` means
this installed gsc-health directory. Code imports resolve from the adjacent
seo-machine package; input files, credentials, checkpoints and reports resolve
from the customer workspace. Never write customer configuration into the skill.

## Readiness

Install `<skill>/requirements.txt` into the chosen runtime. Configure
`GSC_SITE_URL` (URL-prefix or sc-domain property) and `GSC_CREDENTIALS_PATH`
(readable service-account JSON with access to that property). Relative credential
paths resolve from CWD. Optional workspace `.env` and `config/.env` files load
without replacing existing environment settings. Do not print or commit secrets.
Missing packages, missing credentials or unreadable files are setup blockers.
A host connection must be checked through its own tools; a skill supplies no grant.

```sh
python3 <skill>/scripts/run_full_health.py --max-urls 25 --skip-cwv
python3 <skill>/scripts/run_indexing_export.py --max-urls 100
python3 <skill>/scripts/run_redirect_audit.py --prefix /blog
```

The shell launcher supports exactly `full`, `indexing-export` and `redirects`:
`sh <skill>/scripts/gsc-health full --max-urls 25`. It checks workspace virtual
environments and then PATH for compatible Python and packages.
Use `--help` on each Python entrypoint for filtering, output and resume options.

## Scope and outputs

The full audit creates `research/gsc-health-YYYY-MM-DD.md`, a structured JSON
report and an incremental progress checkpoint. It inspects sitemap URLs,
compares performance windows, finds multi-page queries and decay, and reports
rich-result visibility, device/country breakdowns and HTTPS signals. URL
Inspection consumes quota; choose an explicit `--max-urls` and concurrency.
Partial API failures are limitations, never evidence of zero site issues.

A dated manual dashboard capture may be supplied using `--dashboard-snapshot`;
see [the synthetic example](references/dashboard-snapshot.example.json).
Sitemap-scoped URL Inspection samples must not be presented as the all-known
Page indexing dashboard. Dashboard-only evidence remains unavailable without a
snapshot. Compare only reports with the same scope and windows.

`GSC_CORE_PATHS` optionally adds comma-separated business-critical URL paths.
Route classification is a generic heuristic; verify it against the site's actual
structure before acting. PageSpeed samples do not reproduce the Search Console
CWV dashboard. Optional local fallback requires an explicitly configured
`GSC_LOCAL_CWV_SCRIPT`; absent tooling is reported unavailable.

Audits are read-only against GSC. Any sitemap submission/removal or external
publication requires the owner's approval of the exact destination and change.
These reports do not prove ranking or traffic lift.

## Tests

```sh
python3 -m unittest discover -s <skill>/tests
```

When installed alongside `cwv-local`, the full-health runner uses that sibling
for optional lab diagnostics. `GSC_LOCAL_CWV_SCRIPT` overrides it. Missing tooling
is unavailable evidence, never a successful CWV pass.
