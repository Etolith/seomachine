---
name: novel-topic-discovery
description: Score and deduplicate cross-source topic candidates against workspace content and queue history, with novelty, ownership, business relevance and evidence gates.
---

# Novel Topic Discovery

Run helpers by installed path with the customer's workspace as CWD. `<skill>`
means this installed directory. Scoring uses only Python's standard library.
It makes no network calls, edits no content and only previews queue additions.

```sh
python3 <skill>/scripts/run_novel_topic_discovery.py --source search-demand=research/candidates.json
```

Repeat `--source TRACK=PATH` for `search-demand`, `competitor`, `audience` or
`proprietary` evidence in JSON, JSONL or CSV. See
[candidate schema](references/candidate-schema.json),
[scoring](references/scoring-model.md) and [sources](references/source-playbook.md).
Customer content under `content/` plus `topics/queue.md` and `topics/used.md`
forms the comparison inventory. Use `--repo-root`, `--queue-file`, `--used-file`,
`--content-dir` and `--output-dir` to select actual workspace inputs/outputs.
Missing explicitly supplied inputs are errors.

Supply `business_relevance`, `conversion_proximity`, `first_party_evidence`,
`distinctiveness` and other scoring evidence; absent business facts remain
unknown. No product relevance or topic taxonomy is inferred from private data.
Outputs are dated Markdown, CSV, JSON and a queue preview in `research/`.
Heuristic similarity is a review signal; check canonical ownership manually.

## Optional bounded collection

The collector requires python-dotenv, requests and the adjacent seo-machine
`dataforseo_audit.py` client. First run a plan:

```sh
python3 <skill>/scripts/collect_dataforseo_candidates.py --seed "your topic" --dry-run
```

Before charged calls, inspect provider readiness and obtain approval of the
endpoints, locale, seeds, request limits and maximum allowance. Supply dated
endpoint estimates (`--pricing-as-of`, `--estimate-*-usd`), positive
`--budget-usd`, bounded `--max-requests` and `--enable-paid`.
`DATAFORSEO_LOGIN`, `DATAFORSEO_PASSWORD` and `DATAFORSEO_PAID_ENABLED=true`
are required. `COMPANY_DOMAIN` optionally identifies the target domain.
Missing setup or unknown pricing blocks paid execution. A downloaded skill
grants no account access. No paid calls are part of routine validation.

Scores, novelty gates and queue previews do not establish demand, ranking,
citation visibility or conversion lift. Publishing requires owner approval of
the destination and content.

## Tests

```sh
python3 -m unittest discover -s <skill>/tests
```
