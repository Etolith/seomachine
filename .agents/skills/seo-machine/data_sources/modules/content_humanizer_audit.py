"""
Humanizer audit utilities for markdown, MDX, and JSX/TSX content.

This module provides a deterministic audit layer that complements the
content scrubber by flagging likely AI-writing traces and reporting
readability, structure, and SEO-oriented checks.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from html import unescape
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple


HIDDEN_CHARS = ["\u200B", "\uFEFF", "\u200C", "\u2060", "\u00AD", "\u202F"]
MARKDOWN_SUFFIXES = {".md", ".mdx", ".markdown"}
CODE_SUFFIXES = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"}
SUPPORTED_SUFFIXES = MARKDOWN_SUFFIXES | CODE_SUFFIXES


@dataclass(frozen=True)
class PatternRule:
    name: str
    pattern: re.Pattern[str]
    weight: float
    confidence: str


PATTERN_RULES: Sequence[PatternRule] = (
    PatternRule(
        "ai_vocab",
        re.compile(
            r"\b(additionally|crucial|delve|interplay|intricate|underscore|"
            r"tapestry|testament|elevate|enhance|vital|"
            r"furthermore|moreover)\b",
            re.IGNORECASE,
        ),
        weight=4.0,
        confidence="high",
    ),
    PatternRule(
        "ai_fingerprint_vocab",
        re.compile(
            r"\b(actionable|insightful|comprehensive|meticulous|illuminate|"
            r"elucidate|resonate|interplay|pivotal|paramount)\b",
            re.IGNORECASE,
        ),
        weight=2.0,
        confidence="medium",
    ),
    PatternRule(
        "promo_language",
        re.compile(
            r"\b(vibrant|renowned|stunning|must-visit|groundbreaking|"
            r"transformative|revolutionary)\b",
            re.IGNORECASE,
        ),
        weight=3.0,
        confidence="high",
    ),
    PatternRule(
        "vague_attribution",
        re.compile(r"\b(experts say|observers note|industry reports)\b", re.IGNORECASE),
        weight=6.0,
        confidence="high",
    ),
    PatternRule(
        "not_just_but",
        re.compile(r"\bnot\s+just\b.{0,90}\bbut\b", re.IGNORECASE),
        weight=4.0,
        confidence="high",
    ),
    PatternRule(
        "not_only_but_also",
        re.compile(r"\bnot\s+only\b.{0,120}\bbut\s+also\b", re.IGNORECASE),
        weight=4.0,
        confidence="high",
    ),
    PatternRule(
        "transition_signposting",
        re.compile(
            r"\b(furthermore|moreover|on the other hand|that being said|"
            r"to put it simply|from a broader perspective|a key takeaway is)\b",
            re.IGNORECASE,
        ),
        weight=3.0,
        confidence="high",
    ),
    PatternRule(
        "transition_note_phrase",
        re.compile(
            r"\b(it is important to note that|it's important to note that|"
            r"it is worth noting that|important to note)\b",
            re.IGNORECASE,
        ),
        weight=3.0,
        confidence="high",
    ),
    PatternRule(
        "ai_phrase_fingerprints",
        re.compile(
            r"\b(in today'?s fast-paced world|navigating the landscape of|"
            r"a testament to|at its core)\b",
            re.IGNORECASE,
        ),
        weight=5.0,
        confidence="high",
    ),
    PatternRule(
        "balanced_perspective",
        re.compile(
            r"\bwhile\b.{0,100}\b(offers?|provides?)\b.{0,100},\s*"
            r"\b(offers?|provides?)\b.{0,120}\b(advantages?|benefits?)\b",
            re.IGNORECASE,
        ),
        weight=4.0,
        confidence="high",
    ),
    PatternRule(
        "nuance_hedge",
        re.compile(r"\b(complex|multifaceted|it depends|nuanced)\b", re.IGNORECASE),
        weight=1.5,
        confidence="medium",
    ),
    PatternRule(
        "filler_phrase",
        re.compile(r"\b(in order to|at this point in time|the ability to)\b", re.IGNORECASE),
        weight=3.0,
        confidence="high",
    ),
    PatternRule(
        "future_hype",
        re.compile(r"\b(the future looks bright|exciting times ahead)\b", re.IGNORECASE),
        weight=4.0,
        confidence="high",
    ),
    PatternRule(
        "copula_avoidance",
        re.compile(r"\b(serves as|stands as|boasts)\b", re.IGNORECASE),
        weight=2.0,
        confidence="medium",
    ),
    PatternRule(
        "from_to_range",
        re.compile(r"\bfrom\s+[^\n]{0,40}\s+to\s+[^\n]{0,40}\b", re.IGNORECASE),
        weight=1.0,
        confidence="low",
    ),
    PatternRule(
        "inline_bold_bullet",
        re.compile(r"^\s*[-*]\s+\*\*[^*]+:\*\*", re.MULTILINE),
        weight=2.0,
        confidence="medium",
    ),
    PatternRule(
        "curly_quotes",
        re.compile(r"[“”‘’]"),
        weight=0.5,
        confidence="low",
    ),
)


SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
WORD_RE = re.compile(r"\b[\w']+\b")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)
CTA_RE = re.compile(
    r"(<BlogCTA\b|free trial|try free|start free|get started|join now|"
    r"book (a|your) (call|demo)|7[- ]day free)",
    re.IGNORECASE,
)
MINI_STORY_RE = re.compile(
    r"\b(for example|for instance|imagine|suppose|one reader|a student named|"
    r"when you)\b",
    re.IGNORECASE,
)
OUTCOME_RE = re.compile(
    r"\b(so|then|after|finally|as a result|ended up|improved|managed)\b",
    re.IGNORECASE,
)
MONTH_RE = re.compile(
    r"\b(january|february|march|april|may|june|july|august|"
    r"september|october|november|december)\b",
    re.IGNORECASE,
)
YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")
DIGIT_RE = re.compile(r"\b\d+(?:[.,]\d+)?\b")
FIRST_PERSON_RE = re.compile(r"\b(i|we|my|our)\b", re.IGNORECASE)
YOU_PRONOUN_RE = re.compile(r"\b(you|your|yours)\b", re.IGNORECASE)
CHATBOT_FILLER_RE = re.compile(
    r"\b(i hope this helps|would you like me to|certainly!|great question!)\b",
    re.IGNORECASE,
)
INTRO_CUE_RE = re.compile(
    r"\b(in this (article|guide|post)|this (article|guide|post) (covers|explores|"
    r"breaks down|walks through)|we('ll| will) (cover|explore|walk through)|"
    r"let'?s delve)\b",
    re.IGNORECASE,
)
CONCLUSION_CUE_RE = re.compile(
    r"^\s*(in summary|overall|ultimately|in conclusion)\b",
    re.IGNORECASE,
)
LIST_LINE_RE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+")
JSX_TEXT_RE = re.compile(r">([^<>{}]+)<", re.DOTALL)
STRING_LITERAL_RE = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.DOTALL)
CONTENT_ATTR_RE = re.compile(
    r"\b(?:title|description|alt|aria-label|placeholder)\s*=\s*"
    r"(\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')",
    re.IGNORECASE,
)
CONTENT_FIELD_RE = re.compile(
    r"\b(?:title|description|name|jobTitle|headline|summary)\s*:\s*"
    r"(\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')",
    re.IGNORECASE,
)

STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "then", "else", "when", "while",
    "of", "to", "in", "on", "for", "from", "with", "without", "at", "by", "as",
    "it", "its", "is", "are", "was", "were", "be", "been", "being", "that", "this",
    "these", "those", "there", "their", "them", "they", "he", "she", "his", "her",
    "hers", "him", "you", "your", "yours", "we", "our", "ours", "i", "me", "my",
    "mine", "do", "does", "did", "done", "can", "could", "should", "would", "may",
    "might", "must", "will", "not", "no", "yes", "so", "than", "too", "very", "just",
    "about", "into", "over", "under", "through", "up", "down", "out", "off", "across",
    "after", "before", "again", "further", "once", "all", "any", "both", "each", "few",
    "more", "most", "other", "some", "such", "only", "own", "same", "s", "t", "don",
    "now", "also", "because", "what", "which", "who", "whom", "where", "why", "how",
}


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def _split_frontmatter(content: str) -> Tuple[str, str]:
    if not content.startswith("---\n"):
        return "", content

    end_idx = content.find("\n---\n", 4)
    if end_idx == -1:
        return "", content

    frontmatter = content[4:end_idx]
    body = content[end_idx + 5 :]
    return frontmatter, body


def _detect_source_type(file_path: Optional[str]) -> str:
    if not file_path:
        return "plain"

    suffix = Path(file_path).suffix.lower()
    if suffix in MARKDOWN_SUFFIXES:
        return "markdown"
    if suffix in CODE_SUFFIXES:
        return "code"
    return "plain"


def _decode_string_literal(literal: str) -> str:
    if len(literal) < 2:
        return literal

    text = literal[1:-1]
    text = text.replace("\\n", " ").replace("\\t", " ")
    text = text.replace('\\"', '"').replace("\\'", "'")
    return unescape(text)


def _is_human_text(segment: str) -> bool:
    cleaned = segment.strip()
    if not cleaned:
        return False

    words = WORD_RE.findall(cleaned)
    if len(words) < 2:
        return False

    alpha_chars = sum(1 for char in cleaned if char.isalpha())
    if alpha_chars < 4:
        return False
    if alpha_chars / max(1, len(cleaned)) < 0.45:
        return False

    lowered = cleaned.lower()
    if lowered.startswith("http://") or lowered.startswith("https://"):
        return False
    if lowered.startswith("/") and " " not in lowered:
        return False
    if "className=" in cleaned:
        return False

    # Filter likely utility-token strings (Tailwind, ids, and key/value symbols).
    utility_tokens = sum(
        1 for token in cleaned.split() if any(marker in token for marker in (":", "/", "[", "]"))
    )
    if utility_tokens >= 3 and not any(char in cleaned for char in ".!?,;"):
        return False

    return True


def _extract_code_copy(content: str) -> str:
    segments: List[str] = []

    for match in JSX_TEXT_RE.finditer(content):
        value = unescape(re.sub(r"\s+", " ", match.group(1))).strip()
        if _is_human_text(value):
            segments.append(value)

    for pattern in (CONTENT_ATTR_RE, CONTENT_FIELD_RE):
        for match in pattern.finditer(content):
            literal = match.group(1)
            value = re.sub(r"\s+", " ", _decode_string_literal(literal)).strip()
            if _is_human_text(value):
                segments.append(value)

    # Fallback for files where copy appears only in plain string literals.
    if not segments:
        for match in STRING_LITERAL_RE.finditer(content):
            value = re.sub(r"\s+", " ", _decode_string_literal(match.group(0))).strip()
            if _is_human_text(value):
                segments.append(value)

    seen = set()
    deduped: List[str] = []
    for item in segments:
        key = item.lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return "\n".join(deduped)


def _line_text_at(content: str, char_index: int) -> Tuple[int, str]:
    line_no = content.count("\n", 0, char_index) + 1
    lines = content.splitlines()
    text = lines[line_no - 1].strip() if line_no - 1 < len(lines) else ""
    if len(text) > 160:
        text = text[:157] + "..."
    return line_no, text


def _count_hidden_unicode(content: str) -> Dict[str, int]:
    watermark_count = sum(content.count(char) for char in HIDDEN_CHARS)
    format_control_count = 0
    for char in content:
        if unicodedata.category(char) == "Cf":
            format_control_count += 1
    return {
        "watermark_chars": watermark_count,
        "format_control_chars": format_control_count,
    }


def _sentence_stats(content: str) -> Dict[str, float]:
    raw_sentences = SENTENCE_SPLIT_RE.split(content)
    sentences = [s.strip() for s in raw_sentences if len(WORD_RE.findall(s)) >= 4]
    if not sentences:
        return {
            "sentence_count": 0,
            "avg_sentence_words": 0.0,
            "sentence_length_stddev": 0.0,
            "sentence_length_cv": 0.0,
            "uniform_rhythm_flag": 0,
            "low_burstiness_flag": 0,
            "declarative_ratio": 0.0,
            "fragment_sentence_count": 0.0,
        }

    lengths = [len(WORD_RE.findall(sentence)) for sentence in sentences]
    avg_length = sum(lengths) / len(lengths)
    variance = sum((length - avg_length) ** 2 for length in lengths) / len(lengths)
    stddev = math.sqrt(variance)
    cv = (stddev / avg_length) if avg_length else 0.0
    uniform = 1 if len(lengths) >= 12 and stddev < 7.0 else 0
    low_burstiness = 1 if len(lengths) >= 10 and cv < 0.45 else 0
    declarative = sum(1 for sentence in sentences if sentence.rstrip().endswith("."))
    declarative_ratio = declarative / len(sentences) if sentences else 0.0
    fragments = sum(1 for length in lengths if length <= 4)
    return {
        "sentence_count": float(len(sentences)),
        "avg_sentence_words": round(avg_length, 2),
        "sentence_length_stddev": round(stddev, 2),
        "sentence_length_cv": round(cv, 3),
        "uniform_rhythm_flag": uniform,
        "low_burstiness_flag": low_burstiness,
        "declarative_ratio": round(declarative_ratio, 3),
        "fragment_sentence_count": float(fragments),
    }


def _sandwich_structure_signals(body: str) -> Dict[str, object]:
    paragraphs = [para.strip() for para in re.split(r"\n\s*\n", body) if para.strip()]
    lines = [line for line in body.splitlines() if line.strip()]
    if not paragraphs:
        return {
            "intro_cue": 0,
            "conclusion_cue": 0,
            "list_line_count": 0,
            "list_line_ratio": 0.0,
            "list_heavy": 0,
            "sandwich_flag": 0,
        }

    intro_window = "\n".join(paragraphs[:2])
    outro_window = paragraphs[-1]
    list_line_count = sum(1 for line in lines if LIST_LINE_RE.match(line))
    list_ratio = list_line_count / max(1, len(lines))
    list_heavy = 1 if list_line_count >= 4 and list_ratio >= 0.12 else 0
    intro_cue = 1 if INTRO_CUE_RE.search(intro_window) else 0
    conclusion_cue = 1 if CONCLUSION_CUE_RE.search(outro_window) else 0

    return {
        "intro_cue": intro_cue,
        "conclusion_cue": conclusion_cue,
        "list_line_count": list_line_count,
        "list_line_ratio": round(list_ratio, 3),
        "list_heavy": list_heavy,
        "sandwich_flag": 1 if intro_cue and conclusion_cue and list_heavy else 0,
    }


def _lexical_density(body: str) -> Dict[str, object]:
    tokens = [token.lower() for token in WORD_RE.findall(body)]
    alpha_tokens = [token for token in tokens if token.isalpha()]
    if not alpha_tokens:
        return {"value": 0.0, "high_flag": 0}

    content_words = [token for token in alpha_tokens if token not in STOPWORDS]
    density = len(content_words) / len(alpha_tokens)
    # Threshold tuned for long-form written content to reduce false positives.
    return {"value": round(density, 3), "high_flag": 1 if density >= 0.74 else 0}


def _pronoun_profile(body: str) -> Dict[str, object]:
    first_person_count = len(FIRST_PERSON_RE.findall(body))
    you_count = len(YOU_PRONOUN_RE.findall(body))
    support_bias_flag = 1 if (you_count + first_person_count) >= 8 and you_count > first_person_count else 0
    return {
        "first_person_count": first_person_count,
        "you_pronoun_count": you_count,
        "support_bias_flag": support_bias_flag,
    }


def _count_syllables(word: str) -> int:
    token = re.sub(r"[^a-z]", "", word.lower())
    if not token:
        return 0

    units = "aeiouy"
    count = 0
    prev_was_unit = False
    for char in token:
        is_unit = char in units
        if is_unit and not prev_was_unit:
            count += 1
        prev_was_unit = is_unit

    if token.endswith("e") and count > 1:
        count -= 1
    if token.endswith("le") and len(token) > 2 and token[-3] not in units:
        count += 1
    return max(1, count)


def _readability_metrics(content: str) -> Dict[str, float]:
    words = WORD_RE.findall(content)
    word_count = len(words)
    sentence_count = len([s for s in SENTENCE_SPLIT_RE.split(content) if WORD_RE.search(s)])

    if word_count == 0 or sentence_count == 0:
        return {"flesch_reading_ease": 0.0, "gunning_fog": 0.0}

    syllable_count = sum(_count_syllables(word) for word in words)
    complex_words = sum(1 for word in words if _count_syllables(word) >= 3)

    flesch = 206.835 - 1.015 * (word_count / sentence_count) - 84.6 * (syllable_count / word_count)
    fog = 0.4 * ((word_count / sentence_count) + 100 * (complex_words / word_count))

    return {
        "flesch_reading_ease": round(flesch, 2),
        "gunning_fog": round(fog, 2),
    }


def _pattern_hits(content: str) -> Dict[str, Dict[str, object]]:
    hits: Dict[str, Dict[str, object]] = {}
    for rule in PATTERN_RULES:
        matches = list(rule.pattern.finditer(content))
        if not matches:
            continue

        samples = []
        for match in matches[:3]:
            line_no, line_text = _line_text_at(content, match.start())
            samples.append({"line": line_no, "text": line_text})

        hits[rule.name] = {
            "count": len(matches),
            "confidence": rule.confidence,
            "samples": samples,
        }
    return hits


def _heading_checks(content: str) -> Dict[str, object]:
    headings = []
    for match in HEADING_RE.finditer(content):
        level = len(match.group(1))
        text = match.group(2).strip()
        headings.append({"level": level, "text": text})

    jumps: List[Dict[str, int]] = []
    for idx in range(1, len(headings)):
        prev_level = headings[idx - 1]["level"]
        curr_level = headings[idx]["level"]
        if curr_level > prev_level + 1:
            jumps.append(
                {
                    "from_level": prev_level,
                    "to_level": curr_level,
                    "heading_index": idx + 1,
                }
            )

    return {
        "heading_count": len(headings),
        "heading_jumps": jumps,
        "h1_count": sum(1 for heading in headings if heading["level"] == 1),
    }


def _cta_distribution(body: str) -> Dict[str, int]:
    matches = list(CTA_RE.finditer(body))
    if not matches:
        return {"total": 0, "intro": 0, "body": 0, "outro": 0}

    total_words = max(1, len(WORD_RE.findall(body)))
    intro_limit = int(total_words * 0.2)
    outro_start = int(total_words * 0.8)

    intro = 0
    middle = 0
    outro = 0
    for match in matches:
        word_position = len(WORD_RE.findall(body[: match.start()]))
        if word_position <= intro_limit:
            intro += 1
        elif word_position >= outro_start:
            outro += 1
        else:
            middle += 1

    return {"total": len(matches), "intro": intro, "body": middle, "outro": outro}


def _mini_story_estimate(body: str) -> int:
    paragraphs = [para.strip() for para in re.split(r"\n\s*\n", body) if para.strip()]
    story_count = 0
    for para in paragraphs:
        if not MINI_STORY_RE.search(para):
            continue
        if OUTCOME_RE.search(para):
            story_count += 1
    return story_count


def _keyword_check(body: str, target_keywords: Optional[Sequence[str]]) -> Dict[str, object]:
    if not target_keywords:
        return {"keywords": [], "coverage_pct": None, "missing": []}

    missing = []
    present = []
    lowered_body = body.lower()
    for keyword in target_keywords:
        normalized = keyword.strip().lower()
        if not normalized:
            continue
        if normalized in lowered_body:
            present.append(keyword)
        else:
            missing.append(keyword)

    coverage = 100.0
    total = len(present) + len(missing)
    if total > 0:
        coverage = round((len(present) / total) * 100, 2)

    return {"keywords": list(target_keywords), "coverage_pct": coverage, "missing": missing}


def _extract_frontmatter_fields(frontmatter: str) -> Dict[str, bool]:
    fields = {
        "title": False,
        "description": False,
        "internal_links": False,
        "external_links": False,
        "word_count": False,
    }
    if not frontmatter:
        return fields

    for line in frontmatter.splitlines():
        for key in fields:
            if re.match(rf"^\s*{re.escape(key)}\s*:", line):
                fields[key] = True
    return fields


def _score_humanity(
    pattern_hits: Dict[str, Dict[str, object]],
    emdash_per_1k: float,
    uniform_rhythm_flag: int,
    low_burstiness_flag: int,
    declarative_ratio: float,
    fragment_sentence_count: float,
    sandwich_flag: int,
    lexical_density_high_flag: int,
    support_bias_flag: int,
    chatbot_filler_count: int,
    first_person_count: int,
) -> float:
    score = 100.0
    for rule in PATTERN_RULES:
        hit_count = pattern_hits.get(rule.name, {}).get("count", 0)
        score -= hit_count * rule.weight

    if emdash_per_1k > 1.0:
        score -= (emdash_per_1k - 1.0) * 10.0
    if uniform_rhythm_flag:
        score -= 8.0
    if low_burstiness_flag:
        score -= 6.0
    if declarative_ratio >= 0.92 and fragment_sentence_count <= 1:
        score -= 4.0
    if sandwich_flag:
        score -= 7.0
    if lexical_density_high_flag:
        score -= 4.0
    if support_bias_flag:
        score -= 2.0
    score -= chatbot_filler_count * 8.0
    if first_person_count > 0:
        score += 2.0
    return round(_clamp(score), 2)


def _score_specificity(body: str, pattern_hits: Dict[str, Dict[str, object]], mini_stories: int) -> float:
    number_hits = len(DIGIT_RE.findall(body))
    month_hits = len(MONTH_RE.findall(body))
    year_hits = len(YEAR_RE.findall(body))
    example_hits = len(MINI_STORY_RE.findall(body))

    score = 45.0
    score += min(20.0, number_hits * 0.8)
    score += min(12.0, (month_hits + year_hits) * 2.0)
    score += min(18.0, example_hits * 3.0)
    score += min(12.0, mini_stories * 4.0)

    score -= pattern_hits.get("vague_attribution", {}).get("count", 0) * 7.0
    score -= pattern_hits.get("promo_language", {}).get("count", 0) * 3.0
    return round(_clamp(score), 2)


def _score_structure(
    heading_jumps: int,
    cta: Dict[str, int],
    is_blog_like: bool,
    sandwich_signals: Dict[str, object],
) -> float:
    score = 100.0
    score -= min(35.0, heading_jumps * 8.0)
    if int(sandwich_signals["sandwich_flag"]):
        score -= 10.0
    if int(sandwich_signals["list_heavy"]):
        score -= 4.0
    if int(sandwich_signals["intro_cue"]) and int(sandwich_signals["conclusion_cue"]):
        score -= 4.0

    if is_blog_like:
        if cta["intro"] < 1:
            score -= 10.0
        if cta["body"] < 2:
            score -= 10.0
        if cta["total"] < 3:
            score -= 8.0
    return round(_clamp(score), 2)


def _score_seo(
    frontmatter_fields: Dict[str, bool],
    keyword_coverage: Optional[float],
    heading_h1_count: int,
    source_type: str,
) -> float:
    if source_type == "code":
        score = 100.0
        if keyword_coverage is not None:
            score -= (100.0 - keyword_coverage) * 0.2
        return round(_clamp(score), 2)

    score = 100.0
    if not frontmatter_fields["title"]:
        score -= 20.0
    if not frontmatter_fields["description"]:
        score -= 20.0
    if heading_h1_count > 1:
        score -= 10.0
    if keyword_coverage is not None:
        score -= (100.0 - keyword_coverage) * 0.3
    return round(_clamp(score), 2)


def _score_readability(flesch: float, fog: float) -> float:
    score = 100.0
    if flesch > 0:
        score -= abs(flesch - 60.0) * 1.1
    else:
        score -= 100.0
    if fog > 0:
        score -= abs(fog - 11.0) * 3.0
    return round(_clamp(score), 2)


def _risk_level(
    overall_score: float,
    high_confidence_hits: int,
    emdash_per_1k: float,
    sandwich_flag: int,
    low_burstiness_flag: int,
    lexical_density_high_flag: int,
) -> str:
    if (
        overall_score < 65
        or high_confidence_hits >= 3
        or emdash_per_1k >= 2.5
        or sandwich_flag
    ):
        return "high"
    if (
        overall_score < 80
        or high_confidence_hits >= 2
        or emdash_per_1k >= 1.0
        or low_burstiness_flag
        or lexical_density_high_flag
    ):
        return "medium"
    return "low"


def analyze_content(
    content: str,
    *,
    file_path: Optional[str] = None,
    target_keywords: Optional[Sequence[str]] = None,
) -> Dict[str, object]:
    source_type = _detect_source_type(file_path)
    if source_type == "markdown":
        frontmatter, body = _split_frontmatter(content)
    elif source_type == "code":
        frontmatter = ""
        body = _extract_code_copy(content)
    else:
        frontmatter = ""
        body = content

    pattern_corpus = body if source_type == "code" else content
    word_count = len(WORD_RE.findall(body))

    hidden_unicode = _count_hidden_unicode(content)
    sentence_stats = _sentence_stats(body)
    readability = _readability_metrics(body)
    pattern_hits = _pattern_hits(pattern_corpus)
    heading_info = _heading_checks(body)
    cta_distribution = _cta_distribution(body)
    mini_story_count = _mini_story_estimate(body)
    keyword_check = _keyword_check(body, target_keywords)
    frontmatter_fields = _extract_frontmatter_fields(frontmatter)
    sandwich_signals = _sandwich_structure_signals(body)
    lexical_density = _lexical_density(body)
    pronoun_profile = _pronoun_profile(body)

    emdash_count = content.count("—")
    emdash_per_1k = round((emdash_count * 1000.0 / max(1, word_count)), 2)
    chatbot_filler_count = len(CHATBOT_FILLER_RE.findall(content))
    first_person_count = int(pronoun_profile["first_person_count"])

    humanity = _score_humanity(
        pattern_hits=pattern_hits,
        emdash_per_1k=emdash_per_1k,
        uniform_rhythm_flag=int(sentence_stats["uniform_rhythm_flag"]),
        low_burstiness_flag=int(sentence_stats["low_burstiness_flag"]),
        declarative_ratio=float(sentence_stats["declarative_ratio"]),
        fragment_sentence_count=float(sentence_stats["fragment_sentence_count"]),
        sandwich_flag=int(sandwich_signals["sandwich_flag"]),
        lexical_density_high_flag=int(lexical_density["high_flag"]),
        support_bias_flag=int(pronoun_profile["support_bias_flag"]),
        chatbot_filler_count=chatbot_filler_count,
        first_person_count=first_person_count,
    )
    specificity = _score_specificity(body, pattern_hits, mini_story_count)
    structure = _score_structure(
        heading_jumps=len(heading_info["heading_jumps"]),
        cta=cta_distribution,
        is_blog_like=("/blog/" in (file_path or "").replace("\\", "/")),
        sandwich_signals=sandwich_signals,
    )
    seo = _score_seo(
        frontmatter_fields=frontmatter_fields,
        keyword_coverage=keyword_check["coverage_pct"],
        heading_h1_count=heading_info["h1_count"],
        source_type=source_type,
    )
    readability_score = _score_readability(
        readability["flesch_reading_ease"],
        readability["gunning_fog"],
    )
    overall = round((humanity + specificity + structure + seo + readability_score) / 5.0, 2)

    high_confidence_hits = 0
    for rule in PATTERN_RULES:
        if rule.confidence != "high":
            continue
        high_confidence_hits += int(pattern_hits.get(rule.name, {}).get("count", 0))

    return {
        "file": file_path,
        "source_type": source_type,
        "word_count": word_count,
        "scores": {
            "overall": overall,
            "humanity": humanity,
            "specificity": specificity,
            "structure": structure,
            "seo": seo,
            "readability": readability_score,
        },
        "risk_level": _risk_level(
            overall,
            high_confidence_hits,
            emdash_per_1k,
            int(sandwich_signals["sandwich_flag"]),
            int(sentence_stats["low_burstiness_flag"]),
            int(lexical_density["high_flag"]),
        ),
        "readability_metrics": readability,
        "sentence_metrics": sentence_stats,
        "cleaning_signals": {
            "emdash_count": emdash_count,
            "emdash_per_1k_words": emdash_per_1k,
            "unicode_watermark_chars": hidden_unicode["watermark_chars"],
            "format_control_chars": hidden_unicode["format_control_chars"],
        },
        "pattern_hits": pattern_hits,
        "high_confidence_hit_count": high_confidence_hits,
        "cta_distribution": cta_distribution,
        "mini_story_count": mini_story_count,
        "keyword_check": keyword_check,
        "heading_checks": heading_info,
        "frontmatter_fields": frontmatter_fields,
        "style_signals": {
            "sandwich_structure": sandwich_signals,
            "lexical_density": lexical_density,
            "pronoun_profile": pronoun_profile,
        },
    }


def analyze_file(file_path: str, target_keywords: Optional[Sequence[str]] = None) -> Dict[str, object]:
    path = Path(file_path)
    content = path.read_text(encoding="utf-8")
    return analyze_content(content, file_path=str(path), target_keywords=target_keywords)


def _iter_files(target_path: Path, globs: Sequence[str]) -> Iterable[Path]:
    if target_path.is_file():
        if target_path.suffix.lower() in SUPPORTED_SUFFIXES:
            yield target_path
        return

    seen = set()
    for pattern in globs:
        for candidate in target_path.rglob(pattern):
            if not candidate.is_file():
                continue
            if candidate.suffix.lower() not in SUPPORTED_SUFFIXES:
                continue
            key = str(candidate.resolve())
            if key in seen:
                continue
            seen.add(key)
            yield candidate


def audit_path(
    target: str,
    *,
    globs: Optional[Sequence[str]] = None,
    target_keywords: Optional[Sequence[str]] = None,
) -> Dict[str, object]:
    target_path = Path(target)
    if not target_path.exists():
        raise FileNotFoundError(f"Target path does not exist: {target}")

    use_globs = tuple(globs or ("*.mdx", "*.md"))
    files = sorted(_iter_files(target_path, use_globs))
    results = [analyze_file(str(path), target_keywords=target_keywords) for path in files]

    rank = {"high": 0, "medium": 1, "low": 2}
    results.sort(key=lambda item: (rank[item["risk_level"]], item["scores"]["overall"]))

    totals = {
        "files_scanned": len(results),
        "risk_counts": {
            "high": sum(1 for result in results if result["risk_level"] == "high"),
            "medium": sum(1 for result in results if result["risk_level"] == "medium"),
            "low": sum(1 for result in results if result["risk_level"] == "low"),
        },
        "avg_overall_score": round(
            sum(result["scores"]["overall"] for result in results) / max(1, len(results)),
            2,
        ),
        "total_emdashes": sum(result["cleaning_signals"]["emdash_count"] for result in results),
        "total_hidden_unicode": sum(
            result["cleaning_signals"]["unicode_watermark_chars"]
            + result["cleaning_signals"]["format_control_chars"]
            for result in results
        ),
        "sandwich_flags": sum(
            int(result["style_signals"]["sandwich_structure"]["sandwich_flag"])
            for result in results
        ),
        "low_burstiness_flags": sum(
            int(result["sentence_metrics"]["low_burstiness_flag"]) for result in results
        ),
        "high_lexical_density_flags": sum(
            int(result["style_signals"]["lexical_density"]["high_flag"]) for result in results
        ),
    }

    return {"summary": totals, "results": results}


def to_json(data: Dict[str, object]) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False)
