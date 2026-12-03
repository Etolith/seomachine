# Authority, relevance, and consensus audit

Read this reference when the request concerns PageRank, topical authority, external topical maps, backlinks as an authority signal, source consensus, or citation readiness.

## Keep the evidence classes separate

The audit reports five component scores from 0 to 1:

| Component | Meaning | Evidence |
|---|---|---|
| Internal authority | Relative ability to receive and distribute authority inside Site | Weighted internal-link PageRank and inbound links |
| Topical relevance | Fit between a query and its selected canonical owner | Title, description, URL, body, keywords, entities, and intent |
| External authority | Relevant independent sites linking to the canonical owner | Live dofollow backlinks, referring-domain rank, anchor/context relevance, spam exclusions |
| Consensus/corroboration | Coverage of recurring SERP subtopics plus independent factual sourcing | Repetition across distinct ranking domains and primary/independent citation domains |
| Distinctiveness | Value beyond reproducing the SERP baseline | Semantic distance plus first-party evidence, practice, media, visual, diagnostic, or interactive markers |

Never call internal PageRank “Google PageRank.” Never infer authority from raw backlink counts. Never treat agreement among ranking pages as proof that a factual claim is true.

## External topical map

The persistent map is a directed graph connecting:

```text
query -> ranking page -> publishing domain
query -> configured site canonical owner
ranking page -> recurring consensus term
site owner -> covered consensus term
```

Repeated results from the same domain count once toward consensus. Keep observed evidence, inferred scores, and unknown values distinguishable.

## Paid-data gate

The audit can use DataForSEO live organic SERPs and live dofollow backlinks. Before a paid run:

1. Print endpoints, task/request counts, depth/row limits, dated unit estimates, maximum estimated cost, and the hard budget.
2. Require `--enable-paid`, a positive `--budget-usd`, configured credentials, and the environment’s paid-data gate.
3. Cap a first audit at 20 SERPs of depth 10 and 1,000 backlink rows.
4. Preserve actual provider cost and collection errors in the evidence JSON.

Use sanitized `--serp-json` and `--backlinks-csv` inputs for repeat audits without another paid call.
Use `--evidence-json` to replay both evidence classes from a prior audit without another paid call.

## Canonical ownership

Do not select an owner from semantic similarity alone. Combine semantic fit with exact title/URL language and page-type intent. Report the runner-up and classify ownership as `strong`, `contested`, `inferred`, or `gap_or_ambiguous`. Treat `contested`, `inferred`, and `gap_or_ambiguous` as editorial decisions to resolve, not established canonicals.

Report SERP alignment separately from ownership. A page can be the intentional owner and still cover too little of the current result-set consensus. Use `priority_action` to distinguish ownership repair, topic-alignment work, internal authority, editorial authority, and distinctiveness.

Strip SERP-interface boilerplate such as “read more” before scoring consensus. A recurring phrase is useful only when it represents a reader subtopic, decision criterion, entity, method, or factual concept.

## Interpretation

- Fix ownership/relevance before building links to the wrong page.
- Use internal links to concentrate authority around the canonical owner.
- Prefer relevant page-level editorial links over indiscriminate domain-level link volume.
- Cover consensus terms only when they improve the reader’s answer.
- Add primary sources for factual claims even if the SERP repeats the claim widely.
- Preserve a differentiated contribution: first-party data, concrete examples, media, diagnostics, visuals, interaction, or a clearer decision framework.

The composite readiness score is a prioritization aid, not a ranking prediction. Review its components before acting.
