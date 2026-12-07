# Scoring, novelty, and expansion gates

## Score contract

Score every dimension from 0 to 1, retain the component values and an `observed`, `inferred`, or `unknown` status, and render a 0–100 opportunity score. Unknown evidence contributes zero; do not silently convert it into strong evidence.

| Dimension | Weight | Interpretation |
| --- | ---: | --- |
| Search demand | 12 | GSC impressions and/or externally estimated volume |
| Demand trajectory | 6 | comparable-window or historical growth |
| SERP weakness | 12 | weak, stale, thin, mismatched, or non-specialist winners |
| Business relevance | 14 | fit with the owner-supplied audience, product and business outcomes |
| Distinctiveness | 14 | value beyond restating existing SERP answers |
| First-party evidence | 12 | approved aggregate product data, tests, or demonstrable expertise |
| Visual/interactive potential | 8 | useful diagram, calculator, checker, quiz, or practice interaction |
| Social/short-form potential | 6 | understandable hook and demonstrable payoff |
| Conversion proximity | 10 | natural handoff into a relevant product experience |
| Cluster scalability | 6 | supports multiple distinct owners without thin permutations |

Subtract up to 15 points for cannibalization risk. Clamp the result to 0–100.

## Evidence confidence

Report confidence separately from opportunity score.

- **High:** at least three independent tracks or strong first-party evidence plus current search/SERP evidence.
- **Medium:** two tracks with current provenance, or one strong first-party/search source.
- **Low:** one indirect source, missing dates/locales, or mostly heuristic framing.

Do not multiply the score by confidence: the user needs to see a potentially strong but poorly validated idea. Use confidence to determine the next validation action.

## Priority rules

- **P1:** score at least 70, confidence at least medium, cannibalization risk below 0.65, a passed novelty gate, and a concrete validation path.
- **P2:** score at least 55 with a passed novelty gate, or a documented human override for a high-scoring candidate that needs evidence/ownership resolution.
- **P3:** score 40–54; retain for monitoring or social testing.
- **Hold:** below 40, duplicate intent, unsafe evidence, or no credible differentiated value.

Human review may override the tier only with a written reason.

## Novelty test

A candidate is novel only if at least one is true:

1. The owner can publish proprietary evidence or an original analysis.
2. The user can complete a task competitors do not support.
3. The format materially improves understanding: interactive diagnostic, calculator, visual explanation, media comparison, or quiz.
4. Audience evidence reveals a repeated problem that keyword tools understate.
5. Existing information can be reorganized into a defensible new decision framework or dataset.

A new modifier, title, or AI-written summary does not pass the novelty test.

## Cannibalization interpretation

- Similarity at or above 0.86: presume duplicate ownership until intent analysis proves otherwise.
- 0.72–0.85: inspect page purpose, SERP overlap, and query/page GSC data.
- Below 0.72: usually safe, but confirm shared head terms and internal-link ownership.

Do not automatically canonicalize a visual and an article. They may deserve separate ownership when one targets image/diagram intent and the other instructional intent.

## Controlled pSEO gate

Before a pilot, define:

- finite entity/template universe
- one canonical URL per intent
- 5–10 pilot pages
- unique-value invariants for every page
- editorial and factual review requirements
- sitemap/indexation behavior
- internal-link hub
- conversion destination
- measurement window beginning after confirmed indexation

Expand only if the pilot satisfies all agreed gates. Recommended defaults:

- at least 80% of pilot pages indexed
- at least half show meaningful non-brand impressions within 6–8 measured weeks
- no material query ownership split with an existing page
- at least one engagement or assisted-conversion signal is positive
- pages pass the repository's scrub, optimize, graph, citation, and quality workflows

Stop or consolidate when the template creates thin substitutions, near-duplicate answers, zero-demand pages, or deteriorating sitewide ownership.

These thresholds are editorial gates, not observed traffic or ranking forecasts.
