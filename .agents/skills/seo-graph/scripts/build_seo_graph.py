#!/usr/bin/env python3
"""Build internal-link and topical SEO graphs from repo content."""

from __future__ import annotations

import argparse
import os
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from itertools import combinations

def _missing_dependency(pkg: str, import_name: str | None = None) -> None:
    dep = import_name or pkg
    raise SystemExit(
        f"Missing dependency '{dep}'. Install skill deps with: "
        f"pip install -r {Path(__file__).resolve().parents[1] / 'requirements.txt'}"
    )


try:
    import networkx as nx
except ImportError:
    _missing_dependency("networkx")

try:
    import pandas as pd
except ImportError:
    _missing_dependency("pandas")

try:
    import yaml
except ImportError:
    _missing_dependency("PyYAML", "yaml")

try:
    from bs4 import BeautifulSoup
except ImportError:
    _missing_dependency("beautifulsoup4", "bs4")

try:
    import frontmatter
except ImportError:  # pragma: no cover - exercised only when dependency is missing
    frontmatter = None

from nlp_semantics import SemanticScorer, get_spacy_nlp

# Content groups and public URL mapping belong to the customer workspace.
SITE_DOMAIN = ""
KNOWN_ROUTES: set[str] = set()
CONFIG_ROOT = None
CONTENT_GROUPS = []
TARGET_KEYWORDS_PATH = "context/target-keywords.md"
INTERNAL_LINKS_MAP_PATH = "context/internal-links-map.md"
TOPICS_QUEUE_PATH = "topics/queue.md"
TOPICS_USED_PATH = "topics/used.md"


def configure_workspace(root: Path, config_path: Path | None = None) -> None:
    global SITE_DOMAIN, KNOWN_ROUTES, CONFIG_ROOT, CONTENT_GROUPS, ENTITY_REGISTRY_PATH
    global TARGET_KEYWORDS_PATH, INTERNAL_LINKS_MAP_PATH, TOPICS_QUEUE_PATH, TOPICS_USED_PATH
    root = root.resolve()
    path = config_path or root / "seo-graph.json"
    if not path.is_absolute():
        path = root / path
    if config_path is not None and not path.is_file():
        raise FileNotFoundError(f"Missing graph configuration: {path}")
    config = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    SITE_DOMAIN = urlparse("https://" + str(config.get("site_domain", "")).removeprefix("https://").removeprefix("http://")).hostname or ""
    routes = config.get("known_routes", [])
    if not isinstance(routes, list) or any(not isinstance(value, str) or not value.startswith("/") or value.startswith("//") for value in routes):
        raise ValueError("known_routes must contain site-relative URL paths")
    KNOWN_ROUTES = {value.rstrip("/") or "/" for value in routes}
    CONTENT_GROUPS = config.get("content", [
        {"glob": "content/**/*.md*", "page_type": "blog", "strip_prefix": "content", "url_prefix": "/"},
    ])
    if not isinstance(CONTENT_GROUPS, list) or not CONTENT_GROUPS:
        raise ValueError("Graph configuration requires a nonempty content array")
    for group in CONTENT_GROUPS:
        if not isinstance(group, dict) or not group.get("glob") or not group.get("strip_prefix"):
            raise ValueError("Each content group requires glob and strip_prefix")
        if group.get("page_type", "blog") not in {"blog", "compare", "intent", "visual"}:
            raise ValueError("page_type must be blog, compare, intent or visual")
        for key in ("glob", "strip_prefix"):
            value = Path(group[key])
            if value.is_absolute() or ".." in value.parts:
                raise ValueError(f"{key} must stay within the workspace")
    for key, default in {
        "target_keywords": "context/target-keywords.md", "internal_links_map": "context/internal-links-map.md",
        "topics_queue": "topics/queue.md", "topics_used": "topics/used.md", "entity_registry": "context/entity-registry.json",
    }.items():
        value = str(config.get(key, default))
        if key == "target_keywords": TARGET_KEYWORDS_PATH = value
        elif key == "internal_links_map": INTERNAL_LINKS_MAP_PATH = value
        elif key == "topics_queue": TOPICS_QUEUE_PATH = value
        elif key == "topics_used": TOPICS_USED_PATH = value
        else: ENTITY_REGISTRY_PATH = value
    CONFIG_ROOT = root
    load_entity_registry.cache_clear()
    get_entity_kb_aliases.cache_clear()


KEYWORD_SEMANTIC_THRESHOLD = 0.44
CLUSTER_SEMANTIC_THRESHOLD = 0.42
CLUSTER_FALLBACK_THRESHOLD = 0.36
SEMANTIC_FIELD_NAMES = ("title", "description", "url_path", "body")
DEFAULT_SEMANTIC_WEIGHTS = {
    "title": 0.34,
    "description": 0.2,
    "url_path": 0.14,
    "body": 0.32,
}
DEFAULT_SEMANTIC_BODY_MAX_TOKENS = 900
DEFAULT_SEMANTIC_BODY_MAX_CHARS = 18000
ENTITY_LINK_THRESHOLD = 0.74
ENTITY_REGISTRY_PATH = "context/entity-registry.json"
NOISY_ENTITY_LABELS = {
    "CARDINAL",
    "DATE",
    "MONEY",
    "ORDINAL",
    "PERCENT",
    "QUANTITY",
    "TIME",
    "WORK_OF_ART",
}
NOISY_ENTITY_TERMS = {
    "daily",
    "tomorrow",
    "today",
    "weekly",
    "yesterday",
}
NOISY_ENTITY_CODE_RE = re.compile(r"^(?:[a-z]{0,2}\d{1,4})(?:\s+[a-z]{0,2}\d{1,4})*$", re.I)


@dataclass
class KeywordEntry:
    term: str
    volume: int | None
    source: str
    cluster: str | None = None


@dataclass
class PageRecord:
    node_id: str
    page_type: str
    file_path: str
    url_path: str
    slug: str
    title: str
    description: str
    body_text: str
    semantic_text: str
    competitor: str
    series: str
    series_order: int | None
    links: list[str]
    link_anchors: list[dict[str, str]]
    related_posts: list[str]
    matched_keywords: list[str]
    matched_clusters: list[str]
    entities: list[dict[str, Any]]


@lru_cache(maxsize=1)
def get_semantic_scorer() -> SemanticScorer:
    return SemanticScorer()


@lru_cache(maxsize=1)
def load_entity_registry() -> list[dict[str, Any]]:
    repo_root = CONFIG_ROOT or Path.cwd()
    registry_path = repo_root / ENTITY_REGISTRY_PATH
    if not registry_path.exists():
        return []  # Optional customer-authored registry; no identities are invented.
    payload = json.loads(registry_path.read_text(encoding="utf-8"))
    entries = payload.get("entities", [])
    if not isinstance(entries, list):
        raise ValueError("entity-registry.json must contain an 'entities' array")
    return entries


@lru_cache(maxsize=1)
def get_entity_kb_aliases() -> dict[str, dict[str, Any]]:
    aliases: dict[str, dict[str, Any]] = {}
    for registry_entry in load_entity_registry():
        entry = {
            **registry_entry,
            "name": registry_entry.get("canonical_name", ""),
            "same_as": " | ".join(registry_entry.get("same_as", [])),
        }
        for alias in [entry["name"], *registry_entry.get("aliases", [])]:
            alias_norm = normalize_topic(alias)
            if alias_norm:
                aliases[alias_norm] = entry
    return aliases


