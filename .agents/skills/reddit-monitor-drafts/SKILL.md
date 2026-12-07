---
name: reddit-monitor-drafts
description: Discover relevant Reddit communities, monitor questions, and prepare policy-aware reply drafts for human review without posting.
---

# Reddit Monitor Drafts

Collect relevant posts/comments, score audience and product fit, inspect community
rules and account eligibility, and produce a local approval queue. This helper
never posts. Choose subreddits, topics and product facts from owner-supplied context.

Copy [config.example.json](references/config.example.json) into the workspace and
replace the illustrative product, keywords and subreddit with the owner's actual
facts. Unknown account age, karma and participation stay unknown. Keep a truthful
affiliation disclosure; don't invent a founder identity or a history of use.

```bash
python3 <skill>/scripts/reddit_monitor.py --config context/reddit.json --mode discover --out research/reddit-discovery.json
python3 <skill>/scripts/reddit_monitor.py --config context/reddit.json --out research/reddit-drafts.json
```

The standard-library runner uses public Reddit JSON with bounded concurrency,
request budgets, TTL caches and persistent seen-item deduplication. Configure
`runtime.state_path` and `runtime.cache_dir` in the workspace; defaults are
`output/reddit-monitor/state.json` and `output/reddit-monitor/cache`. A blocked
endpoint is unavailable evidence. Follow the [browser fallback](references/playwright-fallback.md)
when the host has an authorized browser; never bypass access controls.

Discovery scores combine audience, solution and pain-point signals. Monitoring
checks rules, account age/karma requirements, prior community participation,
promotion restrictions and unknown assumptions. Restricted promotion or unknown
eligibility routes to manual review. Local fallback drafts ask for context and
suggest bounded experiments; revise them with actual topic expertise before use.
Optional LLM drafting is disabled by default; enable only with configured provider
credentials, model and an approved scope/cost allowance. Missing setup blocks that
mode. Persona rotation changes voice and fit, never the truth of affiliation.

Read [reply-policy.md](references/reply-policy.md) before drafting. Output includes
advice-only, disclosed-mention, skip and manual-review decisions, preflight reasons,
relevance evidence and style/humanizer flags. Review suggested replies for factual
accuracy, authentic voice, duplicate content and subreddit rules. Sending or posting
requires a separate explicit owner instruction.
