#!/usr/bin/env python3
"""Audit whether canonical pages contain retrievable, standalone answer passages.

This is a diagnostic approximation, not a simulation of Google Search. It uses
temporary analysis windows to compare lexical retrieval, embedding similarity,
optional cross-encoder reranking, passage extractability, and freshness. It does
not prescribe a fixed article section length.
"""

from __future__ import annotations

import argparse
import os
import csv
import json
import math
import re
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd


SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_REPO_ROOT = Path.cwd()
SCRIPTS_DIR = SKILL_ROOT / "scripts"
for candidate in (SCRIPT_REPO_ROOT, SCRIPTS_DIR):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

import build_seo_graph as build  # noqa: E402
import run_authority_consensus_audit as authority  # noqa: E402


SCHEMA_VERSION = "site-seo-passage-retrieval/v1"
DEFAULT_WINDOW_TOKENS = 350
DEFAULT_OVERLAP_TOKENS = 45
DEFAULT_FANOUTS = 3
OFFICIAL_SEARCH_GUIDE = "https://developers.google.com/search/docs/fundamentals/ai-optimization-guide"
OFFICIAL_RANKING_GUIDE = "https://developers.google.com/search/docs/appearance/ranking-systems-guide"
AGENT_SEARCH_RANKING_GUIDE = "https://docs.cloud.google.com/generative-ai-app-builder/docs/ranking-overview"
AGENT_SEARCH_CHUNKING_GUIDE = "https://docs.cloud.google.com/generative-ai-app-builder/docs/parse-chunk-documents"

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "best", "by", "can", "do", "does",
    "for", "from", "how", "in", "is", "it", "learn", "of", "on", "or", "the", "to",
    "what", "when", "where", "which", "why", "with", "you", "your",
}
ANSWER_CUES = (
    " is ", " are ", " means ", " refers to ", " works by ", " because ", " the answer ",
    " yes ", " no ", " involves ", " helps ", " improves ", " requires ",
)
CONTRAST_CUES = (" unlike ", " instead ", " whereas ", " compared with ", " compared to ", " versus ", " but ", " not ")
EXAMPLE_CUES = (" for example ", " such as ", " for instance ", " example ", " e g ")
VOLATILE_QUERY_TERMS = {"app", "apps", "best", "price", "pricing", "tool", "tools", "software", "review", "2026"}


@dataclass
class Passage:
    passage_id: str
    page_url: str
    page_title: str
    file_path: str
    h2: str
    h3: str
    heading_path: str
    body_text: str
    retrieval_text: str
    token_count: int
    chunk_index: int
    has_table: bool
    has_list: bool
    has_citation: bool


def normalize_text(value: Any) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", str(value or "").lower())).strip()


def tokens(value: Any, *, keep_stopwords: bool = False) -> list[str]:
    values = [item for item in normalize_text(value).split() if len(item) > 1]
    if keep_stopwords:
        return values
    return [item for item in values if item not in STOPWORDS]


def clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, help="Workspace graph JSON configuration")
    parser.add_argument("--repo-root", type=Path, default=None)
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--date", dest="report_date", default=None)
    parser.add_argument("--query", action="append", default=[], help="Repeatable query to audit")
    parser.add_argument("--owner", action="append", default=[], help="Explicit query=/canonical/path mapping")
    parser.add_argument("--authority-scores", type=Path, default=None, help="Prior authority audit scores CSV")
    parser.add_argument("--consensus-terms", type=Path, default=None, help="Prior consensus terms CSV")
    parser.add_argument("--fanouts-per-query", type=int, default=DEFAULT_FANOUTS)
    parser.add_argument("--window-tokens", type=int, default=DEFAULT_WINDOW_TOKENS)
    parser.add_argument("--overlap-tokens", type=int, default=DEFAULT_OVERLAP_TOKENS)
    parser.add_argument("--candidate-limit", type=int, default=6)
    parser.add_argument("--enable-cross-encoder", action="store_true")
    parser.add_argument("--cross-encoder-model", default="cross-encoder/ms-marco-MiniLM-L-6-v2")
    return parser.parse_args()


