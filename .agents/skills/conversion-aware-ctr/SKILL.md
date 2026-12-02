---
name: conversion-aware-ctr
description: Prioritize CTR opportunities by joining GSC search performance with GA4 post-click engagement and optional configured PostHog conversion evidence.
---

# Conversion-aware CTR

Run `python3 <skill>/scripts/run_ctr_analysis.py --help` using this installed
skill's path and the customer's workspace as CWD. Reports go to workspace
`research/` or `--output-dir`. `--no-write` prints the report.

Requires the adjacent seo-machine modules, Google API/GA4 packages and
python-dotenv. Configure `GSC_SITE_URL`, `GSC_CREDENTIALS_PATH`,
`GA4_PROPERTY_ID` and `GA4_CREDENTIALS_PATH` with read access. Relative credential
paths resolve from CWD. Optional workspace `.env` and `config/.env` are loaded.
Missing packages or configuration block analysis. Prefer approved connected
exports when direct credentials are unavailable; do not claim this skill grants
account access.

```sh
python3 <skill>/scripts/run_ctr_analysis.py --days 28 --min-impressions 50
```

The report compares empirical position-band CTR medians, observed query wording,
Google organic GA4 landing-page engagement, sample sizes and tracking anomalies.
An optional workspace `content-updates.json` maps URL paths to ISO update dates,
for example `{ "/product-guide": "2026-01-15" }`; recent changes are monitored
before another metadata test. No site routing or event schema is assumed.

For optional PostHog evidence, configure `POSTHOG_PERSONAL_API_KEY`,
`POSTHOG_PROJECT_ID` and `POSTHOG_API_HOST`, then repeat `--cta-event NAME` and
`--conversion-event NAME` for the actual event taxonomy. This optional adapter
expects `session_id`, `page_path`, `first_utm_source` and `first_utm_medium`
properties; export/adapt data first if your schema differs. Missing PostHog
setup is explicitly unavailable. Never interpret it as zero conversions.

GSC clicks and consent-limited GA4 sessions have different scopes. Modeled gains
are diagnostic gaps to observed site medians, not forecasts or causal lift.
Review proposed content changes before any external publication.