def normalize_semantic_weights(
    *,
    title_weight: float = DEFAULT_SEMANTIC_WEIGHTS["title"],
    description_weight: float = DEFAULT_SEMANTIC_WEIGHTS["description"],
    url_weight: float = DEFAULT_SEMANTIC_WEIGHTS["url_path"],
    body_weight: float = DEFAULT_SEMANTIC_WEIGHTS["body"],
) -> dict[str, float]:
    raw = {
        "title": max(0.0, float(title_weight)),
        "description": max(0.0, float(description_weight)),
        "url_path": max(0.0, float(url_weight)),
        "body": max(0.0, float(body_weight)),
    }
    total = sum(raw.values())
    if total <= 0:
        return dict(DEFAULT_SEMANTIC_WEIGHTS)
    return {name: value / total for name, value in raw.items()}


def semantic_fields_for_page(
    page: Any,
    *,
    body_text_limit_chars: int = DEFAULT_SEMANTIC_BODY_MAX_CHARS,
) -> dict[str, str]:
    body_text = str(getattr(page, "body_text", "") or "")
    if body_text_limit_chars > 0:
        body_text = body_text[: int(body_text_limit_chars)]
    return {
        "title": str(getattr(page, "title", "") or ""),
        "description": str(getattr(page, "description", "") or ""),
        "url_path": str(getattr(page, "url_path", "") or ""),
        "body": body_text,
    }


def weighted_query_similarity(
    query_text: str,
    field_texts: dict[str, str],
    *,
    weights: dict[str, float] | None = None,
    scorer: SemanticScorer | None = None,
) -> tuple[float, dict[str, float], dict[str, float]]:
    resolved_weights = weights or DEFAULT_SEMANTIC_WEIGHTS
    scorer = scorer or get_semantic_scorer()
    raw_scores: dict[str, float] = {}
    weighted_scores: dict[str, float] = {}

    for field in SEMANTIC_FIELD_NAMES:
        field_text = str(field_texts.get(field, "") or "")
        if not normalize_topic(field_text):
            raw = 0.0
        else:
            raw = float(scorer.similarity(query_text, field_text))
        raw_scores[field] = raw
        weighted_scores[field] = raw * float(resolved_weights.get(field, 0.0))

    total = float(sum(weighted_scores.values()))
    return total, raw_scores, weighted_scores


def weighted_page_similarity(
    left_page: Any,
    right_page: Any,
    *,
    weights: dict[str, float] | None = None,
    scorer: SemanticScorer | None = None,
) -> tuple[float, dict[str, float], dict[str, float]]:
    left_fields = semantic_fields_for_page(left_page)
    right_fields = semantic_fields_for_page(right_page)
    resolved_weights = weights or DEFAULT_SEMANTIC_WEIGHTS
    scorer = scorer or get_semantic_scorer()
    raw_scores: dict[str, float] = {}
    weighted_scores: dict[str, float] = {}

    for field in SEMANTIC_FIELD_NAMES:
        left_text = str(left_fields.get(field, "") or "")
        right_text = str(right_fields.get(field, "") or "")
        if not normalize_topic(left_text) or not normalize_topic(right_text):
            raw = 0.0
        else:
            raw = float(scorer.similarity(left_text, right_text))
        raw_scores[field] = raw
        weighted_scores[field] = raw * float(resolved_weights.get(field, 0.0))

    total = float(sum(weighted_scores.values()))
    return total, raw_scores, weighted_scores


def semantic_text_from_fields(
    field_texts: dict[str, str],
    *,
    weights: dict[str, float] | None = None,
) -> str:
    resolved_weights = weights or DEFAULT_SEMANTIC_WEIGHTS
    parts: list[str] = []
    for field in SEMANTIC_FIELD_NAMES:
        text = re.sub(r"\s+", " ", str(field_texts.get(field, "") or "").strip())
        if not text:
            continue
        weight = float(resolved_weights.get(field, 0.0))
        parts.append(f"{field}:{weight:.2f}:{text}")
    return " ".join(parts)


def entity_type_from_label(label: str, fallback: str = "entity") -> str:
    label_map = {
        "ORG": "organization",
        "PRODUCT": "software_product",
        "GPE": "country",
        "LOC": "location",
        "LANGUAGE": "language",
        "NORP": "group",
        "PERSON": "person",
    }
    return label_map.get(label.upper(), fallback)


def should_skip_spacy_entity(surface_text: str, label: str) -> bool:
    normalized = normalize_topic(surface_text)
    if not normalized:
        return True

    if label.upper() in NOISY_ENTITY_LABELS:
        return True
    if normalized in NOISY_ENTITY_TERMS:
        return True
    if NOISY_ENTITY_CODE_RE.fullmatch(normalized):
        return True

    tokens = [token for token in normalized.split() if token]
    if not tokens:
        return True
    if len(tokens) == 1 and len(tokens[0]) <= 3:
        return True

    if any(char.isdigit() for char in normalized):
        alpha_tokens = [token for token in tokens if re.search(r"[a-z]", token)]
        if len(alpha_tokens) <= 1:
            return True
        if len(tokens) <= 3:
            return True

    return False


def resolve_entity_link(surface_text: str) -> tuple[dict[str, str] | None, float, str]:
    normalized_surface = normalize_topic(surface_text)
    if not normalized_surface:
        return None, 0.0, ""

    aliases = get_entity_kb_aliases()
    exact = aliases.get(normalized_surface)
    if exact:
        return exact, 0.99, "spacy_ner:kb_exact"

    scorer = get_semantic_scorer()
    alias_terms = list(aliases.keys())
    best_alias, best_score = scorer.best_match(normalized_surface, alias_terms)
    if best_alias and best_score >= ENTITY_LINK_THRESHOLD:
        return aliases[best_alias], float(best_score), "spacy_ner:kb_semantic"

    return None, 0.0, ""


def slugify(value: str) -> str:
    value = value.lower().strip()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    return value.strip("-")


def sanitize_keyword_term(raw_term: str) -> str:
    term = str(raw_term or "").strip()
    if not term:
        return ""

    term = term.strip("`").strip()
    term = re.sub(r"\s+←\s+.*$", "", term)
    term = re.sub(r"\s+\|\s+.*$", "", term)
    term = re.sub(r"\s{2,}.*$", "", term)
    term = term.strip().strip(".").strip()
    term = term.strip("`").strip()
    return term


def find_repo_root(start: Path | None = None) -> Path:
    """The caller's working directory is the workspace, never the installed skill."""
    return Path.cwd().resolve()


def normalize_internal_link(raw_link: str) -> str | None:
    if not raw_link:
        return None

    link = raw_link.strip()
    if not link or link.startswith(("#", "mailto:", "tel:", "javascript:")):
        return None

    if link.startswith(("http://", "https://")):
        parsed = urlparse(link)
        if not SITE_DOMAIN or parsed.hostname != SITE_DOMAIN:
            return None
        path = parsed.path or "/"
    else:
        if not link.startswith("/"):
            return None
        path = link

    path = path.split("#", 1)[0].split("?", 1)[0].strip()
    if not path:
        return None
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    return path


