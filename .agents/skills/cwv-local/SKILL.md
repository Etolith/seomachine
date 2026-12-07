---
name: cwv-local
description: Run local Lighthouse and Chrome performance audits for supplied URLs, with mobile/desktop lab metrics and diagnostic reports; no API keys needed.
---

# Local Core Web Vitals Diagnostics

Run by installed path from the user's workspace:

```bash
python3 <skill>/scripts/run_cwv_local.py https://example.com --strategies mobile,desktop --output research/cwv.md
python3 <skill>/scripts/run_cwv_local.py --urls-file research/urls.txt
```

Requires Node/npx, Lighthouse and a local Chrome/Chromium/Edge executable. Use
`--chrome-path`, `CHROME_PATH` or `LIGHTHOUSE_CHROMIUM_PATH` when discovery fails.
The runner checks prerequisites, validates/deduplicates URLs, runs each strategy,
and writes timestamped Markdown in the workspace. Raw Lighthouse JSON is temporary
and removed after the report is built.
`--timeout-sec`, `--max-wait-ms` and `--top-diagnostics` bound the work. Missing
prerequisites and failed runs exit nonzero; report them as unavailable.

Inspect LCP, CLS, FCP, TBT, Speed Index and diagnostic opportunities. Lighthouse
navigation runs usually cannot measure real INP; unavailable INP stays unknown,
and TBT is only a lab proxy. Lab measurements vary with machine and network.
They do not establish field CWV compliance or replace CrUX/GSC real-user evidence.
Use the exact URL, strategy and reported diagnostics to investigate regressions.
