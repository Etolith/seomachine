# Topic scoring

Weights total 100: search demand 12, trajectory 6, SERP weakness 12,
business relevance 14, distinctiveness 14, first-party evidence 12,
visual potential 8, social potential 6, conversion proximity 10 and
cluster scalability 6. Values are bounded to 0–1. Missing dimensions are unknown;
their numeric contribution is zero but they are not observed zero measurements.

Demand and trajectory are derived from supplied numbers. Business-specific
dimensions must be supplied, with provenance and observed/inferred/unknown status.
Duplicate merging preserves query variants, sources, owners and evidence.
Inventory overlap can recommend improving the existing owner instead of a new
page. A high score alone does not pass the novelty or evidence-confidence gates.
Queue previews contain only gated candidates and never modify the live queue.
These are prioritization heuristics, not traffic or ranking forecasts.