def validate_args(args: argparse.Namespace) -> None:
    if not 100 <= args.window_tokens <= 500:
        raise SystemExit("--window-tokens must be between 100 and 500; this is an analysis limit, not a writing target.")
    if not 0 <= args.overlap_tokens < args.window_tokens:
        raise SystemExit("--overlap-tokens must be non-negative and smaller than --window-tokens.")
    if not 0 <= args.fanouts_per_query <= 8:
        raise SystemExit("--fanouts-per-query must be between 0 and 8.")
    if not 1 <= args.candidate_limit <= 20:
        raise SystemExit("--candidate-limit must be between 1 and 20.")


def explicit_owner_map(values: list[str]) -> dict[str, str]:
    owners: dict[str, str] = {}
    for value in values:
        query, separator, url = value.partition("=")
        if not separator or not normalize_text(query) or not url.strip().startswith("/"):
            raise SystemExit(f"Invalid --owner mapping: {value!r}; expected query=/canonical/path")
        owners[normalize_text(query)] = url.strip().rstrip("/") or "/"
    return owners


def load_authority_owners(path: Path | None) -> tuple[list[str], dict[str, str], dict[str, dict[str, str]]]:
    if path is None:
        return [], {}, {}
    if not path.is_file():
        raise FileNotFoundError(path)
    queries: list[str] = []
    owners: dict[str, str] = {}
    metadata: dict[str, dict[str, str]] = {}
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            query = str(row.get("query") or "").strip()
            owner = str(row.get("owner_url") or "").strip()
            if not query or not owner:
                continue
            key = normalize_text(query)
            queries.append(query)
            owners[key] = owner.rstrip("/") or "/"
            metadata[key] = {
                "ownership_status": str(row.get("ownership_status") or "unknown"),
                "serp_alignment_status": str(row.get("serp_alignment_status") or "unknown"),
            }
    return queries, owners, metadata


def load_fanouts(path: Path | None, limit: int) -> dict[str, list[str]]:
    if path is None or limit <= 0:
        return {}
    if not path.is_file():
        raise FileNotFoundError(path)
    rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            query = normalize_text(row.get("query"))
            term = str(row.get("term") or "").strip()
            if not query or not term or normalize_text(term) == query:
                continue
            rows[query].append({
                "term": term,
                "covered": str(row.get("owner_covers_term") or "").lower() == "true",
                "domains": int(float(row.get("supporting_domain_count") or 0)),
                "consensus": float(row.get("domain_consensus") or 0),
            })
    output: dict[str, list[str]] = {}
    for query, candidates in rows.items():
        candidates.sort(key=lambda item: (item["covered"], -item["domains"], -item["consensus"], item["term"]))
        output[query] = [str(item["term"]) for item in candidates[:limit]]
    return output


def clean_heading(value: str) -> str:
    text = re.sub(r"[*_`#]", "", value)
    return re.sub(r"\s+", " ", text).strip()


