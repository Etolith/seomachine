---
name: directory-submission-playwright
description: Prepare accurate directory listings and submit owner-approved entries with Playwright, duplicate tracking and observed receipts.
---

# Directory Submission with Playwright

Use for a requested directory campaign or an identified directory submission.
Take product name, canonical URL, category, descriptions, screenshots, pricing and
contact details from the owner or authorized workspace context. Do not invent
facts, testimonials, languages, founders, traffic or pricing. Keep customer data
and evidence in the workspace.

Copy [listing.example.json](references/listing.example.json), fill the real listing
and review it locally:

```bash
python3 <skill>/scripts/prepare_submission.py context/listing.json --ledger output/directories.json --output output/submission-plan.json
```

The standard-library helper validates the listing and detects prior submissions;
it does not open a browser, send data or mark an entry submitted. A duplicate
is a review blocker. The plan exposes the exact directory, product URL and fields.

Use the host's supported Playwright browser or browser connector. Read the current
submission page and category requirements first; inspect accessible labels and
locators from the live page. Check for an existing listing and owner ledger entry.
Fill the reviewed fields using current page locators, and inspect the completed
form. Leave unsupported required fields unresolved for the owner. Stop for login,
CAPTCHA or required payment; do not bypass restrictions or assume an allowance.

Before the final external submission, require explicit owner approval of the
concrete listing and destination (an earlier exact approval remains valid). Submit
once and inspect the resulting page. Record directory URL, submitted product URL,
UTC time, receipt/evidence path and status (`submitted`, `pending_review`,
`published`, `rejected` or `unknown`) in the workspace ledger. A click is not proof
of acceptance; verify an uncertain result before retrying. Do not promise backlinks,
dofollow status, indexing or traffic. Paid upgrades need an approved spend limit.
