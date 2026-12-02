#!/usr/bin/env python3
"""Normalize and score cross-source novel topic opportunities without network calls."""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable


ROOT = Path.cwd()
TRACKS = {"search-demand", "competitor", "audience", "proprietary"}
WEIGHTS = {
    "search_demand": 12,
    "trajectory": 6,
    "serp_weakness": 12,
    "business_relevance": 14,
    "distinctiveness": 14,
    "first_party_evidence": 12,
    "visual_potential": 8,
    "social_potential": 6,
    "conversion_proximity": 10,
    "cluster_scalability": 6,
}
STOPWORDS = {
    "a", "an", "and", "are", "for", "how", "in", "is", "of", "the", "to", "what", "why", "with",
}


def clamp(value: Any, default: float = 0.0) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return default


def number(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def ascii_text(value: Any) -> str:
    raw = unicodedata.normalize("NFKD", str(value or ""))
    return "".join(ch for ch in raw if not unicodedata.combining(ch))


def normalize(value: Any) -> str:
    text = ascii_text(value).lower().replace("’", "'")
    text = re.sub(r"[^a-z0-9']+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def tokens(value: Any) -> set[str]:
    return {token for token in normalize(value).split() if token not in STOPWORDS and len(token) > 1}


def similarity(left: Any, right: Any) -> float:
    a, b = normalize(left), normalize(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    at, bt = tokens(a), tokens(b)
    jaccard = len(at & bt) / len(at | bt) if at | bt else 0.0
    sequence = SequenceMatcher(None, a, b).ratio()
    return round(0.65 * jaccard + 0.35 * sequence, 4)


def inventory_similarity(candidate: Any, inventory_title: Any) -> float:
    base = similarity(candidate, inventory_title)
    candidate_tokens = tokens(candidate)
    inventory_tokens = tokens(inventory_title)
    if len(candidate_tokens) >= 3 and candidate_tokens <= inventory_tokens:
        base = max(base, 0.9)
    return round(base, 4)


def slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", normalize(value)).strip("-")


def first(record: dict[str, Any], *paths: str) -> Any:
    for path in paths:
        value: Any = record
        for part in path.split("."):
            if not isinstance(value, dict) or part not in value:
                value = None
                break
            value = value[part]
        if value not in (None, "", []):
            return value
    return None


def as_list(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [item.strip() for item in re.split(r"\s*\|\s*|\s*;\s*", value) if item.strip()]
    return [str(value)]


def infer_cluster(title: str) -> str:
    return "Unassigned"


def infer_format(title: str, track: str) -> str:
    value = normalize(title)
    if re.search(r"checker|builder|calculator|converter|decision tree|planner|diagnostic|visualizer", value):
        return "interactive-tool"
    if "quiz" in value or "test yourself" in value:
        return "quiz"
    if re.search(r"study|dataset|data|most .* struggle|across [0-9]+", value):
        return "dataset"
    if re.search(r"template|examples by category", value):
        return "pseo-template"
    if re.search(r"diagram|chart|stock level|visual guide", value):
        return "visual-guide"
    if track == "audience" and not re.search(r"guide|how|why|best|meaning", value):
        return "social-first-experiment"
    return "article"


def heuristic(title: str, pattern: str, high: float, low: float) -> float:
    return high if re.search(pattern, normalize(title)) else low


@dataclass
class InventoryItem:
    title: str
    path: str
    kind: str


@dataclass
class Candidate:
    title: str
    track: str
    tracks: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    source_urls: list[str] = field(default_factory=list)
    owning_pages: list[str] = field(default_factory=list)
    search_volume: float | None = None
    gsc_impressions: float | None = None
    growth_pct: float | None = None
    search_intent: str | None = None
    parent_cluster: str = ""
    recommended_format: str = "article"
    dimensions: dict[str, float] = field(default_factory=dict)
    dimension_statuses: dict[str, str] = field(default_factory=dict)
    explicit_cannibalization_risk: float | None = None
    competitor_weaknesses: list[str] = field(default_factory=list)
    required_sources: list[str] = field(default_factory=list)
    supporting_topics: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    novelty_reasons: list[str] = field(default_factory=list)
    provenance: list[dict[str, Any]] = field(default_factory=list)
    collected_at: list[str] = field(default_factory=list)
    query_variants: list[str] = field(default_factory=list)
    raw_records: list[dict[str, Any]] = field(default_factory=list)
    closest_inventory: InventoryItem | None = None
    overlap_similarity: float = 0.0
    opportunity_score: float = 0.0
    evidence_confidence: float = 0.0
    evidence_confidence_label: str = "low"
    novelty_gate_passed: bool = False
    priority: str = "Hold"

    def __post_init__(self) -> None:
        if not self.tracks:
            self.tracks = [self.track]
        if not self.query_variants:
            self.query_variants = [self.title]

    @property
    def candidate_id(self) -> str:
        return slugify(self.title)


def extract_records(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("candidates", "opportunities", "items", "results", "rows"):
        rows = payload.get(key)
        if isinstance(rows, list):
            return [row for row in rows if isinstance(row, dict)]
    return [payload]


def load_source(spec: str) -> tuple[str, Path, list[dict[str, Any]], dict[str, Any]]:
    if "=" not in spec:
        raise ValueError(f"Invalid --source {spec!r}; expected TRACK=PATH")
    track, raw_path = spec.split("=", 1)
    track = track.strip().lower()
    if track not in TRACKS:
        raise ValueError(f"Unknown track {track!r}; expected one of {sorted(TRACKS)}")
    path = Path(raw_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    metadata: dict[str, Any] = {"track": track, "path": str(path)}
    if path.suffix.lower() == ".csv":
        with path.open(newline="", encoding="utf-8") as handle:
            return track, path, list(csv.DictReader(handle)), metadata
    if path.suffix.lower() in {".jsonl", ".ndjson"}:
        rows = []
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    rows.append(json.loads(line))
        return track, path, rows, metadata
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        costs = payload.get("costs") or {}
        metadata["actual_cost_usd"] = number(costs.get("actual_cost_usd")) or 0.0
        metadata["generated_at"] = payload.get("generated_at") or payload.get("completed_at_utc")
        metadata["errors"] = payload.get("errors") or []
    return track, path, extract_records(payload), metadata


def candidate_title(record: dict[str, Any]) -> str:
    value = first(
        record, "candidate", "topic", "keyword", "query", "term", "title", "name", "text",
        "keyword_data.keyword", "dataforseo.keyword", "enrichment.keyword_overview.keyword",
    )
    return re.sub(r"\s+", " ", str(value or "")).strip()


def dimension(
    record: dict[str, Any],
    *paths: str,
    inferred: float | None = None,
) -> tuple[float, str]:
    value = first(record, *paths)
    if value is not None:
        return clamp(value), "observed"
    if inferred is not None:
        return clamp(inferred), "inferred"
    return 0.0, "unknown"


def provenance_records(record: dict[str, Any], source: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    direct = record.get("provenance")
    if isinstance(direct, dict):
        rows.append(dict(direct))
    elif isinstance(direct, list):
        rows.extend(dict(row) for row in direct if isinstance(row, dict))
    evidence_sources = record.get("evidence_sources")
    if isinstance(evidence_sources, list):
        rows.extend(dict(row) for row in evidence_sources if isinstance(row, dict))
    if not rows:
        rows.append({"source_artifact": source})
    for row in rows:
        row.setdefault("source_artifact", source)
    return rows


def adapt_record(record: dict[str, Any], track: str, source: str) -> Candidate | None:
    title = candidate_title(record)
    if len(title) < 2:
        return None
    fmt = str(first(record, "recommended_format", "format") or infer_format(title, track))
    cluster = str(first(record, "parent_cluster", "cluster") or infer_cluster(title))
    volume = number(first(
        record, "search_volume", "volume", "dataforseo.search_volume", "keyword_info.search_volume",
        "keyword_data.keyword_info.search_volume", "enrichment.keyword_overview.search_volume",
    ))
    impressions = number(first(record, "gsc_impressions", "impressions", "current_impressions"))
    growth = number(first(
        record, "growth_pct", "growth", "impressions_growth_pct",
        "search_volume_trend.yearly", "keyword_data.keyword_info.search_volume_trend.yearly",
    ))
    dimension_pairs = {key: dimension(record, key) for key in (
        "serp_weakness", "business_relevance", "distinctiveness", "first_party_evidence",
        "visual_potential", "social_potential", "conversion_proximity", "cluster_scalability",
    )}
    dimensions = {key: value for key, (value, _) in dimension_pairs.items()}
    statuses = {key: status for key, (_, status) in dimension_pairs.items()}
    supplied_statuses = record.get("dimension_statuses")
    if isinstance(supplied_statuses, dict):
        for key, status in supplied_statuses.items():
            if key in statuses and status in {"observed", "inferred", "unknown"}:
                statuses[key] = status
    collected = as_list(first(record, "collected_at", "data_freshness", "generated_at"))
    provenance = provenance_records(record, source)
    for row in provenance:
        for key in ("data_timestamp", "request_timestamp", "collected_at", "end_date"):
            if row.get(key):
                collected.append(str(row[key]))
    candidate = Candidate(
        title=title,
        track=track,
        sources=[source],
        source_urls=as_list(first(record, "source_url", "url", "permalink")),
        owning_pages=as_list(first(record, "primary_page", "recommended_owning_page", "owning_page")),
        search_volume=volume,
        gsc_impressions=impressions,
        growth_pct=growth,
        search_intent=first(
            record, "search_intent", "intent", "dataforseo.search_intent",
            "keyword_data.search_intent_info.main_intent", "enrichment.keyword_overview.search_intent",
        ),
        parent_cluster=cluster,
        recommended_format=fmt,
        dimensions=dimensions,
        dimension_statuses=statuses,
        explicit_cannibalization_risk=number(first(record, "cannibalization_risk")),
        competitor_weaknesses=as_list(first(record, "competitor_weaknesses", "competitor_weakness", "content_gap")),
        required_sources=as_list(first(record, "required_sources")),
        supporting_topics=as_list(first(record, "supporting_topics")),
        notes=as_list(first(record, "notes", "evidence")),
        novelty_reasons=as_list(first(record, "novelty_reasons", "novelty_evidence")),
        provenance=provenance,
        collected_at=sorted(set(collected)),
        raw_records=[record],
    )
    return candidate


def merge_candidates(candidates: list[Candidate], threshold: float = 0.86) -> tuple[list[Candidate], list[dict[str, str]]]:
    merged: list[Candidate] = []
    decisions: list[dict[str, str]] = []
    for candidate in sorted(candidates, key=lambda row: (row.search_volume or 0, row.gsc_impressions or 0), reverse=True):
        match = next(
            (
                row for row in merged
                if similarity(row.title, candidate.title) >= threshold
                or bool(set(row.owning_pages) & set(candidate.owning_pages))
            ),
            None,
        )
        if not match:
            merged.append(candidate)
            continue
        decisions.append({"kept": match.title, "merged": candidate.title})
        match.tracks = sorted(set(match.tracks + candidate.tracks))
        match.sources = sorted(set(match.sources + candidate.sources))
        match.source_urls = sorted(set(match.source_urls + candidate.source_urls))
        match.owning_pages = sorted(set(match.owning_pages + candidate.owning_pages))
        match.search_volume = max(filter(lambda value: value is not None, [match.search_volume, candidate.search_volume]), default=None)
        match.gsc_impressions = max(filter(lambda value: value is not None, [match.gsc_impressions, candidate.gsc_impressions]), default=None)
        match.growth_pct = max(filter(lambda value: value is not None, [match.growth_pct, candidate.growth_pct]), default=None)
        match.search_intent = match.search_intent or candidate.search_intent
        for key in WEIGHTS:
            if key in match.dimensions or key in candidate.dimensions:
                left_status = match.dimension_statuses.get(key, "unknown")
                right_status = candidate.dimension_statuses.get(key, "unknown")
                left_value = match.dimensions.get(key, 0.0)
                right_value = candidate.dimensions.get(key, 0.0)
                if left_status == "unknown":
                    match.dimensions[key], match.dimension_statuses[key] = right_value, right_status
                elif right_status == "unknown":
                    pass
                elif left_status == "observed" and right_status != "observed":
                    pass
                elif right_status == "observed" and left_status != "observed":
                    match.dimensions[key], match.dimension_statuses[key] = right_value, right_status
                else:
                    match.dimensions[key] = round((left_value + right_value) / 2, 4)
                    match.dimension_statuses[key] = left_status
        risks = [value for value in (match.explicit_cannibalization_risk, candidate.explicit_cannibalization_risk) if value is not None]
        match.explicit_cannibalization_risk = max(risks, default=None)
        match.competitor_weaknesses = sorted(set(match.competitor_weaknesses + candidate.competitor_weaknesses))
        match.required_sources = sorted(set(match.required_sources + candidate.required_sources))
        match.supporting_topics = sorted(set(match.supporting_topics + candidate.supporting_topics))
        match.notes = sorted(set(match.notes + candidate.notes))
        match.novelty_reasons = sorted(set(match.novelty_reasons + candidate.novelty_reasons))
        match.provenance.extend(row for row in candidate.provenance if row not in match.provenance)
        match.collected_at = sorted(set(match.collected_at + candidate.collected_at))
        match.query_variants = sorted(set(match.query_variants + candidate.query_variants))
        match.raw_records.extend(candidate.raw_records)
    return merged, decisions


def frontmatter_title(path: Path) -> str:
    text = path.read_text(encoding="utf-8", errors="ignore")[:12000]
    match = re.search(r"^title:\s*[\"']?(.*?)[\"']?\s*$", text, re.MULTILINE)
    if match:
        return match.group(1).strip().strip("\"'")
    heading = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
    return heading.group(1).strip() if heading else path.stem.replace("-", " ")


def load_inventory(root: Path, queue_file: Path, used_file: Path, content_dir: Path | None = None) -> list[InventoryItem]:
    inventory: list[InventoryItem] = []
    for path in sorted((content_dir or root / "content").rglob("*")):
        if path.is_file() and path.suffix in {".md", ".mdx"}:
            inventory.append(InventoryItem(frontmatter_title(path), str(path.relative_to(root)), "published"))
    for path, kind in ((queue_file, "queue"), (used_file, "used")):
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            cleaned = re.sub(r"^\s*-\s*(?:\[[ xX]\]\s*)?", "", line).split("|", 1)[0].strip()
            if cleaned and not cleaned.startswith("#") and len(cleaned) > 4:
                inventory.append(InventoryItem(cleaned, str(path.relative_to(root)), kind))
    return inventory


def demand_score(candidate: Candidate) -> float:
    volume = math.log10(1 + max(0.0, candidate.search_volume or 0.0)) / math.log10(50001)
    impressions = math.log10(1 + max(0.0, candidate.gsc_impressions or 0.0)) / math.log10(50001)
    observed = max(volume, impressions)
    return clamp(observed)


def trajectory_score(candidate: Candidate) -> float:
    if candidate.growth_pct is None:
        return 0.0
    return clamp((candidate.growth_pct + 20) / 120)


def supporting_topics(cluster: str) -> list[str]:
    return []  # Supplied supporting_topics remain customer evidence.


def required_sources(candidate: Candidate) -> list[str]:
    required = list(candidate.required_sources)
    if "search-demand" in candidate.tracks:
        required += ["current GSC or keyword evidence", "top-10 SERP intent review"]
    if "competitor" in candidate.tracks:
        required += ["current competitor URLs", "independent evidence for factual claims"]
    if "audience" in candidate.tracks:
        required += ["dated audience examples", "community-policy-safe evidence"]
    if "proprietary" in candidate.tracks:
        required += ["aggregated first-party export", "documented methodology and privacy review"]
    return sorted(set(required))


def evaluate_novelty(candidate: Candidate) -> list[str]:
    reasons = list(candidate.novelty_reasons)
    if (
        candidate.dimension_statuses.get("first_party_evidence") == "observed"
        and candidate.dimensions.get("first_party_evidence", 0) >= 0.6
    ):
        reasons.append("documented first-party evidence or original analysis")
    if (
        candidate.dimension_statuses.get("distinctiveness") == "observed"
        and candidate.dimensions.get("distinctiveness", 0) >= 0.6
        and candidate.recommended_format in {"interactive-tool", "quiz", "visual-guide", "dataset"}
    ):
        reasons.append("documented differentiated task or explanatory format")
    if (
        candidate.dimension_statuses.get("distinctiveness") == "observed"
        and candidate.dimensions.get("distinctiveness", 0) >= 0.6
        and candidate.competitor_weaknesses
    ):
        reasons.append("documented competitor outcome gap")
    return sorted(set(reasons))


def confidence(candidate: Candidate) -> tuple[float, str]:
    dated = bool(candidate.collected_at) or any(
        any(row.get(key) for key in ("request_timestamp", "data_timestamp", "collected_at", "end_date"))
        for row in candidate.provenance
    )
    has_demand = candidate.search_volume is not None or candidate.gsc_impressions is not None
    has_current_serp = any("serp" in str(row.get("endpoint") or "").lower() for row in candidate.provenance)
    verified_search = dated and (has_demand or bool(candidate.search_intent and has_current_serp))
    strong_first_party = (
        "proprietary" in candidate.tracks
        and candidate.dimension_statuses.get("first_party_evidence") == "observed"
        and candidate.dimensions.get("first_party_evidence", 0) >= 0.6
    )
    if len(candidate.tracks) >= 3 or (strong_first_party and "search-demand" in candidate.tracks and dated):
        return 0.85, "high"
    if (len(candidate.tracks) >= 2 and dated) or verified_search or strong_first_party:
        return 0.6, "medium"
    return 0.3, "low"


def validation_experiment(candidate: Candidate, recommended_action: str) -> str:
    if recommended_action == "strengthen-existing-owner":
        return "Refresh the owning page around the grouped query variants; preserve one canonical URL, then compare query coverage, CTR, position, engagement, and assisted conversion after reindexation."
    if recommended_action == "review-owner-before-new-page":
        return "Manually compare the candidate with the probable owner and live SERP intent; refresh the owner unless the reader task and query ownership are demonstrably distinct."
    if candidate.recommended_format == "pseo-template":
        return "Publish 5-8 fully reviewed pages; measure 6-8 weeks after indexation; expand only with query ownership, non-brand impressions, no cannibalization, and engagement/conversion evidence."
    if candidate.recommended_format == "interactive-tool":
        return "Ship one useful prototype with an indexable explanation; test completion, shares, referring domains, assisted trials, and target-query impressions before building adjacent tools."
    if candidate.recommended_format == "dataset":
        return "Validate sample size and methodology, pre-pitch five relevant editors/teachers, then publish only if the result is defensible and genuinely non-obvious."
    if candidate.recommended_format == "social-first-experiment":
        return "Publish three short-form variants and monitor saves, substantive comments, repeat questions, and branded/search lift before commissioning a search page."
    return "Validate the top-10 intent and existing owner, publish or refresh one page, then measure non-brand impressions, ranking ownership, engagement, and assisted conversion."


def score_candidates(candidates: list[Candidate], inventory: list[InventoryItem]) -> None:
    for candidate in candidates:
        if inventory:
            closest, overlap = max(((item, inventory_similarity(candidate.title, item.title)) for item in inventory), key=lambda row: row[1])
            for owner in candidate.owning_pages:
                owner_slug = Path(owner.split("?", 1)[0].rstrip("/")).name
                owner_match = next(
                    (item for item in inventory if Path(item.path).stem == owner_slug),
                    None,
                )
                if owner_match:
                    closest, overlap = owner_match, 1.0
                    break
            candidate.closest_inventory, candidate.overlap_similarity = closest, overlap
        risk = clamp(candidate.explicit_cannibalization_risk, 0.0) if candidate.explicit_cannibalization_risk is not None else (
            0.95 if candidate.overlap_similarity >= 0.86 else 0.62 if candidate.overlap_similarity >= 0.72 else 0.12
        )
        dims = {**candidate.dimensions, "search_demand": demand_score(candidate), "trajectory": trajectory_score(candidate)}
        candidate.dimension_statuses["search_demand"] = (
            "observed" if candidate.search_volume is not None or candidate.gsc_impressions is not None else "unknown"
        )
        candidate.dimension_statuses["trajectory"] = "observed" if candidate.growth_pct is not None else "unknown"
        candidate.dimensions = dims
        raw = sum(WEIGHTS[key] * dims.get(key, 0.0) for key in WEIGHTS) - 15 * risk
        candidate.opportunity_score = round(max(0.0, min(100.0, raw)), 1)
        candidate.evidence_confidence, candidate.evidence_confidence_label = confidence(candidate)
        candidate.novelty_reasons = evaluate_novelty(candidate)
        candidate.novelty_gate_passed = bool(candidate.novelty_reasons)
        if candidate.overlap_similarity >= 0.86:
            candidate.priority = "Hold"
        elif candidate.opportunity_score >= 70 and candidate.evidence_confidence_label in {"medium", "high"} and risk < 0.65 and candidate.novelty_gate_passed:
            candidate.priority = "P1"
        elif candidate.opportunity_score >= 55 and candidate.novelty_gate_passed:
            candidate.priority = "P2"
        elif candidate.opportunity_score >= 40 and candidate.novelty_gate_passed:
            candidate.priority = "P3"
        else:
            candidate.priority = "Hold"
        candidate.required_sources = required_sources(candidate)
        if not candidate.supporting_topics:
            candidate.supporting_topics = supporting_topics(candidate.parent_cluster)


def candidate_dict(candidate: Candidate) -> dict[str, Any]:
    risk = 0.95 if candidate.overlap_similarity >= 0.86 else 0.62 if candidate.overlap_similarity >= 0.72 else 0.12
    if candidate.explicit_cannibalization_risk is not None:
        risk = clamp(candidate.explicit_cannibalization_risk)
    recommended_action = (
        "strengthen-existing-owner"
        if candidate.owning_pages or candidate.overlap_similarity >= 0.86
        else "review-owner-before-new-page"
        if candidate.overlap_similarity >= 0.72
        else "validate-new-opportunity"
    )
    recommended_format = (
        "content-refresh"
        if recommended_action == "strengthen-existing-owner"
        else candidate.recommended_format
    )
    return {
        "candidate_id": candidate.candidate_id,
        "candidate": candidate.title,
        "priority": candidate.priority,
        "opportunity_score": candidate.opportunity_score,
        "evidence_confidence": candidate.evidence_confidence,
        "evidence_confidence_label": candidate.evidence_confidence_label,
        "novelty_gate_passed": candidate.novelty_gate_passed,
        "novelty_reasons": candidate.novelty_reasons,
        "tracks": candidate.tracks,
        "source_artifacts": candidate.sources,
        "parent_cluster": candidate.parent_cluster,
        "recommended_format": recommended_format,
        "recommended_action": recommended_action,
        "search_intent": candidate.search_intent,
        "search_volume": candidate.search_volume,
        "gsc_impressions": candidate.gsc_impressions,
        "growth_pct": candidate.growth_pct,
        "score_components": candidate.dimensions,
        "score_component_status": candidate.dimension_statuses,
        "cannibalization_risk": round(risk, 2),
        "existing_overlap": {
            "title": candidate.closest_inventory.title if candidate.closest_inventory else None,
            "path": candidate.closest_inventory.path if candidate.closest_inventory else None,
            "kind": candidate.closest_inventory.kind if candidate.closest_inventory else None,
            "similarity": candidate.overlap_similarity,
        },
        "competitor_weaknesses": candidate.competitor_weaknesses,
        "differentiated_angle": (
            "Use proprietary Site evidence or a task-completing interaction; do not publish a reworded SERP summary."
            if candidate.dimensions.get("first_party_evidence", 0) >= 0.6
            else "Validate a missing reader outcome, original framework, or interactive advantage before production."
        ),
        "required_sources": candidate.required_sources,
        "supporting_topics": candidate.supporting_topics,
        "internal_link_plan": [
            item.path for item in sorted(
                (row for row in ([candidate.closest_inventory] if candidate.closest_inventory else []) if row),
                key=lambda row: row.path,
            )
        ],
        "validation_experiment": validation_experiment(candidate, recommended_action),
        "pseo_pilot": {
            "pilot_pages": "5-8",
            "measurement_window": "6-8 weeks after confirmed indexation",
            "expansion_rule": "Expand only after ownership, demand, engagement/conversion, and cannibalization gates pass.",
        } if recommended_format == "pseo-template" else None,
        "source_urls": candidate.source_urls,
        "provenance": candidate.provenance,
        "collected_at": candidate.collected_at,
        "query_variants": candidate.query_variants,
        "owning_pages": candidate.owning_pages,
        "notes": candidate.notes,
    }


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# Novel Topic Discovery — {report['report_date']}",
        "",
        "## Run summary",
        "",
        f"- Mode: local scoring only; network and paid calls made by this runner: 0",
        f"- Input records: {report['summary']['input_records']}",
        f"- Deduplicated candidates: {report['summary']['deduplicated_candidates']}",
        f"- Candidates retained: {report['summary']['retained_candidates']}",
        f"- Paid cost inherited from source artifacts: ${report['summary']['inherited_actual_cost_usd']:.6f}",
        f"- Inventory entries checked: {report['summary']['inventory_entries']}",
        "",
        "## Ranked opportunities",
        "",
        "| Priority | Score | Confidence | Candidate | Track | Cluster | Format | Overlap |",
        "| --- | ---: | ---: | --- | --- | --- | --- | ---: |",
    ]
    for row in report["candidates"]:
        overlap = row["existing_overlap"]["similarity"]
        lines.append(
            f"| {row['priority']} | {row['opportunity_score']:.1f} | {row['evidence_confidence_label']} | "
            f"{row['candidate']} | {', '.join(row['tracks'])} | {row['parent_cluster']} | "
            f"{row['recommended_format']} | {overlap:.2f} |"
        )
    for row in report["candidates"][:20]:
        overlap = row["existing_overlap"]
        lines += [
            "",
            f"### {row['priority']} — {row['candidate']}",
            "",
            f"- Score / confidence: {row['opportunity_score']:.1f} / {row['evidence_confidence_label']}",
            f"- Novelty gate: {'passed' if row['novelty_gate_passed'] else 'not yet passed'}; reasons: {', '.join(row['novelty_reasons']) or 'none documented'}",
            f"- Parent cluster / format / action: {row['parent_cluster']} / `{row['recommended_format']}` / `{row['recommended_action']}`",
            f"- Demand: volume={row['search_volume']}; GSC impressions={row['gsc_impressions']}; growth={row['growth_pct']}",
            f"- Existing overlap: {overlap['title'] or 'none'} ({overlap['similarity']:.2f}) — {overlap['path'] or 'n/a'}",
            f"- Differentiation: {row['differentiated_angle']}",
            f"- Required evidence: {', '.join(row['required_sources']) or 'manual review'}",
            f"- Supporting work: {', '.join(row['supporting_topics'])}",
            f"- Validation: {row['validation_experiment']}",
        ]
    if report["merged_candidates"]:
        lines += ["", "## Deduplication log", ""]
        lines += [f"- Merged `{row['merged']}` into `{row['kept']}`." for row in report["merged_candidates"]]
    if report["source_status"]:
        lines += ["", "## Source status", ""]
        for source in report["source_status"]:
            lines.append(
                f"- `{source['track']}` — `{source['path']}`; records={source['records']}; "
                f"inherited cost=${source.get('actual_cost_usd', 0):.6f}; errors={len(source.get('errors') or [])}"
            )
    lines += [
        "",
        "## Limitations",
        "",
        "- Scores prioritize comparison and triage; they are not traffic forecasts.",
        "- Missing metrics remain heuristic and require validation before production.",
        "- The queue preview is not approval to publish or mutate the queue.",
        "",
    ]
    return "\n".join(lines)


def render_queue_preview(report: dict[str, Any], limit: int) -> str:
    selected = [
        row for row in report["candidates"]
        if row["priority"] in {"P1", "P2"}
        and row["cannibalization_risk"] < 0.65
        and row["novelty_gate_passed"]
        and row["evidence_confidence_label"] in {"medium", "high"}
        and row["recommended_action"] == "validate-new-opportunity"
    ][:limit]
    lines = [
        f"# Novel Topic Queue Preview — {report['report_date']}",
        "",
        "Preview only. Review ownership, evidence, and pilot gates before patching `topics/queue.md`.",
        "",
    ]
    for row in selected:
        lines.append(
            f"- [ ] {row['candidate']} | cluster: `{row['parent_cluster']}` | format: `{row['recommended_format']}` "
            f"| priority: `{row['priority']}` | score: `{row['opportunity_score']}` | validation: {row['validation_experiment']}"
        )
    if not selected:
        lines.append("No candidates passed the queue-preview gates.")
    lines.append("")
    return "\n".join(lines)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Score cross-source novel Site topic opportunities.")
    parser.add_argument("--source", action="append", required=True, help="Repeat TRACK=PATH for JSON, JSONL, or CSV evidence.")
    parser.add_argument("--repo-root", type=Path, default=ROOT)
    parser.add_argument("--content-dir", type=Path, default=Path("content"))
    parser.add_argument("--queue-file", type=Path, default=Path("topics/queue.md"))
    parser.add_argument("--used-file", type=Path, default=Path("topics/used.md"))
    parser.add_argument("--output-dir", type=Path, default=Path("research"))
    parser.add_argument("--date", dest="report_date", default=date.today().isoformat())
    parser.add_argument("--max-candidates", type=int, default=50)
    parser.add_argument("--min-score", type=float, default=0.0)
    parser.add_argument("--queue-preview-limit", type=int, default=10)
    return parser.parse_args()


def run(args: argparse.Namespace) -> dict[str, Path]:
    root = args.repo_root.expanduser().resolve()
    queue_file = args.queue_file if args.queue_file.is_absolute() else root / args.queue_file
    used_file = args.used_file if args.used_file.is_absolute() else root / args.used_file
    output_dir = args.output_dir if args.output_dir.is_absolute() else root / args.output_dir
    if args.max_candidates < 1 or args.max_candidates > 200:
        raise ValueError("--max-candidates must be between 1 and 200")
    if args.queue_preview_limit < 1 or args.queue_preview_limit > 50:
        raise ValueError("--queue-preview-limit must be between 1 and 50")

    raw_candidates: list[Candidate] = []
    source_status = []
    input_records = 0
    inherited_cost = 0.0
    for spec in args.source:
        track, path, records, metadata = load_source(spec)
        input_records += len(records)
        inherited_cost += float(metadata.get("actual_cost_usd") or 0.0)
        metadata["records"] = len(records)
        source_status.append(metadata)
        for record in records:
            adapted = adapt_record(record, track, str(path))
            if adapted:
                raw_candidates.append(adapted)

    deduped, merged = merge_candidates(raw_candidates)
    content_dir = getattr(args, "content_dir", Path("content"))
    if not content_dir.is_absolute():
        content_dir = root / content_dir
    inventory = load_inventory(root, queue_file, used_file, content_dir)
    score_candidates(deduped, inventory)
    ranked = sorted(deduped, key=lambda row: (row.opportunity_score, row.evidence_confidence), reverse=True)
    ranked = [row for row in ranked if row.opportunity_score >= args.min_score][: args.max_candidates]
    report = {
        "schema_version": "site-novel-topic-discovery/v1",
        "report_date": args.report_date,
        "mode": "local-scoring",
        "summary": {
            "input_records": input_records,
            "adapted_candidates": len(raw_candidates),
            "deduplicated_candidates": len(deduped),
            "retained_candidates": len(ranked),
            "inventory_entries": len(inventory),
            "inherited_actual_cost_usd": round(inherited_cost, 6),
            "priority_counts": dict(Counter(row.priority for row in ranked)),
        },
        "source_status": source_status,
        "merged_candidates": merged,
        "candidates": [candidate_dict(row) for row in ranked],
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    stem = f"novel-topic-discovery-{args.report_date}"
    paths = {
        "markdown": output_dir / f"{stem}.md",
        "json": output_dir / f"{stem}.json",
        "csv": output_dir / f"{stem}.csv",
        "queue_preview": output_dir / f"novel-topic-queue-preview-{args.report_date}.md",
    }
    paths["markdown"].write_text(render_markdown(report), encoding="utf-8")
    paths["json"].write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    csv_fields = [
        "candidate_id", "candidate", "priority", "opportunity_score", "evidence_confidence", "evidence_confidence_label",
        "novelty_gate_passed", "tracks",
        "parent_cluster", "recommended_format", "recommended_action", "search_intent", "search_volume", "gsc_impressions",
        "growth_pct", "cannibalization_risk", "existing_overlap_title", "existing_overlap_path",
        "existing_overlap_similarity", "validation_experiment",
    ]
    with paths["csv"].open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=csv_fields)
        writer.writeheader()
        for row in report["candidates"]:
            writer.writerow({
                **{key: row.get(key) for key in csv_fields},
                "tracks": " | ".join(row["tracks"]),
                "existing_overlap_title": row["existing_overlap"]["title"],
                "existing_overlap_path": row["existing_overlap"]["path"],
                "existing_overlap_similarity": row["existing_overlap"]["similarity"],
            })
    paths["queue_preview"].write_text(render_queue_preview(report, args.queue_preview_limit), encoding="utf-8")
    return paths


def main() -> int:
    args = parse_args()
    try:
        paths = run(args)
    except (ValueError, FileNotFoundError, json.JSONDecodeError) as exc:
        raise SystemExit(str(exc)) from exc
    for label, path in paths.items():
        print(f"{label}: {path}")
    print("network_calls: 0")
    print("paid_calls: 0")
    print("queue_mutated: false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
