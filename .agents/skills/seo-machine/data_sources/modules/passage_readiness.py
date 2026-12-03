"""Local passage answerability heuristics; these do not emulate search engines."""
import re
from typing import Dict, List, Tuple

def _words(text: str) -> List[str]:
    return re.findall(r"[a-z0-9']+", text.lower())

def _clean_markdown(text: str) -> str:
    text = re.sub(r"```[\s\S]*?```", " ", text)
    text = re.sub(r"`[^`]*`", " ", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^>\s?", "", text, flags=re.MULTILINE)
    text = re.sub(r"\|", " ", text)
    return re.sub(r"\s+", " ", text).strip()

def _passage_readiness(body: str, primary_keyword: str) -> Dict[str, object]:
    """Lightweight publishing check; full hybrid scoring lives in seo-graph."""
    sections: List[Tuple[str, str, str]] = []
    h2 = ""
    h3 = ""
    buffer: List[str] = []

    def flush() -> None:
        plain = _clean_markdown("\n".join(buffer))
        if plain:
            sections.append((h2, h3, plain))
        buffer.clear()

    for line in body.splitlines():
        match = re.match(r"^(#{2,3})\s+(.+?)\s*$", line)
        if match:
            flush()
            heading = re.sub(r"[*_`]", "", match.group(2)).strip()
            if len(match.group(1)) == 2:
                h2, h3 = heading, ""
            else:
                h3 = heading
            continue
        buffer.append(line)
    flush()

    keyword_tokens = {token for token in _words(primary_keyword) if len(token) > 2}
    candidates: List[Dict[str, object]] = []
    for section_h2, section_h3, text in sections:
        heading = section_h3 or section_h2
        heading_tokens = set(_words(f"{section_h2} {section_h3}"))
        opening_words = _words(text)[:90]
        opening = " " + " ".join(opening_words) + " "
        heading_coverage = len(keyword_tokens & heading_tokens) / max(1, len(keyword_tokens))
        opening_coverage = len(keyword_tokens & set(opening_words)) / max(1, len(keyword_tokens))
        heading_intent = "?" in heading or heading_coverage >= 0.5
        answer_cue = bool(re.search(r"\b(is|are|means|refers to|works by|because|helps|involves|requires)\b", opening))
        direct_answer = 35 <= len(opening_words) <= 90 and answer_cue
        self_contained = heading_coverage >= 0.5 or opening_coverage >= 0.5
        contrast = bool(re.search(r"\b(unlike|instead|whereas|versus|compared|but|not)\b", opening))
        example = bool(re.search(r"\b(for example|such as|for instance|example)\b", opening))
        score = (
            0.24 * float(heading_intent)
            + 0.34 * float(direct_answer)
            + 0.26 * float(self_contained)
            + 0.08 * float(contrast)
            + 0.08 * float(example)
        )
        candidates.append({
            "heading": " > ".join(item for item in (section_h2, section_h3) if item),
            "score": round(score, 2),
            "direct_answer": direct_answer,
            "self_contained": self_contained,
            "heading_intent": heading_intent,
            "preview": " ".join(opening_words),
        })
    best = max(candidates, key=lambda item: float(item["score"]), default={
        "heading": "",
        "score": 0.0,
        "direct_answer": False,
        "self_contained": False,
        "heading_intent": False,
        "preview": "",
    })
    return {
        "section_count": len(sections),
        "strong": bool(best["score"] >= 0.68 and best["direct_answer"] and best["self_contained"]),
        **best,
    }
