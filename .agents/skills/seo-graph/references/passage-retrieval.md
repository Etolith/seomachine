# Passage retrieval and answerability audit

Read this reference when evaluating whether a page contains a passage that can be retrieved and understood for a primary query or query fan-out.

## Model the useful concepts, not proprietary Google Search internals

Keep these evidence classes separate:

| Layer | Audit proxy | Interpretation |
|---|---|---|
| Lexical retrieval | BM25-style score | Does the passage use the reader's natural wording? |
| Semantic retrieval | Sentence embedding similarity | Is the passage conceptually relevant without an exact match? |
| Reranking | Optional cross-encoder or labeled heuristic proxy | Does the passage answer the query in context? |
| Extractability | Heading, direct answer, self-contained context, contrast, example, structure, citation | Can the passage stand alone without becoming cryptic? |
| Freshness | Query volatility plus an accurate modified date | Does this particular intent need factual re-verification? |
| Observed response | GSC CTR plus consent-limited GA4/PostHog evidence | Do people select and value the result? This is not Google's private pCTR. |

Do not claim that Gecko, Jetstream, Agent Search ranking expressions, or Discovery Engine field flags describe Google Search's production implementation. Do not label local embeddings with proprietary model names.

## Diagnostic windows are not writing targets

The runner creates temporary 100–500-token analysis windows and repeats ancestor headings so long sections can be tested consistently. Never tell writers to make every section 500 tokens. Google Search's current official guidance explicitly identifies artificial chunking as an unnecessary optimization tactic.

Write for the reader:

- Use a descriptive or question-led heading when it helps navigation.
- Put the answer before background when the intent is answerable directly.
- Name the subject in the extracted passage instead of relying on “this,” “it,” or the previous section.
- Add definitions, contrasts, examples, tables, lists, citations, media, or visuals only when they improve the answer.
- Preserve nuance; a short answer can be followed by caveats and practice guidance.

## Run

Use prior authority and consensus artifacts when available:

```bash
python3 .agents/skills/seo-graph/scripts/run_passage_retrieval_audit.py \
  --authority-scores research/seo-authority-consensus-scores-YYYY-MM-DD.csv \
  --consensus-terms research/seo-consensus-terms-YYYY-MM-DD.csv
```

Add `--enable-cross-encoder` when model download and execution are acceptable. If loading fails, the runner labels its reranking signal `heuristic_proxy`; it must never silently claim cross-encoder evidence.

Use `--owner 'query=/canonical/path'` to override an unresolved canonical. Resolve ownership before editing a passage on the wrong page.

## Interpret

- `missing_retrievable_passage`: add or assign a proper section owner.
- `semantic_match_weak_answer`: the concept is present but the answer is not extractable.
- `lexical_gap`: align the heading/opening with natural query language without keyword stuffing.
- `context_gap`: make the section independently understandable.
- `answer_buried`: move the answer before background or caveats.
- `strong_passage`: keep it human-first and add only distinctive value.
- `validate_or_ignore_fanout`: confirm demand in GSC, keyword data, or a live SERP before creating or expanding content.

Passage scores are prioritization aids, not ranking predictions. Review the actual passage before editing it.