def clean_anchor_text(value: str) -> str:
    text = re.sub(r"\s+", " ", value.strip())
    return text[:180]


def extract_internal_links_with_anchors(content: str) -> list[dict[str, str]]:
    records: list[dict[str, str]] = []

    # Markdown links
    for match in re.finditer(r"\[([^\]]+)\]\(([^)]+)\)", content):
        anchor_text = clean_anchor_text(match.group(1))
        normalized = normalize_internal_link(match.group(2))
        if not normalized:
            continue
        records.append(
            {
                "href": normalized,
                "anchor_text": anchor_text,
                "context": anchor_text,
                "source": "markdown",
            }
        )

    # HTML links
    soup = BeautifulSoup(content, "html.parser")
    for anchor in soup.find_all("a", href=True):
        normalized = normalize_internal_link(str(anchor["href"]))
        if not normalized:
            continue
        anchor_text = clean_anchor_text(anchor.get_text(" ", strip=True))
        records.append(
            {
                "href": normalized,
                "anchor_text": anchor_text,
                "context": anchor_text,
                "source": "html",
            }
        )

    # Deduplicate by (href, anchor_text, source)
    deduped: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for record in records:
        key = (record["href"], record["anchor_text"], record["source"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(record)
    return deduped


def extract_internal_links(content: str) -> list[str]:
    seen: set[str] = set()
    links: list[str] = []
    for record in extract_internal_links_with_anchors(content):
        href = record["href"]
        if href in seen:
            continue
        seen.add(href)
        links.append(href)
    return links


def _entity_id_from_fields(name: str, wikidata_id: str, internal_id: str = "") -> str:
    if internal_id:
        return f"entity:registry:{internal_id}"
    if wikidata_id:
        return f"entity:wd:{wikidata_id}"
    return f"entity:name:{slugify(name)}"


def _append_entity_mention(
    mentions: dict[str, dict[str, Any]],
    *,
    name: str,
    entity_type: str,
    confidence: float,
    evidence: str,
    same_as: str = "",
    wikidata_id: str = "",
    internal_id: str = "",
    category: str = "named_entity",
    canonical_owner: str = "",
    official_url: str = "",
    verification_status: str = "unverified",
) -> None:
    entity_id = _entity_id_from_fields(name, wikidata_id, internal_id)
    existing = mentions.get(entity_id)

    payload = {
        "entity_id": entity_id,
        "name": name,
        "type": entity_type,
        "same_as": same_as,
        "wikidata_id": wikidata_id,
        "internal_id": internal_id,
        "category": category,
        "canonical_owner": canonical_owner,
        "official_url": official_url,
        "verification_status": verification_status,
        "confidence": round(float(confidence), 4),
        "evidence": evidence,
    }

    if existing is None:
        mentions[entity_id] = payload
        return

    if payload["confidence"] > existing["confidence"]:
        existing["confidence"] = payload["confidence"]
        existing["evidence"] = payload["evidence"]
    if not existing["same_as"] and payload["same_as"]:
        existing["same_as"] = payload["same_as"]
    if not existing["wikidata_id"] and payload["wikidata_id"]:
        existing["wikidata_id"] = payload["wikidata_id"]


def extract_entities_for_page(
    *,
    title: str,
    description: str,
    url_path: str,
    competitor: str = "",
) -> list[dict[str, Any]]:
    url_tokens = re.sub(r"[-_/]+", " ", str(url_path))
    text = f"{title} {description} {url_tokens}"
    mentions: dict[str, dict[str, Any]] = {}
    nlp = get_spacy_nlp()

    for entity in nlp(text).ents:
        entity_text = re.sub(r"\s+", " ", entity.text).strip()
        if not entity_text:
            continue
        if len(entity_text) < 2 or len(entity_text.split()) > 8:
            continue
        if should_skip_spacy_entity(entity_text, str(entity.label_)):
            continue

        linked_entry, link_confidence, link_evidence = resolve_entity_link(entity_text)
        if linked_entry:
            _append_entity_mention(
                mentions,
                name=linked_entry["name"],
                entity_type=linked_entry.get(
                    "type",
                    entity_type_from_label(entity.label_, "entity"),
                ),
                same_as=linked_entry.get("same_as", ""),
                wikidata_id=linked_entry.get("wikidata_id", ""),
                internal_id=linked_entry.get("id", ""),
                category=linked_entry.get("category", "named_entity"),
                canonical_owner=linked_entry.get("canonical_owner", ""),
                official_url=linked_entry.get("official_url", ""),
                verification_status=linked_entry.get("verification_status", "unverified"),
                confidence=max(0.72, link_confidence),
                evidence=link_evidence,
            )
            continue

        _append_entity_mention(
            mentions,
            name=entity_text,
            entity_type=entity_type_from_label(entity.label_, "entity"),
            confidence=0.62,
            evidence=f"spacy_ner:{entity.label_}",
        )

    normalized_text = normalize_topic(text)
    for alias, entry in get_entity_kb_aliases().items():
        if not alias or alias not in normalized_text:
            continue
        _append_entity_mention(
            mentions,
            name=entry["name"],
            entity_type=entry.get("type", "entity"),
            same_as=entry.get("same_as", ""),
            wikidata_id=entry.get("wikidata_id", ""),
            internal_id=entry.get("id", ""),
            category=entry.get("category", "named_entity"),
            canonical_owner=entry.get("canonical_owner", ""),
            official_url=entry.get("official_url", ""),
            verification_status=entry.get("verification_status", "unverified"),
            confidence=0.71,
            evidence=f"kb_phrase:{alias}",
        )

    if competitor.strip():
        linked_competitor, competitor_score, competitor_evidence = resolve_entity_link(competitor)
        if linked_competitor:
            _append_entity_mention(
                mentions,
                name=linked_competitor["name"],
                entity_type=linked_competitor.get("type", "software_product"),
                same_as=linked_competitor.get("same_as", ""),
                wikidata_id=linked_competitor.get("wikidata_id", ""),
                internal_id=linked_competitor.get("id", ""),
                category=linked_competitor.get("category", "named_entity"),
                canonical_owner=linked_competitor.get("canonical_owner", ""),
                official_url=linked_competitor.get("official_url", ""),
                verification_status=linked_competitor.get("verification_status", "unverified"),
                confidence=max(0.88, competitor_score),
                evidence=f"frontmatter:{competitor_evidence}",
            )
        else:
            _append_entity_mention(
                mentions,
                name=competitor.strip(),
                entity_type="software_product",
                confidence=0.78,
                evidence="frontmatter:competitor",
            )

    return sorted(
        mentions.values(),
        key=lambda item: (item["confidence"], len(item["name"])),
        reverse=True,
    )[:14]


def url_path_for_file(path: Path, repo_root: Path, page_type: str) -> str:
    for group in CONTENT_GROUPS:
        if path in repo_root.glob(group["glob"]):
            relative = path.relative_to(repo_root / group["strip_prefix"]).with_suffix("")
            parts = list(relative.parts)
            if parts[-1] == "index":
                parts.pop()
            return "/" + "/".join([str(group.get("url_prefix", "")).strip("/"), *parts]).strip("/")
    raise ValueError(f"No configured URL mapping for {path}")


def parse_target_keywords(path: Path) -> tuple[list[KeywordEntry], dict[str, set[str]]]:
    if not path.exists():
        return [], {}

    text = path.read_text(encoding="utf-8")
    _ = yaml.safe_load("sections: []")

    keywords: dict[str, KeywordEntry] = {}
    clusters: dict[str, set[str]] = defaultdict(set)

    section = ""
    current_cluster: str | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        if line.startswith("## "):
            section = line[3:].strip().lower()
            current_cluster = None
            continue

        if line.startswith("### "):
            heading = line[4:].strip()
            if heading.lower().startswith("cluster"):
                current_cluster = re.sub(r"^cluster\s*\d+\s*-\s*", "", heading, flags=re.I).strip()
                clusters.setdefault(current_cluster, set())
            else:
                current_cluster = None
            continue

        if not line.startswith("- "):
            continue

        bullet = line[2:].strip()
        is_keyword_section = any(
            token in section
            for token in ("pillar terms", "cluster terms", "long-tail opportunities")
        )

        if is_keyword_section:
            m = re.match(r"^(.*?)\s*(?:\(([-\d,]+)\))?$", bullet)
            if not m:
                continue
            term = sanitize_keyword_term(m.group(1))
            volume = m.group(2)
            if not term or term.startswith("**"):
                continue
            normalized_term = term.lower()
            parsed_volume = int(volume.replace(",", "")) if volume and volume.replace(",", "").isdigit() else None
            existing = keywords.get(normalized_term)
            if existing is None:
                keywords[normalized_term] = KeywordEntry(term=term, volume=parsed_volume, source="target-keywords")
            elif parsed_volume and (existing.volume or 0) < parsed_volume:
                existing.volume = parsed_volume
            continue

        cluster_match = re.match(r"^(Pillar|Cluster|Long-tail):\s*(.+)$", bullet, flags=re.I)
        if cluster_match and current_cluster:
            terms = [
                sanitize_keyword_term(item)
                for item in cluster_match.group(2).split(",")
                if sanitize_keyword_term(item)
            ]
            for term in terms:
                clusters[current_cluster].add(term.lower())
                if term.lower() not in keywords:
                    keywords[term.lower()] = KeywordEntry(
                        term=term,
                        volume=None,
                        source="target-keywords",
                        cluster=current_cluster,
                    )
            continue

    for cluster_name, terms in clusters.items():
        for term in terms:
            entry = keywords.get(term)
            if entry and not entry.cluster:
                entry.cluster = cluster_name

    return list(keywords.values()), clusters


def parse_keyword_csv(path: Path | None) -> list[KeywordEntry]:
    if not path:
        return []
    if not path.exists():
        raise FileNotFoundError(f"Keyword CSV not found: {path}")

    df = pd.read_csv(path)
    columns = {column.lower().strip(): column for column in df.columns}

    keyword_col = None
    for candidate in ("keyword", "search term", "query", "term"):
        for lower_name, original_name in columns.items():
            if candidate in lower_name:
                keyword_col = original_name
                break
        if keyword_col:
            break
    if keyword_col is None:
        keyword_col = df.columns[0]

    volume_col = None
    for candidate in ("avg. monthly searches", "search volume", "monthly", "volume"):
        for lower_name, original_name in columns.items():
            if candidate in lower_name:
                volume_col = original_name
                break
        if volume_col:
            break

    entries: list[KeywordEntry] = []
    for _, row in df.iterrows():
        raw_term = row.get(keyword_col)
        if pd.isna(raw_term):
            continue
        term = str(raw_term).strip()
        if not term:
            continue

        parsed_volume: int | None = None
        if volume_col is not None:
            value = row.get(volume_col)
            if pd.notna(value):
                digits = re.sub(r"[^\d]", "", str(value))
                if digits:
                    parsed_volume = int(digits)

        entries.append(KeywordEntry(term=term, volume=parsed_volume, source="keyword-csv"))

    return entries


def parse_internal_links_map(path: Path) -> list[str]:
    if not path.exists():
        return []

    links: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^-\s*\[[^\]]+\]\s*->\s*(\S+)", line.strip())
        if not match:
            continue
        normalized = normalize_internal_link(match.group(1))
        if normalized:
            links.append(normalized)
    return links


def parse_topics_file(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []

    topics: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^-\s*\[(x| )\]\s*(.+)$", line.strip(), flags=re.I)
        if not match:
            continue
        raw_title = match.group(2).strip()
        dated_match = re.match(r"^(\d{4}-\d{2}-\d{2})\s*[-:]\s*(.+)$", raw_title)
        due_date = dated_match.group(1) if dated_match else ""
        clean_title = dated_match.group(2).strip() if dated_match else raw_title
        topics.append(
            {
                "title": clean_title,
                "raw_title": raw_title,
                "checked": match.group(1).lower() == "x",
                "due_date": due_date,
            }
        )
    return topics


def parse_used_topics(path: Path) -> set[str]:
    if not path.exists():
        return set()

    used: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^-\s*(.+)$", line.strip())
        if not match:
            continue
        used.add(normalize_topic(match.group(1)))
    return used


def load_content_with_frontmatter(path: Path) -> tuple[dict[str, Any], str]:
    if frontmatter is not None:
        post = frontmatter.load(path)
        metadata = post.metadata if isinstance(post.metadata, dict) else {}
        return metadata, post.content

    raw = path.read_text(encoding="utf-8")
    metadata: dict[str, Any] = {}
    content = raw

    lines = raw.splitlines()
    if lines and lines[0].strip() == "---":
        for idx in range(1, len(lines)):
            if lines[idx].strip() == "---":
                fm_block = "\n".join(lines[1:idx]).strip()
                parsed = yaml.safe_load(fm_block) if fm_block else {}
                if isinstance(parsed, dict):
                    metadata = parsed
                content = "\n".join(lines[idx + 1 :])
                break

    return metadata, content


def strip_mdx_noise(
    content: str,
    *,
    max_tokens: int = DEFAULT_SEMANTIC_BODY_MAX_TOKENS,
    max_chars: int = DEFAULT_SEMANTIC_BODY_MAX_CHARS,
) -> str:
    text = str(content or "")
    if max_chars > 0:
        text = text[: int(max_chars)]

    text = re.sub(r"```[\s\S]*?```", " ", text)
    text = re.sub(r"`[^`\n]+`", " ", text)
    text = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", r" \1 ", text)
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r" \1 ", text)
    text = re.sub(r"<style[\s\S]*?</style>", " ", text, flags=re.I)
    text = re.sub(r"<script[\s\S]*?</script>", " ", text, flags=re.I)
    text = re.sub(r"^import\s+.+$", " ", text, flags=re.M)
    text = re.sub(r"^export\s+.+$", " ", text, flags=re.M)
    text = re.sub(r"</?[A-Za-z][^>\n]*>", " ", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s*", " ", text, flags=re.M)
    text = text.replace("{", " ").replace("}", " ")
    text = BeautifulSoup(text, "html.parser").get_text(" ")
    text = re.sub(r"\bhttps?://\S+\b", " ", text)
    text = re.sub(r"\s+", " ", text).strip()

    if max_tokens > 0:
        tokens = text.split()
        text = " ".join(tokens[: int(max_tokens)])
    return text


def normalize_topic(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text.lower())).strip()


def match_keywords_for_page(
    page: PageRecord,
    keyword_entries: list[KeywordEntry],
    *,
    semantic_weights: dict[str, float] | None = None,
    max_terms: int = 8,
) -> list[str]:
    if not keyword_entries:
        return []

    scorer = get_semantic_scorer()
    weights = semantic_weights or DEFAULT_SEMANTIC_WEIGHTS
    field_texts = semantic_fields_for_page(page)
    haystack = normalize_topic(
        " ".join(
            [
                field_texts["title"],
                field_texts["description"],
                field_texts["url_path"],
                field_texts["body"],
            ]
        )
    )
    scored: list[tuple[float, int, str]] = []

    for entry in keyword_entries:
        normalized_term = normalize_topic(entry.term)
        if not normalized_term:
            continue

        contains = normalized_term in haystack
        score, _, _ = weighted_query_similarity(
            entry.term,
            field_texts,
            weights=weights,
            scorer=scorer,
        )
        if contains:
            score = max(score, 0.9)

        if score >= KEYWORD_SEMANTIC_THRESHOLD:
            scored.append((float(score), entry.volume or 0, entry.term))

    scored.sort(key=lambda item: (item[0], item[1], len(item[2])), reverse=True)

    selected: list[str] = []
    seen: set[str] = set()
    for _, _, term in scored:
        normalized = term.lower()
        if normalized in seen:
            continue
        seen.add(normalized)
        selected.append(term)
        if len(selected) >= max_terms:
            break

    return selected


def match_clusters_for_page(
    page: PageRecord,
    matched_keywords: list[str],
    clusters: dict[str, set[str]],
    *,
    semantic_weights: dict[str, float] | None = None,
) -> list[str]:
    if not clusters:
        return []

    scorer = get_semantic_scorer()
    weights = semantic_weights or DEFAULT_SEMANTIC_WEIGHTS
    matched: set[str] = set()
    field_texts = semantic_fields_for_page(page)
    normalized_text = normalize_topic(
        " ".join(
            [
                field_texts["title"],
                field_texts["description"],
                field_texts["url_path"],
                field_texts["body"],
            ]
        )
    )
    normalized_keywords = {normalize_topic(item) for item in matched_keywords}

    for cluster_name, cluster_terms in clusters.items():
        keyword_hit = any(normalize_topic(term) in normalized_keywords for term in cluster_terms)
        centroid = f"{cluster_name} " + " ".join(sorted(cluster_terms))
        semantic_score, _, _ = weighted_query_similarity(
            centroid,
            field_texts,
            weights=weights,
            scorer=scorer,
        )
        semantic_hit = semantic_score >= CLUSTER_SEMANTIC_THRESHOLD
        if keyword_hit or semantic_hit:
            matched.add(cluster_name)

    if not matched:
        scored_clusters: list[tuple[float, str]] = []
        for cluster_name, cluster_terms in clusters.items():
            centroid = f"{cluster_name} " + " ".join(sorted(cluster_terms))
            semantic_score, _, _ = weighted_query_similarity(
                centroid,
                {
                    "title": normalized_text,
                    "description": "",
                    "url_path": "",
                    "body": "",
                },
                weights=weights,
                scorer=scorer,
            )
            if semantic_score >= CLUSTER_FALLBACK_THRESHOLD:
                scored_clusters.append((semantic_score, cluster_name))
        scored_clusters.sort(reverse=True)
        for _, cluster_name in scored_clusters[:2]:
            matched.add(cluster_name)

    return sorted(matched)


def load_pages(repo_root: Path, *, semantic_weights: dict[str, float] | None = None,
               body_max_tokens: int = DEFAULT_SEMANTIC_BODY_MAX_TOKENS) -> list[PageRecord]:
    if CONFIG_ROOT != repo_root.resolve():
        configure_workspace(repo_root)
    pages = []
    seen = set()
    for group in CONTENT_GROUPS:
        for path in sorted(repo_root.glob(group["glob"])):
            if not path.is_file() or path.suffix not in {".md", ".mdx"} or path in seen:
                continue
            seen.add(path)
            pages.append(_load_single_page(path, repo_root, group.get("page_type", "blog"),
                         semantic_weights=semantic_weights, body_max_tokens=body_max_tokens))
    if not pages:
        raise ValueError("No Markdown/MDX content found. Configure content globs in seo-graph.json.")
    urls = [page.url_path for page in pages]
    if len(set(urls)) != len(urls):
        raise ValueError("Duplicate public URL mapping; correct frontmatter url or content groups")
    return pages


def _load_single_page(
    path: Path,
    repo_root: Path,
    page_type: str,
    *,
    semantic_weights: dict[str, float] | None = None,
    body_max_tokens: int = DEFAULT_SEMANTIC_BODY_MAX_TOKENS,
) -> PageRecord:
    metadata, content = load_content_with_frontmatter(path)

    url_path = str(metadata.get("url") or url_path_for_file(path, repo_root, page_type))
    if not url_path.startswith("/") or url_path.startswith("//"):
        raise ValueError(f"Frontmatter url must be a site-relative path: {path}")
    title = str(metadata.get("title") or path.stem)
    description = str(metadata.get("description") or "")
    body_text = strip_mdx_noise(content, max_tokens=body_max_tokens)
    competitor = str(metadata.get("competitor") or "")
    series = str(metadata.get("series") or "").strip()
    raw_series_order = metadata.get("seriesOrder")
    try:
        series_order = int(raw_series_order) if raw_series_order is not None else None
    except (TypeError, ValueError):
        series_order = None
    resolved_weights = semantic_weights or DEFAULT_SEMANTIC_WEIGHTS
    semantic_text = semantic_text_from_fields(
        {
            "title": title,
            "description": description,
            "url_path": url_path,
            "body": body_text,
        },
        weights=resolved_weights,
    )

    link_anchors = extract_internal_links_with_anchors(content)
    links = [record["href"] for record in link_anchors]

    related_posts: list[str] = []
    for item in metadata.get("relatedPosts", []) or []:
        if isinstance(item, dict):
            href = item.get("href")
            related_title = str(item.get("title") or "").strip()
        else:
            href = None
            related_title = ""
        normalized = normalize_internal_link(str(href)) if href else None
        if normalized:
            related_posts.append(normalized)
            links.append(normalized)
            link_anchors.append(
                {
                    "href": normalized,
                    "anchor_text": related_title or "Related post",
                    "context": "frontmatter:relatedPosts",
                    "source": "frontmatter",
                }
            )

    deduped_links = []
    seen: set[str] = set()
    for link in links:
        if link in seen:
            continue
        seen.add(link)
        deduped_links.append(link)

    return PageRecord(
        node_id=f"page:{url_path}",
        page_type=page_type,
        file_path=str(path.relative_to(repo_root)),
        url_path=url_path,
        slug=path.stem,
        title=title,
        description=description,
        body_text=body_text,
        semantic_text=semantic_text,
        competitor=competitor,
        series=series,
        series_order=series_order,
        links=deduped_links,
        link_anchors=link_anchors,
        related_posts=sorted(set(related_posts)),
        matched_keywords=[],
        matched_clusters=[],
        entities=extract_entities_for_page(
            title=title,
            description=description,
            url_path=url_path,
            competitor=competitor,
        ),
    )


def build_dataset(
    repo_root: Path,
    keyword_csv: Path | None = None,
    *,
    semantic_weights: dict[str, float] | None = None,
    body_max_tokens: int = DEFAULT_SEMANTIC_BODY_MAX_TOKENS,
    expansion_enabled: bool = True,
    expansion_max_candidates_per_page: int = 12,
    expansion_max_candidates_per_cluster: int = 8,
    expansion_similarity_threshold: float = 0.46,
    expansion_dedupe_threshold: float = 0.88,
) -> dict[str, Any]:
    resolved_weights = semantic_weights or DEFAULT_SEMANTIC_WEIGHTS
    pages = load_pages(
        repo_root,
        semantic_weights=resolved_weights,
        body_max_tokens=body_max_tokens,
    )
    url_to_page = {page.url_path: page for page in pages}

    base_keywords, clusters = parse_target_keywords(repo_root / TARGET_KEYWORDS_PATH)
    csv_keywords = parse_keyword_csv(keyword_csv)

    keyword_map: dict[str, KeywordEntry] = {}
    for entry in [*base_keywords, *csv_keywords]:
        key = entry.term.lower().strip()
        existing = keyword_map.get(key)
        if existing is None:
            keyword_map[key] = entry
            continue
        if (entry.volume or 0) > (existing.volume or 0):
            existing.volume = entry.volume
        if entry.cluster and not existing.cluster:
            existing.cluster = entry.cluster

    keyword_entries = list(keyword_map.values())
    topics_queue = parse_topics_file(repo_root / TOPICS_QUEUE_PATH)
    topics_used = parse_used_topics(repo_root / TOPICS_USED_PATH)

    for page in pages:
        page.matched_keywords = match_keywords_for_page(
            page,
            keyword_entries,
            semantic_weights=resolved_weights,
        )
        page.matched_clusters = match_clusters_for_page(
            page,
            page.matched_keywords,
            clusters,
            semantic_weights=resolved_weights,
        )

    edge_map: dict[tuple[str, str, str], dict[str, Any]] = {}

    def add_edge(
        source_id: str,
        target_id: str,
        relation: str,
        weight: float = 1.0,
        confidence: float | None = None,
        evidence: str = "",
    ) -> None:
        key = (source_id, target_id, relation)
        if key not in edge_map:
            edge_map[key] = {
                "source": source_id,
                "target": target_id,
                "relation": relation,
                "weight": 0.0,
                "confidence": 0.0,
                "evidence": [],
            }
        edge_map[key]["weight"] += weight
        if confidence is not None:
            edge_map[key]["confidence"] = max(edge_map[key]["confidence"], float(confidence))
        if evidence:
            edge_map[key]["evidence"].append(str(evidence))

    graph = nx.MultiDiGraph()

    for page in pages:
        graph.add_node(
            page.node_id,
            node_type="page",
            page_type=page.page_type,
            title=page.title,
            url_path=page.url_path,
            file_path=page.file_path,
        )

        if page.series:
            series_id = f"series:{slugify(page.series)}"
            graph.add_node(
                series_id,
                node_type="series",
                label=page.series,
                title=page.series,
            )
            add_edge(
                page.node_id,
                series_id,
                relation="belongs_to_series",
                weight=1.0,
                evidence=f"frontmatter:series:{page.series}",
            )

    series_groups: dict[str, list[PageRecord]] = defaultdict(list)
    for page in pages:
        if page.series:
            series_groups[page.series].append(page)

    for series_name, series_pages in series_groups.items():
        ordered_pages = sorted(
            series_pages,
            key=lambda item: (
                item.series_order is None,
                item.series_order if item.series_order is not None else 10**9,
                item.url_path,
            ),
        )
        for left_page, right_page in zip(ordered_pages, ordered_pages[1:]):
            add_edge(
                left_page.node_id,
                right_page.node_id,
                relation="series_next",
                weight=1.0,
                evidence=f"series:{series_name}",
            )
            add_edge(
                right_page.node_id,
                left_page.node_id,
                relation="series_prev",
                weight=1.0,
                evidence=f"series:{series_name}",
            )

    for page in pages:
        for link in page.links:
            target_page = url_to_page.get(link)
            if target_page:
                add_edge(page.node_id, target_page.node_id, relation="internal_link", weight=1.0)

    for page in pages:
        for cluster_name in page.matched_clusters:
            cluster_id = f"cluster:{slugify(cluster_name)}"
            graph.add_node(cluster_id, node_type="cluster", label=cluster_name)
            add_edge(page.node_id, cluster_id, relation="topical_cluster", weight=1.0)

        for keyword in page.matched_keywords:
            keyword_id = f"keyword:{slugify(keyword)}"
            graph.add_node(keyword_id, node_type="keyword", label=keyword)
            add_edge(page.node_id, keyword_id, relation="topical_keyword", weight=1.0)

        for entity in page.entities:
            entity_id = str(entity["entity_id"])
            category = entity.get("category", "named_entity")
            graph.add_node(
                entity_id,
                node_type="concept" if category == "concept" else "named_entity",
                label=entity["name"],
                title=entity["name"],
                entity_type=entity.get("type", ""),
                entity_category=category,
                same_as=entity.get("same_as", ""),
                wikidata_id=entity.get("wikidata_id", ""),
                canonical_owner=entity.get("canonical_owner", ""),
                official_url=entity.get("official_url", ""),
                verification_status=entity.get("verification_status", "unverified"),
            )
            add_edge(
                page.node_id,
                entity_id,
                relation="mentions_entity",
                weight=max(0.4, float(entity.get("confidence", 0.0))),
                confidence=float(entity.get("confidence", 0.0)),
                evidence=str(entity.get("evidence", "")),
            )

    # Include curated entities even when no page mentions them yet. Those isolated
    # registry nodes are intentional gaps rather than silently missing inventory.
    registry_by_id = {entry["id"]: entry for entry in load_entity_registry()}
    for registry_id, entry in registry_by_id.items():
        node_id = f"entity:registry:{registry_id}"
        category = entry.get("category", "named_entity")
        graph.add_node(
            node_id,
            node_type="concept" if category == "concept" else "named_entity",
            label=entry.get("canonical_name", registry_id),
            title=entry.get("canonical_name", registry_id),
            entity_type=entry.get("type", ""),
            entity_category=category,
            same_as=" | ".join(entry.get("same_as", [])),
            wikidata_id=entry.get("wikidata_id", ""),
            canonical_owner=entry.get("canonical_owner", ""),
            official_url=entry.get("official_url", ""),
            verification_status=entry.get("verification_status", "unverified"),
        )

    for registry_id, entry in registry_by_id.items():
        source_id = f"entity:registry:{registry_id}"
        for relationship in entry.get("relationships", []):
            target_id = f"entity:registry:{relationship.get('target', '')}"
            if target_id not in graph:
                continue
            add_edge(
                source_id,
                target_id,
                relation=str(relationship.get("relation", "related_to")),
                weight=1.0,
                confidence=1.0,
                evidence="entity_registry",
            )

    for page in pages:
        if len(page.entities) < 2:
            continue
        for left_entity, right_entity in combinations(page.entities, 2):
            left_id = str(left_entity["entity_id"])
            right_id = str(right_entity["entity_id"])
            pair_confidence = (
                float(left_entity.get("confidence", 0.0)) + float(right_entity.get("confidence", 0.0))
            ) / 2.0
            evidence = f"co-mentioned:{page.url_path}"
            add_edge(
                left_id,
                right_id,
                relation="entity_related",
                weight=max(0.3, pair_confidence),
                confidence=pair_confidence,
                evidence=evidence,
            )
            add_edge(
                right_id,
                left_id,
                relation="entity_related",
                weight=max(0.3, pair_confidence),
                confidence=pair_confidence,
                evidence=evidence,
            )

    checked_queue_topics = {
        normalize_topic(item["title"])
        for item in topics_queue
        if item.get("checked")
    }
    used_topics = set(topics_used) | checked_queue_topics
    planned_topics: list[dict[str, Any]] = []
    slug_counts: dict[str, int] = defaultdict(int)

    for item in topics_queue:
        title = str(item.get("title") or "").strip()
        if not title or item.get("checked"):
            continue
        normalized = normalize_topic(title)
        if normalized in used_topics:
            continue

        slug = slugify(title) or "untitled-topic"
        slug_counts[slug] += 1
        suffix = f"-{slug_counts[slug]}" if slug_counts[slug] > 1 else ""
        node_id = f"planned:{slug}{suffix}"
        due_date = str(item.get("due_date") or "")

        planned_page = PageRecord(
            node_id=node_id,
            page_type="planned",
            file_path=TOPICS_QUEUE_PATH,
            url_path=f"/planned/{slug}{suffix}",
            slug=f"{slug}{suffix}",
            title=title,
            description="",
            body_text=title,
            semantic_text=title,
            competitor="",
            series="",
            series_order=None,
            links=[],
            link_anchors=[],
            related_posts=[],
            matched_keywords=[],
            matched_clusters=[],
            entities=[],
        )
        matched_keywords = match_keywords_for_page(
            planned_page,
            keyword_entries,
            semantic_weights=resolved_weights,
            max_terms=6,
        )
        matched_clusters = match_clusters_for_page(
            planned_page,
            matched_keywords,
            clusters,
            semantic_weights=resolved_weights,
        )

        graph.add_node(
            node_id,
            node_type="planned_topic",
            page_type="planned",
            title=title,
            raw_title=str(item.get("raw_title") or title),
            due_date=due_date,
            file_path=TOPICS_QUEUE_PATH,
        )

        for cluster_name in matched_clusters:
            cluster_id = f"cluster:{slugify(cluster_name)}"
            graph.add_node(cluster_id, node_type="cluster", label=cluster_name)
            add_edge(node_id, cluster_id, relation="planned_cluster", weight=1.0)

        for keyword in matched_keywords:
            keyword_id = f"keyword:{slugify(keyword)}"
            graph.add_node(keyword_id, node_type="keyword", label=keyword)
            add_edge(node_id, keyword_id, relation="planned_keyword", weight=1.0)

        planned_topics.append(
            {
                "node_id": node_id,
                "title": title,
                "raw_title": str(item.get("raw_title") or title),
                "due_date": due_date,
                "matched_keywords": matched_keywords,
                "matched_clusters": matched_clusters,
            }
        )

    for edge in edge_map.values():
        edge_evidence = " | ".join(sorted(set(edge.get("evidence", [])))[:6])
        graph.add_edge(
            edge["source"],
            edge["target"],
            relation=edge["relation"],
            weight=float(edge["weight"]),
            confidence=float(edge.get("confidence", 0.0)),
            evidence=edge_evidence,
        )

    internal_links_map = parse_internal_links_map(repo_root / INTERNAL_LINKS_MAP_PATH)

    nodes_rows: list[dict[str, Any]] = []
    for node_id, attrs in graph.nodes(data=True):
        row = {
            "node_id": node_id,
            "node_type": attrs.get("node_type", ""),
            "page_type": attrs.get("page_type", ""),
            "title": attrs.get("title") or attrs.get("label") or "",
            "url_path": attrs.get("url_path", ""),
            "file_path": attrs.get("file_path", ""),
            "due_date": attrs.get("due_date", ""),
            "entity_type": attrs.get("entity_type", ""),
            "entity_category": attrs.get("entity_category", ""),
            "same_as": attrs.get("same_as", ""),
            "wikidata_id": attrs.get("wikidata_id", ""),
            "canonical_owner": attrs.get("canonical_owner", ""),
            "official_url": attrs.get("official_url", ""),
            "verification_status": attrs.get("verification_status", ""),
        }
        nodes_rows.append(row)

    edges_rows: list[dict[str, Any]] = []
    for source, target, attrs in graph.edges(data=True):
        edges_rows.append(
            {
                "source": source,
                "target": target,
                "relation": attrs.get("relation", ""),
                "weight": attrs.get("weight", 1.0),
                "confidence": attrs.get("confidence", 0.0),
                "evidence": attrs.get("evidence", ""),
            }
        )

    internal_anchor_rows: list[dict[str, str]] = []
    for page in pages:
        for anchor in page.link_anchors:
            href = anchor.get("href", "")
            target_page = url_to_page.get(href)
            if target_page is None:
                continue
            internal_anchor_rows.append(
                {
                    "source_url": page.url_path,
                    "target_url": target_page.url_path,
                    "anchor_text": anchor.get("anchor_text", ""),
                    "context": anchor.get("context", ""),
                    "source_type": anchor.get("source", ""),
                }
            )

    return {
        "repo_root": repo_root,
        "graph": graph,
        "pages": pages,
        "keywords": keyword_entries,
        "clusters": clusters,
        "internal_links_map": internal_links_map,
        "topics_queue": topics_queue,
        "topics_used": topics_used,
        "planned_topics": planned_topics,
        "nodes_rows": nodes_rows,
        "edges_rows": edges_rows,
        "url_to_page": url_to_page,
        "internal_anchor_rows": internal_anchor_rows,
        "entity_index": {
            page.url_path: page.entities for page in pages
        },
        "entity_registry": list(registry_by_id.values()),
        "semantic_mode": os.getenv("SEO_GRAPH_SEMANTIC_MODE", "embeddings"),
        "semantic_weights": resolved_weights,
        "semantic_body_max_tokens": int(body_max_tokens),
        "keyword_expansion_config": {
            "enabled": bool(expansion_enabled),
            "max_candidates_per_page": max(1, int(expansion_max_candidates_per_page)),
            "max_candidates_per_cluster": max(1, int(expansion_max_candidates_per_cluster)),
            "semantic_threshold": float(expansion_similarity_threshold),
            "dedupe_threshold": float(expansion_dedupe_threshold),
        },
    }


def write_graph_outputs(
    dataset: dict[str, Any],
    report_date: str,
    output_dir: Path,
    write_json: bool = False,
) -> dict[str, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)

    nodes_path = output_dir / f"seo-graph-nodes-{report_date}.csv"
    edges_path = output_dir / f"seo-graph-edges-{report_date}.csv"
    gexf_path = output_dir / f"seo-graph-{report_date}.gexf"

    pd.DataFrame(dataset["nodes_rows"]).to_csv(nodes_path, index=False)
    pd.DataFrame(dataset["edges_rows"]).to_csv(edges_path, index=False)
    nx.write_gexf(dataset["graph"], gexf_path)

    quality_path = output_dir / f"seo-entity-quality-{report_date}.csv"
    graph = dataset["graph"]
    known_urls = set(dataset["url_to_page"])

    def owner_exists(owner: str) -> bool:
        if not owner:
            return False
        if owner in known_urls or (owner.rstrip("/") or "/") in KNOWN_ROUTES:
            return True
        return False
    quality_rows: list[dict[str, Any]] = []
    for entry in dataset.get("entity_registry", []):
        node_id = f"entity:registry:{entry['id']}"
        owner = str(entry.get("canonical_owner", ""))
        has_owner = owner_exists(owner)
        mention_pages = sorted(
            source.removeprefix("page:")
            for source, _, attrs in graph.in_edges(node_id, data=True)
            if attrs.get("relation") == "mentions_entity" and source.startswith("page:")
        )
        owner_node = f"page:{owner}" if owner else ""
        contextual_inbound = sum(
            1
            for _, _, attrs in graph.in_edges(owner_node, data=True)
            if owner_node in graph and attrs.get("relation") == "internal_link"
        ) if owner_node in graph else 0
        external_resolved = bool(entry.get("same_as") or entry.get("official_url"))
        verified = entry.get("verification_status") in {"verified", "official_source", "first_party", "editorial"}
        schema_consistent = bool(entry.get("id") and entry.get("category") and entry.get("type"))
        score = (
            (20 if has_owner else 0)
            + (20 if external_resolved else 0)
            + min(20, contextual_inbound * 7)
            + min(15, len(mention_pages) * 5)
            + (15 if schema_consistent and verified else 0)
            + (10 if entry.get("official_url") else 0)
        )
        gaps = []
        if not has_owner:
            gaps.append("assign a valid canonical owner")
        if not external_resolved and entry.get("category") == "named_entity":
            gaps.append("add an authoritative identity source")
        if contextual_inbound < 3 and has_owner:
            gaps.append("add contextual links to the owner")
        if len(mention_pages) < 3:
            gaps.append("connect supporting pages")
        quality_rows.append({
            "entity_id": entry["id"],
            "canonical_name": entry.get("canonical_name", ""),
            "category": entry.get("category", ""),
            "entity_type": entry.get("type", ""),
            "canonical_owner": owner,
            "owner_exists": has_owner,
            "mentioning_page_count": len(mention_pages),
            "contextual_inbound_links": contextual_inbound,
            "externally_resolved": external_resolved,
            "verification_status": entry.get("verification_status", ""),
            "quality_score": score,
            "priority_gap": "; ".join(gaps),
        })
    pd.DataFrame(quality_rows, columns=["entity_id", "canonical_name", "category", "entity_type", "canonical_owner", "owner_exists", "mentioning_page_count", "contextual_inbound_links", "externally_resolved", "verification_status", "quality_score", "priority_gap"]).sort_values(
        by=["quality_score", "canonical_name"], ascending=[True, True]
    ).to_csv(quality_path, index=False)

    outputs = {
        "nodes": nodes_path,
        "edges": edges_path,
        "gexf": gexf_path,
        "entity_quality": quality_path,
    }

    if write_json:
        json_path = output_dir / f"seo-graph-{report_date}.json"
        payload = {
            "semantic_mode": dataset.get("semantic_mode", "embeddings"),
            "nodes": dataset["nodes_rows"],
            "links": dataset["edges_rows"],
        }
        json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        outputs["json"] = json_path

    return outputs


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build SEO graph artifacts for the Site content repo.")
    parser.add_argument("--config", type=Path, help="Workspace graph JSON configuration")
    parser.add_argument("--repo-root", type=Path, default=None, help="Override repository root path")
    parser.add_argument("--keyword-csv", type=Path, default=None, help="Optional keyword planner CSV export")
    parser.add_argument("--date", dest="report_date", default=None, help="Output date suffix (YYYY-MM-DD)")
    parser.add_argument(
        "--focus",
        choices=["all", "blog", "compare", "intent", "visual"],
        default="all",
        help="Reserved filter for downstream analysis workflows",
    )
    parser.add_argument(
        "--semantic-title-weight",
        type=float,
        default=DEFAULT_SEMANTIC_WEIGHTS["title"],
        help="Relative title weight in semantic scoring.",
    )
    parser.add_argument(
        "--semantic-description-weight",
        type=float,
        default=DEFAULT_SEMANTIC_WEIGHTS["description"],
        help="Relative description weight in semantic scoring.",
    )
    parser.add_argument(
        "--semantic-url-weight",
        type=float,
        default=DEFAULT_SEMANTIC_WEIGHTS["url_path"],
        help="Relative URL-path weight in semantic scoring.",
    )
    parser.add_argument(
        "--semantic-body-weight",
        type=float,
        default=DEFAULT_SEMANTIC_WEIGHTS["body"],
        help="Relative body-text weight in semantic scoring.",
    )
    parser.add_argument(
        "--semantic-body-max-tokens",
        type=int,
        default=DEFAULT_SEMANTIC_BODY_MAX_TOKENS,
        help="Maximum tokens kept from sanitized MDX body text per page.",
    )
    parser.add_argument(
        "--disable-keyword-expansion",
        action="store_true",
        help="Disable keyword expansion stage metadata (analyzer stage).",
    )
    parser.add_argument(
        "--expansion-max-candidates-per-page",
        type=int,
        default=12,
        help="Max keyword expansion candidates per page.",
    )
    parser.add_argument(
        "--expansion-max-candidates-per-cluster",
        type=int,
        default=8,
        help="Max keyword expansion candidates per topical cluster.",
    )
    parser.add_argument(
        "--expansion-semantic-threshold",
        type=float,
        default=0.46,
        help="Minimum semantic relevance threshold for keyword expansion candidates.",
    )
    parser.add_argument(
        "--expansion-dedupe-threshold",
        type=float,
        default=0.88,
        help="Embedding-similarity threshold for near-duplicate keyword candidate merge.",
    )
    parser.add_argument("--write-json", action="store_true", help="Also write JSON graph payload")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    script_path = Path(__file__).resolve()
    repo_root = args.repo_root.resolve() if args.repo_root else find_repo_root(script_path)
    configure_workspace(repo_root, args.config)

    report_date = args.report_date or date.today().isoformat()
    semantic_weights = normalize_semantic_weights(
        title_weight=args.semantic_title_weight,
        description_weight=args.semantic_description_weight,
        url_weight=args.semantic_url_weight,
        body_weight=args.semantic_body_weight,
    )
    dataset = build_dataset(
        repo_root=repo_root,
        keyword_csv=args.keyword_csv,
        semantic_weights=semantic_weights,
        body_max_tokens=max(1, int(args.semantic_body_max_tokens)),
        expansion_enabled=not args.disable_keyword_expansion,
        expansion_max_candidates_per_page=max(1, int(args.expansion_max_candidates_per_page)),
        expansion_max_candidates_per_cluster=max(1, int(args.expansion_max_candidates_per_cluster)),
        expansion_similarity_threshold=float(args.expansion_semantic_threshold),
        expansion_dedupe_threshold=float(args.expansion_dedupe_threshold),
    )
    outputs = write_graph_outputs(
        dataset=dataset,
        report_date=report_date,
        output_dir=repo_root / "research",
        write_json=args.write_json,
    )

    print(f"Built SEO graph for {len(dataset['pages'])} pages ({args.focus} focus metadata preserved).")
    for label, path in outputs.items():
        print(f"{label}: {path}")


if __name__ == "__main__":
    main()