def clean_mdx_text(value: str) -> str:
    text = str(value or "")
    text = re.sub(r"```[\s\S]*?```", " ", text)
    text = re.sub(r"^\s*(?:import|export)\s+.+$", " ", text, flags=re.MULTILINE)
    text = re.sub(r"<BlogCTA[\s\S]*?/>\s*", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r" \1 ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r" \1 ", text)
    text = re.sub(r"[`*_~]", "", text)
    text = re.sub(r"^\s*[>|]\s?", " ", text, flags=re.MULTILINE)
    return re.sub(r"\s+", " ", text).strip()


def window_text(text: str, limit: int, overlap: int) -> list[str]:
    items = re.findall(r"\S+", text)
    if not items:
        return []
    if len(items) <= limit:
        return [" ".join(items)]
    step = max(1, limit - overlap)
    return [" ".join(items[index : index + limit]) for index in range(0, len(items), step) if items[index : index + limit]]


def parse_passages(repo_root: Path, page: Any, window_limit: int, overlap: int) -> list[Passage]:
    path = repo_root / str(page.file_path)
    _, content = build.load_content_with_frontmatter(path)
    sections: list[dict[str, Any]] = []
    h2 = page.title
    h3 = ""
    buffer: list[str] = []
    in_fence = False

    def flush() -> None:
        raw = "\n".join(buffer).strip()
        if raw:
            sections.append({"h2": h2, "h3": h3, "raw": raw})
        buffer.clear()

    for line in content.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = re.match(r"^(#{2,3})\s+(.+?)\s*$", line)
        if match:
            flush()
            heading = clean_heading(match.group(2))
            if len(match.group(1)) == 2:
                h2, h3 = heading, ""
            else:
                h3 = heading
            continue
        buffer.append(line)
    flush()

    passages: list[Passage] = []
    for section_index, section in enumerate(sections):
        plain = clean_mdx_text(section["raw"])
        if not plain:
            continue
        heading_path = " > ".join(item for item in (page.title, section["h2"], section["h3"]) if item)
        for chunk_index, chunk in enumerate(window_text(plain, window_limit, overlap)):
            passage_id = f"{page.url_path}#s{section_index}-c{chunk_index}"
            raw = section["raw"]
            passages.append(Passage(
                passage_id=passage_id,
                page_url=page.url_path,
                page_title=page.title,
                file_path=page.file_path,
                h2=section["h2"],
                h3=section["h3"],
                heading_path=heading_path,
                body_text=chunk,
                retrieval_text=f"{heading_path}. {chunk}",
                token_count=len(re.findall(r"\S+", chunk)),
                chunk_index=chunk_index,
                has_table=bool(re.search(r"^\s*\|.+\|\s*$", raw, flags=re.MULTILINE)),
                has_list=bool(re.search(r"^\s*(?:[-*]|\d+\.)\s+", raw, flags=re.MULTILINE)),
                has_citation=bool(re.search(r"\[[^\]]+\]\(https?://", raw)),
            ))
    return passages


def bm25_scores(query: str, passages: list[Passage], k1: float = 1.5, b: float = 0.75) -> list[float]:
    query_tokens = tokens(query)
    docs = [tokens(passage.retrieval_text) for passage in passages]
    if not query_tokens or not docs:
        return [0.0 for _ in passages]
    avg_len = sum(len(doc) for doc in docs) / max(1, len(docs))
    frequencies = Counter(token for doc in docs for token in set(doc))
    raw_scores: list[float] = []
    for doc in docs:
        counts = Counter(doc)
        score = 0.0
        for token in query_tokens:
            document_frequency = frequencies.get(token, 0)
            idf = math.log(1 + (len(docs) - document_frequency + 0.5) / (document_frequency + 0.5))
            frequency = counts.get(token, 0)
            denominator = frequency + k1 * (1 - b + b * len(doc) / max(1.0, avg_len))
            score += idf * (frequency * (k1 + 1)) / max(0.0001, denominator)
        raw_scores.append(score)
    maximum = max(raw_scores or [0.0])
    return [round(score / maximum, 4) if maximum > 0 else 0.0 for score in raw_scores]


def heading_query_coverage(query: str, passage: Passage) -> float:
    query_tokens = set(tokens(query))
    if not query_tokens:
        return 0.0
    # Score the local heading, not the repeated page-title ancestor. The title is
    # retained for model context, but it must not make every subsection appear
    # lexically aligned with a broad page-level query.
    heading_tokens = set(tokens(f"{passage.h2} {passage.h3}"))
    return len(query_tokens & heading_tokens) / len(query_tokens)


def extractability_signals(query: str, passage: Passage) -> dict[str, Any]:
    first_words = re.findall(r"\S+", passage.body_text)[:90]
    opening = " " + normalize_text(" ".join(first_words)) + " "
    heading = passage.h3 or passage.h2
    coverage = heading_query_coverage(query, passage)
    heading_intent = "?" in heading or coverage >= 0.5
    direct_answer = 35 <= len(first_words) <= 90 and any(cue in opening for cue in ANSWER_CUES)
    self_contained = coverage >= 0.5 or len(set(tokens(query)) & set(tokens(opening))) >= max(1, len(set(tokens(query))) // 2)
    contrast = any(cue in opening for cue in CONTRAST_CUES)
    example = any(cue in opening for cue in EXAMPLE_CUES)
    structured = passage.has_table or passage.has_list
    score = (
        0.20 * float(heading_intent)
        + 0.28 * float(direct_answer)
        + 0.20 * float(self_contained)
        + 0.10 * float(contrast)
        + 0.08 * float(example)
        + 0.08 * float(structured)
        + 0.06 * float(passage.has_citation)
    )
    return {
        "extractability_score": round(clamp(score), 4),
        "heading_intent": heading_intent,
        "direct_answer": direct_answer,
        "self_contained": self_contained,
        "contrast_present": contrast,
        "example_present": example,
        "structured_format": structured,
        "citation_present": passage.has_citation,
        "heading_query_coverage": round(coverage, 4),
        "answer_preview": " ".join(first_words),
    }


class CrossEncoderScorer:
    def __init__(self, model_name: str, enabled: bool) -> None:
        self.enabled = enabled
        self.model_name = model_name
        self.model: Any = None
        self.error = ""
        if not enabled:
            return
        try:
            from sentence_transformers import CrossEncoder

            self.model = CrossEncoder(model_name)
        except Exception as exc:
            raise RuntimeError("Cross-encoder setup blocked: install sentence-transformers and the requested model, or omit --enable-cross-encoder for the labeled heuristic proxy.") from exc


    @property
    def mode(self) -> str:
        return "cross_encoder" if self.model is not None else "heuristic_proxy"

    def score(self, query: str, candidates: list[Passage], semantic_scores: list[float]) -> list[float]:
        if self.model is not None:
            raw = self.model.predict([(query, passage.retrieval_text) for passage in candidates])
            return [round(1.0 / (1.0 + math.exp(-float(value))), 4) for value in raw]
        query_tokens = set(tokens(query))
        output: list[float] = []
        for passage, semantic in zip(candidates, semantic_scores):
            passage_tokens = set(tokens(passage.retrieval_text))
            coverage = len(query_tokens & passage_tokens) / max(1, len(query_tokens))
            signals = extractability_signals(query, passage)
            output.append(round(clamp(0.48 * semantic + 0.27 * coverage + 0.25 * signals["extractability_score"]), 4))
        return output


def parse_modified_date(metadata: dict[str, Any]) -> date | None:
    for key in ("dateModified", "lastModified", "updatedAt", "updated", "date", "publishedAt", "datePublished"):
        value = metadata.get(key)
        if not value:
            continue
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
        except ValueError:
            try:
                return date.fromisoformat(str(value)[:10])
            except ValueError:
                continue
    return None


def freshness_for_query(query: str, modified: date | None, report_date: date) -> tuple[str, int | None, str]:
    if modified is None:
        return "unknown", None, "Confirm an accurate visible update date when the topic is time-sensitive."
    age = max(0, (report_date - modified).days)
    volatile = bool(set(tokens(query, keep_stopwords=True)) & VOLATILE_QUERY_TERMS)
    threshold = 120 if volatile else 730
    if age <= threshold:
        return "current", age, "No freshness action required."
    if volatile:
        return "review_due", age, "Re-verify products, availability, pricing, and dated recommendations; update only if facts changed."
    return "monitor", age, "Refresh only when examples, evidence, or reader guidance have materially changed."


def fanout_quality(primary_query: str, query: str, scope: str) -> str:
    if scope == "primary":
        return "primary"
    primary_tokens = set(tokens(primary_query))
    query_tokens = set(tokens(query))
    if not query_tokens:
        return "low"
    overlap = len(primary_tokens & query_tokens) / len(query_tokens)
    starts_as_question = bool(re.match(r"^(what|why|how|when|where|which|can|does|is|are)\b", normalize_text(query)))
    if overlap >= 0.66 or (starts_as_question and bool(primary_tokens & query_tokens)):
        return "strong"
    if overlap >= 0.5:
        return "partial"
    return "low"


def recommendation(row: dict[str, Any]) -> tuple[str, str]:
    if row.get("fanout_quality") == "low":
        return "validate_or_ignore_fanout", "Validate this phrase in GSC or keyword/SERP evidence before editing; it may be a snippet fragment rather than a real reader intent."
    if row["hybrid_retrieval_score"] < 0.42:
        return "missing_retrievable_passage", "Add or assign a section that answers this intent; use the query naturally in its heading and opening answer."
    if row["semantic_score"] >= 0.5 and row["extractability_score"] < 0.45:
        return "semantic_match_weak_answer", "Rewrite the opening 40–80 words as a self-contained answer with a definition, contrast, or concrete example."
    if row["semantic_score"] >= 0.5 and row["bm25_score"] < 0.3:
        return "lexical_gap", "Align the heading and first paragraph with the reader's natural wording without repeating keyword variants mechanically."
    if not row["self_contained"]:
        return "context_gap", "Name the subject in the heading or opening instead of relying on previous-section context or pronouns."
    if not row["direct_answer"]:
        return "answer_buried", "Move the direct answer before background, caveats, or the practice explanation."
    return "strong_passage", "Keep the passage human-first; strengthen only with distinctive evidence, examples, media, or visuals."


def evaluate_query(
    query: str,
    primary_query: str,
    scope: str,
    page: Any,
    passages: list[Passage],
    semantic_scorer: Any,
    reranker: CrossEncoderScorer,
    candidate_limit: int,
    modified: date | None,
    report_date: date,
    owner_metadata: dict[str, str],
) -> dict[str, Any]:
    lexical = bm25_scores(query, passages)
    semantic = [round(float(value), 4) for value in semantic_scorer.similarities(query, [p.retrieval_text for p in passages])]
    shortlist = sorted(range(len(passages)), key=lambda idx: 0.46 * lexical[idx] + 0.54 * semantic[idx], reverse=True)[:candidate_limit]
    candidates = [passages[index] for index in shortlist]
    reranked = reranker.score(query, candidates, [semantic[index] for index in shortlist])

    scored: list[tuple[float, int, float, dict[str, Any]]] = []
    for local_index, passage_index in enumerate(shortlist):
        signals = extractability_signals(query, passages[passage_index])
        hybrid = clamp(0.30 * lexical[passage_index] + 0.35 * semantic[passage_index] + 0.35 * reranked[local_index])
        passage_readiness = clamp(0.68 * hybrid + 0.32 * signals["extractability_score"])
        scored.append((passage_readiness, passage_index, reranked[local_index], signals))
    _, best_index, reranker_score, signals = max(scored, key=lambda item: item[0])
    best = passages[best_index]
    hybrid = clamp(0.30 * lexical[best_index] + 0.35 * semantic[best_index] + 0.35 * reranker_score)
    freshness_status, age_days, freshness_action = freshness_for_query(query, modified, report_date)
    candidate_quality = fanout_quality(primary_query, query, scope)
    row: dict[str, Any] = {
        "primary_query": primary_query,
        "query": query,
        "scope": scope,
        "fanout_quality": candidate_quality,
        "owner_url": page.url_path,
        "owner_title": page.title,
        "ownership_status": owner_metadata.get("ownership_status", "unknown"),
        "previous_serp_alignment": owner_metadata.get("serp_alignment_status", "unknown"),
        "passage_id": best.passage_id,
        "heading_path": best.heading_path,
        "h2": best.h2,
        "h3": best.h3,
        "passage_token_count": best.token_count,
        "bm25_score": round(lexical[best_index], 4),
        "semantic_score": round(semantic[best_index], 4),
        "reranker_score": round(reranker_score, 4),
        "reranker_mode": reranker.mode,
        "hybrid_retrieval_score": round(hybrid, 4),
        **signals,
        "passage_readiness_score": round(clamp(0.68 * hybrid + 0.32 * signals["extractability_score"]), 4),
        "freshness_status": freshness_status,
        "age_days": age_days if age_days is not None else "",
        "freshness_action": freshness_action,
        "file_path": page.file_path,
    }
    status, fix = recommendation(row)
    row["status"] = status
    row["recommended_fix"] = fix
    return row


def markdown_table(rows: list[dict[str, Any]], columns: list[str], limit: int = 40) -> str:
    if not rows:
        return "_No rows._"
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join("---" for _ in columns) + " |"]
    for row in rows[:limit]:
        values = [str(row.get(column, "")).replace("|", "\\|").replace("\n", " ") for column in columns]
        lines.append("| " + " | ".join(values) + " |")
    return "\n".join(lines)


def write_outputs(
    output_dir: Path,
    report_date: str,
    args: argparse.Namespace,
    rows: list[dict[str, Any]],
    reranker: CrossEncoderScorer,
    owner_map: dict[str, str],
) -> dict[str, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / f"seo-passage-retrieval-audit-{report_date}.md"
    scores_path = output_dir / f"seo-passage-retrieval-scores-{report_date}.csv"
    evidence_path = output_dir / f"seo-passage-retrieval-evidence-{report_date}.json"
    pd.DataFrame(rows).to_csv(scores_path, index=False)
    evidence = {
        "schema_version": SCHEMA_VERSION,
        "semantic_mode": os.getenv("SEO_GRAPH_SEMANTIC_MODE", "embeddings"),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "configuration": {
            "window_tokens": args.window_tokens,
            "overlap_tokens": args.overlap_tokens,
            "fanouts_per_query": args.fanouts_per_query,
            "candidate_limit": args.candidate_limit,
            "reranker_mode": reranker.mode,
            "reranker_model": reranker.model_name if reranker.model is not None else None,
            "reranker_error": reranker.error or None,
            "diagnostic_only": True,
        },
        "owners": owner_map,
        "rows": rows,
    }
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    primary = [row for row in rows if row["scope"] == "primary"]
    actionable = [row for row in rows if row["fanout_quality"] != "low"]
    validate_only = [row for row in rows if row["fanout_quality"] == "low"]
    gaps = sorted(
        [row for row in actionable if row["status"] != "strong_passage"],
        key=lambda row: (row["passage_readiness_score"], row["scope"] != "primary"),
    )
    status_counts = Counter(row["status"] for row in rows)
    strong_count = sum(row["status"] == "strong_passage" for row in actionable)
    report = f"""# Site passage retrieval and answerability audit

Date: {report_date}

## Executive summary

- Primary queries audited: {len(primary)}
- Primary plus fan-out query-passages audited: {len(rows)}
- Actionable primary/fan-out queries after quality gating: {len(actionable)}
- Strong actionable passages: {strong_count}/{len(actionable)}
- Missing or weak actionable passages: {len(actionable) - strong_count}/{len(actionable)}
- Fan-out phrases to validate or ignore: {len(validate_only)}
- Reranker mode: `{reranker.mode}`
- Diagnostic analysis window: {args.window_tokens} approximate tokens with {args.overlap_tokens} overlap
- These windows are evaluation units only. They are not a Google Search chunk-size recommendation or a writing template.

## Method and limits

The audit approximates a hybrid retrieval pipeline:

1. BM25-style lexical retrieval.
2. Sentence-embedding semantic similarity.
3. Cross-encoder reranking when enabled; otherwise an explicitly labeled heuristic proxy.
4. Extractability checks for contextual headings, a direct opening answer, definitions or contrasts, examples, structured formats, and citations.
5. Query-sensitive freshness review kept separate from relevance.

This does not reproduce Google Search. Google explicitly advises site owners to prioritize useful, non-commodity content and says artificial content chunking is not a special optimization requirement. See [Google's generative AI Search guidance]({OFFICIAL_SEARCH_GUIDE}) and its [ranking systems guide]({OFFICIAL_RANKING_GUIDE}). The architecture was inspired by, but is not equated with, Google Cloud [Agent Search retrieval and ranking]({AGENT_SEARCH_RANKING_GUIDE}) and [document chunking]({AGENT_SEARCH_CHUNKING_GUIDE}).

## Primary-query readiness

{markdown_table(primary, ['query', 'owner_url', 'ownership_status', 'heading_path', 'bm25_score', 'semantic_score', 'reranker_score', 'extractability_score', 'passage_readiness_score', 'status'], limit=30)}

## Priority passage gaps

{markdown_table(gaps, ['primary_query', 'query', 'scope', 'owner_url', 'heading_path', 'passage_readiness_score', 'status', 'recommended_fix'], limit=50)}

## Fan-outs to validate or ignore

These phrases recur in snippets but do not align closely enough with the primary intent to justify edits without GSC, keyword, or live-SERP validation.

{markdown_table(validate_only, ['primary_query', 'query', 'owner_url', 'fanout_quality', 'status', 'recommended_fix'], limit=40)}

## Status distribution

{markdown_table([{'status': key, 'count': value} for key, value in status_counts.most_common()], ['status', 'count'])}

## Interpretation

- `missing_retrievable_passage`: the assigned owner does not expose a strong section for the intent.
- `semantic_match_weak_answer`: the topic is present, but the extractable answer is weak or buried.
- `lexical_gap`: the passage is conceptually relevant but does not use the reader's natural wording clearly enough.
- `context_gap`: the passage depends too much on previous sections.
- `answer_buried`: the right section exists, but its direct answer arrives too late.
- `validate_or_ignore_fanout`: do not manufacture a section until independent demand evidence confirms the phrase is a real intent.
- `strong_passage`: preserve the human-first structure and add only genuinely distinctive evidence or practice value.

## Artifacts

- `{scores_path.name}`
- `{evidence_path.name}`
"""
    report_path.write_text(report, encoding="utf-8")
    return {"report": report_path, "scores": scores_path, "evidence": evidence_path}


def main() -> int:
    args = parse_args()
    validate_args(args)
    repo_root = (args.repo_root or SCRIPT_REPO_ROOT).resolve()
    build.configure_workspace(repo_root, args.config)
    output_dir = (args.output_dir or (repo_root / "research")).resolve()
    report_date = args.report_date or date.today().isoformat()
    report_day = date.fromisoformat(report_date)

    authority_queries, authority_owners, authority_metadata = load_authority_owners(args.authority_scores)
    queries = list(dict.fromkeys([*args.query, *authority_queries]))
    if not queries:
        raise SystemExit("Provide --query or --authority-scores with queries and owners.")
    owners = {**authority_owners, **explicit_owner_map(args.owner)}
    fanouts = load_fanouts(args.consensus_terms, args.fanouts_per_query)

    dataset = build.build_dataset(repo_root)
    pages_by_url = {page.url_path: page for page in dataset["pages"]}
    for query in queries:
        key = normalize_text(query)
        if key in owners:
            continue
        page, _, _, _, _, _ = authority.choose_owner(query, dataset["pages"], dataset["semantic_weights"])
        owners[key] = page.url_path

    reranker = CrossEncoderScorer(args.cross_encoder_model, args.enable_cross_encoder)
    semantic_scorer = build.get_semantic_scorer()
    passage_cache: dict[str, list[Passage]] = {}
    metadata_cache: dict[str, dict[str, Any]] = {}
    rows: list[dict[str, Any]] = []
    for primary_query in queries:
        key = normalize_text(primary_query)
        owner_url = owners.get(key, "")
        page = pages_by_url.get(owner_url)
        if page is None:
            raise SystemExit(f"Canonical owner {owner_url!r} for {primary_query!r} was not found in the content graph.")
        if owner_url not in passage_cache:
            passage_cache[owner_url] = parse_passages(repo_root, page, args.window_tokens, args.overlap_tokens)
            metadata_cache[owner_url] = build.load_content_with_frontmatter(repo_root / page.file_path)[0]
        passages = passage_cache[owner_url]
        if not passages:
            raise SystemExit(f"No auditable passages were parsed from {page.file_path}.")
        modified = parse_modified_date(metadata_cache[owner_url])
        query_set = [(primary_query, "primary"), *((term, "fanout") for term in fanouts.get(key, []))]
        for query, scope in query_set:
            rows.append(evaluate_query(
                query=query,
                primary_query=primary_query,
                scope=scope,
                page=page,
                passages=passages,
                semantic_scorer=semantic_scorer,
                reranker=reranker,
                candidate_limit=args.candidate_limit,
                modified=modified,
                report_date=report_day,
                owner_metadata=authority_metadata.get(key, {}),
            ))

    rows.sort(key=lambda row: (row["primary_query"], row["scope"] != "primary", row["passage_readiness_score"]))
    outputs = write_outputs(output_dir, report_date, args, rows, reranker, owners)
    print(json.dumps({
        "schema_version": SCHEMA_VERSION,
        "query_passage_count": len(rows),
        "primary_query_count": sum(row["scope"] == "primary" for row in rows),
        "reranker_mode": reranker.mode,
        "reranker_error": reranker.error or None,
        "outputs": {key: str(value) for key, value in outputs.items()},
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
