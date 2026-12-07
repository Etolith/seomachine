#!/usr/bin/env python3
"""Collect and triage Reddit items for manual response drafting.

This script never posts to Reddit. It only generates an approval queue.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import html
import json
import os
import re
import time
import urllib.parse
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

USER_AGENT = "reddit-monitor-drafts/1.0 (+https://example.local)"
WORD_RE = re.compile(r"[a-z0-9']+")
DEFAULT_HTTP_TIMEOUT_SEC = 12
DEFAULT_HTTP_RETRIES = 2
DEFAULT_CONCURRENCY = 6
DEFAULT_CACHE_TTL_SEC = 6 * 3600
DEFAULT_RULES_CACHE_TTL_SEC = 24 * 3600
DEFAULT_HTTP_BUDGET = 24
DEFAULT_SHORTLIST_LIMIT = 12
STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "at",
    "be",
    "but",
    "by",
    "for",
    "from",
    "how",
    "i",
    "if",
    "in",
    "into",
    "is",
    "it",
    "of",
    "on",
    "or",
    "so",
    "that",
    "the",
    "to",
    "we",
    "with",
    "you",
    "your",
}


@dataclass
class Thresholds:
    mention_threshold: float = 0.8


@dataclass
class LLMSettings:
    enabled: bool = False
    api_key: str = ""
    model: str = "gpt-4.1-mini"
    max_input_chars: int = 2500
    max_output_tokens: int = 260
    temperature: float = 0.4
    timeout_sec: int = 30


@dataclass
class DiscoverySettings:
    enabled: bool = False
    audience_keywords: list[str] | None = None
    solution_keywords: list[str] | None = None
    seed_queries: list[str] | None = None
    exclude_subreddits: list[str] | None = None
    max_subreddits: int = 25
    min_score: float = 0.45
    shortlist_limit: int = DEFAULT_SHORTLIST_LIMIT


@dataclass
class RunStateSettings:
    state_path: str = "output/reddit-monitor/state.json"
    cache_dir: str = "output/reddit-monitor/cache"
    cache_ttl_sec: int = DEFAULT_CACHE_TTL_SEC
    rules_cache_ttl_sec: int = DEFAULT_RULES_CACHE_TTL_SEC
    http_budget: int = DEFAULT_HTTP_BUDGET
    shortlist_limit: int = DEFAULT_SHORTLIST_LIMIT


@dataclass
class WorkflowSettings:
    draft_batch_mode: str = "standard"
    humanizer_max_retries: int = 1


@dataclass
class PostingAccount:
    username: str = ""
    account_created_at: str = ""
    account_age_days: int | None = None
    combined_karma: int | None = None
    link_karma: int | None = None
    comment_karma: int | None = None
    prior_subreddit_comments: int | None = None
    prior_subreddit_posts: int | None = None
    prior_subreddit_comments_map: dict[str, int] | None = None
    prior_subreddit_posts_map: dict[str, int] | None = None


@dataclass
class PersonaProfile:
    key: str
    display_name: str
    voice: str
    affiliation: str
    founder_context: bool = False
    preferred_subreddits: list[str] | None = None
    avoid_subreddits: list[str] | None = None
    topical_keywords: list[str] | None = None
    posting_account: PostingAccount | None = None


NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}
ACCOUNT_AGE_PATTERNS = [
    re.compile(
        r"(?P<count>\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
        r"[\s-]*(?P<unit>day|days|week|weeks|month|months|year|years)"
        r"(?:[\s-]*(?:old|aged))?[\s-]*(?:account|accounts|profile)",
        flags=re.IGNORECASE,
    ),
    re.compile(
        r"(?:account|accounts|profile)[^.\n]{0,40}?"
        r"(?P<count>\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
        r"[\s-]*(?P<unit>day|days|week|weeks|month|months|year|years)",
        flags=re.IGNORECASE,
    ),
]
KARMA_PATTERNS = [
    re.compile(r"(?P<count>\d+)\+?\s*(?:combined\s+)?karma", flags=re.IGNORECASE),
    re.compile(r"karma[^.\n]{0,25}?(?P<count>\d+)", flags=re.IGNORECASE),
]
COMMENT_PATTERNS = [
    re.compile(
        r"(?P<count>\d+)\+?\s*(?:prior\s+|previous\s+|recent\s+)?comments?",
        flags=re.IGNORECASE,
    ),
    re.compile(
        r"(?:comment|community|subreddit|participation|activity)[^.\n]{0,30}?"
        r"(?P<count>\d+)\s*(?:prior\s+|minimum\s+|at\s+least\s+)?comments?",
        flags=re.IGNORECASE,
    ),
]
TITLE_FORMAT_PATTERNS = [
    re.compile(r"title[^.\n]{0,80}?\[[^]\n]{1,40}\]", flags=re.IGNORECASE),
    re.compile(r"(?:title|post title)[^.\n]{0,80}?(?:must|should|required)", flags=re.IGNORECASE),
]
SCAFFOLD_PHRASE_PATTERNS = {
    "im_curious": [re.compile(r"\bi[' ]?m curious\b", flags=re.IGNORECASE)],
    "for_people_who": [re.compile(r"\bfor people who\b", flags=re.IGNORECASE)],
    "something_else": [re.compile(r"\bsomething else\b", flags=re.IGNORECASE)],
    "what_helped": [re.compile(r"\bwhat helped\b", flags=re.IGNORECASE)],
    "im_interested": [re.compile(r"\bi[' ]?m interested in\b", flags=re.IGNORECASE)],
    "good_starting_point": [re.compile(r"\ba good starting point is\b", flags=re.IGNORECASE)],
    "what_tends_to_help": [re.compile(r"\bwhat tends to help is\b", flags=re.IGNORECASE)],
    "keep_it_simple": [re.compile(r"\bi would keep it simple\b", flags=re.IGNORECASE)],
}
GENERIC_POLISH_PATTERNS = [
    re.compile(r"\b(i hope this helps|ultimately|in summary|at its core)\b", flags=re.IGNORECASE),
    re.compile(r"\b(great question|thanks for sharing|you[' ]?re absolutely right)\b", flags=re.IGNORECASE),
    re.compile(r"\b(in my experience|what helped me|i[' ]?ve noticed that)\b", flags=re.IGNORECASE),
]
ODDLY_SPECIFIC_PATTERNS = {
    "vowels_or_rhythm": [
        re.compile(r"\bvowels? or rhythm (?:drift|change)\b", flags=re.IGNORECASE),
        re.compile(r"\bcompare where the vowels? or rhythm\b", flags=re.IGNORECASE),
    ],
    "micro_pronunciation_jargon": [
        re.compile(r"\bphoneme-level\b", flags=re.IGNORECASE),
        re.compile(r"\bprosod(?:y|ic)\b", flags=re.IGNORECASE),
        re.compile(r"\bverbal fluency\b", flags=re.IGNORECASE),
        re.compile(r"\bsegmentals?\b", flags=re.IGNORECASE),
    ],
    "coached_comparison_frame": [
        re.compile(r"\bcompare where\b", flags=re.IGNORECASE),
        re.compile(r"\bnotice where\b.*\b(drifts?|changes?|breaks down)\b", flags=re.IGNORECASE),
    ],
}
CASUAL_REDDIT_WORDS = {
    "sound",
    "sounds",
    "part",
    "bit",
    "thing",
    "line",
    "short",
    "small",
    "hard",
    "easy",
    "wrong",
    "off",
    "good",
    "better",
    "again",
    "still",
    "just",
    "really",
    "maybe",
    "also",
    "now",
}


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("Config file must contain a JSON object.")
    return data


def load_env_file(path: Path) -> None:
    if not path.exists() or not path.is_file():
        return
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key in os.environ:
            continue
        value = value.strip().strip("'").strip('"')
        os.environ[key] = value


class RequestBudget:
    def __init__(self, limit: int) -> None:
        self.limit = max(1, limit)
        self.used = 0

    def consume(self, cost: int = 1) -> bool:
        if self.used + cost > self.limit:
            return False
        self.used += cost
        return True

    def remaining(self) -> int:
        return max(0, self.limit - self.used)


def stable_slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "item"


def read_json_file(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def write_json_file(path: Path, payload: dict[str, Any]) -> None:
    ensure_parent(path)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def is_fresh(timestamp: str, ttl_sec: int) -> bool:
    parsed = iso_to_datetime(timestamp)
    if parsed is None:
        return False
    age = datetime.now(timezone.utc) - parsed
    return age.total_seconds() <= ttl_sec


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def epoch_to_iso(ts: float | int | None) -> str | None:
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def iso_to_datetime(value: str) -> datetime | None:
    if not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def fetch_json(
    url: str,
    timeout_sec: int = DEFAULT_HTTP_TIMEOUT_SEC,
    retries: int = DEFAULT_HTTP_RETRIES,
) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )

    last_error: Exception | None = None
    for attempt in range(max(1, retries)):
        try:
            with urllib.request.urlopen(request, timeout=timeout_sec) as response:  # noqa: S310
                payload = response.read().decode("utf-8", errors="replace")
            data = json.loads(payload)
            if not isinstance(data, dict):
                raise ValueError(f"Unexpected response shape for URL: {url}")
            return data
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
            last_error = exc
            if attempt + 1 >= max(1, retries):
                break
            time.sleep(0.4 * (attempt + 1))

    raise RuntimeError(f"Failed to fetch {url}: {last_error}") from last_error


def cache_file_path(cache_dir: Path, namespace: str, key: str) -> Path:
    return cache_dir / namespace / f"{stable_slug(key)}.json"


def fetch_json_cached(
    *,
    url: str,
    cache_dir: Path,
    namespace: str,
    cache_key: str,
    ttl_sec: int,
    budget: RequestBudget | None,
    network_warnings: list[str],
    timeout_sec: int = DEFAULT_HTTP_TIMEOUT_SEC,
    retries: int = DEFAULT_HTTP_RETRIES,
) -> dict[str, Any]:
    cache_path = cache_file_path(cache_dir, namespace, cache_key)
    cached_payload = read_json_file(cache_path)
    cached_at = str(cached_payload.get("cached_at") or "")
    if cached_payload and is_fresh(cached_at, ttl_sec):
        data = cached_payload.get("data")
        if isinstance(data, dict):
            return data

    if budget is not None and not budget.consume():
        network_warnings.append(f"budget:{namespace}:{cache_key}: skipped because HTTP budget was exhausted")
        data = cached_payload.get("data")
        if isinstance(data, dict):
            return data
        raise RuntimeError(f"HTTP budget exhausted before fetching {url}")

    data = fetch_json(url, timeout_sec=timeout_sec, retries=retries)
    write_json_file(
        cache_path,
        {
            "cached_at": now_iso(),
            "url": url,
            "data": data,
        },
    )
    return data


def strip_html(text: str) -> str:
    without_tags = re.sub(r"<[^>]+>", " ", text)
    return html.unescape(without_tags)


def normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def parse_numeric_token(raw: str) -> int | None:
    token = raw.strip().lower()
    if token.isdigit():
        return int(token)
    return NUMBER_WORDS.get(token)


def unit_to_days(count: int, unit: str) -> int:
    unit_lower = unit.lower()
    if unit_lower.startswith("day"):
        return count
    if unit_lower.startswith("week"):
        return count * 7
    if unit_lower.startswith("month"):
        return count * 30
    if unit_lower.startswith("year"):
        return count * 365
    return count


def tokenize(text: str) -> set[str]:
    return set(WORD_RE.findall(text.lower()))


def normalize_signal_token(token: str) -> str:
    normalized = token.strip().lower()
    if len(normalized) > 4 and normalized.endswith("ing"):
        normalized = normalized[:-3]
    elif len(normalized) > 4 and normalized.endswith("ers"):
        normalized = normalized[:-1]
    elif len(normalized) > 3 and normalized.endswith("ed"):
        normalized = normalized[:-2]
    elif len(normalized) > 3 and normalized.endswith("es"):
        normalized = normalized[:-2]
    elif len(normalized) > 3 and normalized.endswith("s"):
        normalized = normalized[:-1]
    return normalized


def signal_tokens(text: str) -> set[str]:
    return {
        normalize_signal_token(token)
        for token in WORD_RE.findall(text.lower())
        if normalize_signal_token(token) and normalize_signal_token(token) not in STOPWORDS
    }


def phrase_match_score(text_lower: str, text_tokens: set[str], phrase: str) -> float:
    phrase_lower = phrase.strip().lower()
    if not phrase_lower:
        return 0.0
    if phrase_lower in text_lower:
        return 1.0

    phrase_tokens = signal_tokens(phrase_lower)
    if not phrase_tokens:
        return 0.0

    overlap = len(phrase_tokens & text_tokens) / len(phrase_tokens)
    if overlap >= 0.75:
        return 0.8
    if overlap >= 0.5:
        return 0.45
    return 0.0


def count_signal_matches(text: str, phrases: list[str]) -> tuple[int, float]:
    text_lower = text.lower()
    text_tokens = signal_tokens(text_lower)
    strong_matches = 0
    score_total = 0.0
    for phrase in phrases:
        score = phrase_match_score(text_lower, text_tokens, phrase)
        score_total += score
        if score >= 0.75:
            strong_matches += 1
    return strong_matches, round(score_total, 3)


def list_of_strings(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def dict_of_ints(value: Any) -> dict[str, int]:
    if not isinstance(value, dict):
        return {}
    result: dict[str, int] = {}
    for key, item in value.items():
        normalized_key = str(key).strip().lower()
        if not normalized_key:
            continue
        try:
            result[normalized_key] = int(item)
        except (TypeError, ValueError):
            continue
    return result


def build_posting_account(payload: dict[str, Any]) -> PostingAccount:
    return PostingAccount(
        username=str(payload.get("username") or ""),
        account_created_at=str(payload.get("account_created_at") or ""),
        account_age_days=(int(payload["account_age_days"]) if payload.get("account_age_days") is not None else None),
        combined_karma=(int(payload["combined_karma"]) if payload.get("combined_karma") is not None else None),
        link_karma=(int(payload["link_karma"]) if payload.get("link_karma") is not None else None),
        comment_karma=(int(payload["comment_karma"]) if payload.get("comment_karma") is not None else None),
        prior_subreddit_comments=(
            int(payload["prior_subreddit_comments"]) if payload.get("prior_subreddit_comments") is not None else None
        ),
        prior_subreddit_posts=(
            int(payload["prior_subreddit_posts"]) if payload.get("prior_subreddit_posts") is not None else None
        ),
        prior_subreddit_comments_map=dict_of_ints(payload.get("prior_subreddit_comments_by_subreddit")),
        prior_subreddit_posts_map=dict_of_ints(payload.get("prior_subreddit_posts_by_subreddit")),
    )


def build_personas(config: dict[str, Any], default_account: PostingAccount) -> list[PersonaProfile]:
    raw_personas = config.get("personas")
    personas: list[PersonaProfile] = []
    if isinstance(raw_personas, list):
        for idx, raw in enumerate(raw_personas):
            if not isinstance(raw, dict):
                continue
            key = str(raw.get("key") or raw.get("name") or f"persona-{idx+1}").strip()
            if not key:
                continue
            account_payload = raw.get("posting_account") if isinstance(raw.get("posting_account"), dict) else {}
            personas.append(
                PersonaProfile(
                    key=key,
                    display_name=str(raw.get("display_name") or key),
                    voice=str(raw.get("voice") or "helpful community member"),
                    affiliation=str(raw.get("affiliation") or "affiliated"),
                    founder_context=bool(raw.get("founder_context", False)),
                    preferred_subreddits=list_of_strings(raw.get("preferred_subreddits")),
                    avoid_subreddits=list_of_strings(raw.get("avoid_subreddits")),
                    topical_keywords=list_of_strings(raw.get("topical_keywords")),
                    posting_account=build_posting_account(account_payload) if account_payload else default_account,
                )
            )
    if personas:
        return personas
    return [
        PersonaProfile(
            key="default",
            display_name="Default",
            voice="helpful community member",
            affiliation="affiliated",
            founder_context=False,
            preferred_subreddits=[],
            avoid_subreddits=[],
            topical_keywords=[],
            posting_account=default_account,
        )
    ]


def build_post_item(child_data: dict[str, Any], subreddit: str) -> dict[str, Any]:
    title = str(child_data.get("title") or "")
    body = str(child_data.get("selftext") or "")
    text = (title + "\n\n" + body).strip()
    permalink = str(child_data.get("permalink") or "")
    return {
        "source": "subreddit_new",
        "kind": "post",
        "subreddit": subreddit,
        "id": str(child_data.get("id") or ""),
        "author": str(child_data.get("author") or ""),
        "title": title,
        "text": text,
        "permalink": f"https://www.reddit.com{permalink}" if permalink else "",
        "created_utc": child_data.get("created_utc"),
        "created_at": epoch_to_iso(child_data.get("created_utc")),
        "removed_by_category": child_data.get("removed_by_category"),
        "banned_by": child_data.get("banned_by"),
        "mod_reason_by": child_data.get("mod_reason_by"),
        "collapsed_reason": child_data.get("collapsed_reason"),
        "collapsed_reason_code": child_data.get("collapsed_reason_code"),
    }


def build_comment_item(child_data: dict[str, Any], subreddit: str) -> dict[str, Any]:
    body = str(child_data.get("body") or "")
    permalink = str(child_data.get("permalink") or "")
    return {
        "source": "subreddit_comments",
        "kind": "comment",
        "subreddit": subreddit,
        "id": str(child_data.get("id") or ""),
        "author": str(child_data.get("author") or ""),
        "title": "",
        "text": body,
        "permalink": f"https://www.reddit.com{permalink}" if permalink else "",
        "created_utc": child_data.get("created_utc"),
        "created_at": epoch_to_iso(child_data.get("created_utc")),
        "removed_by_category": child_data.get("removed_by_category"),
        "banned_by": child_data.get("banned_by"),
        "mod_reason_by": child_data.get("mod_reason_by"),
        "collapsed_reason": child_data.get("collapsed_reason"),
        "collapsed_reason_code": child_data.get("collapsed_reason_code"),
    }


def load_runtime_state(path: Path) -> dict[str, Any]:
    state = read_json_file(path)
    seen = state.get("seen_permalinks")
    if not isinstance(seen, list):
        seen = []
    state["seen_permalinks"] = [str(item) for item in seen if str(item).strip()]
    return state


def save_runtime_state(path: Path, state: dict[str, Any]) -> None:
    write_json_file(path, state)


def filter_new_items(items: list[dict[str, Any]], seen_permalinks: set[str]) -> list[dict[str, Any]]:
    if not seen_permalinks:
        return items
    fresh: list[dict[str, Any]] = []
    for item in items:
        permalink = str(item.get("permalink") or "")
        if permalink and permalink in seen_permalinks:
            continue
        fresh.append(item)
    return fresh


def update_seen_permalinks(state: dict[str, Any], candidates: list[dict[str, Any]], max_seen: int = 3000) -> None:
    existing = [str(item) for item in state.get("seen_permalinks") or [] if str(item).strip()]
    merged: list[str] = []
    seen: set[str] = set()
    for permalink in [str(candidate.get("permalink") or "") for candidate in candidates] + existing:
        if not permalink or permalink in seen:
            continue
        seen.add(permalink)
        merged.append(permalink)
        if len(merged) >= max_seen:
            break
    state["seen_permalinks"] = merged
    state["updated_at"] = now_iso()


def extract_children(payload: dict[str, Any]) -> list[dict[str, Any]]:
    data = payload.get("data")
    if not isinstance(data, dict):
        return []
    children = data.get("children")
    if not isinstance(children, list):
        return []
    result: list[dict[str, Any]] = []
    for child in children:
        if not isinstance(child, dict):
            continue
        child_data = child.get("data")
        if isinstance(child_data, dict):
            result.append(child_data)
    return result


def build_subreddit_candidate(child_data: dict[str, Any]) -> dict[str, Any]:
    display_name = str(child_data.get("display_name") or "")
    public_description = normalize_whitespace(str(child_data.get("public_description") or ""))
    title = normalize_whitespace(str(child_data.get("title") or ""))
    description = normalize_whitespace(str(child_data.get("description") or ""))
    subscribers = child_data.get("subscribers")
    try:
        subscribers_count = int(subscribers)
    except (TypeError, ValueError):
        subscribers_count = 0

    return {
        "subreddit": display_name,
        "title": title,
        "public_description": public_description,
        "description": description,
        "subscribers": subscribers_count,
        "url": f"https://www.reddit.com/r/{display_name}/" if display_name else "",
        "over18": bool(child_data.get("over18") or False),
    }


def run_parallel_tasks(
    tasks: list[tuple[str, str, Any]],
    fn: Any,
    max_workers: int = DEFAULT_CONCURRENCY,
) -> tuple[dict[tuple[str, str], Any], list[str]]:
    results: dict[tuple[str, str], Any] = {}
    errors: list[str] = []
    if not tasks:
        return results, errors

    worker_count = max(1, min(max_workers, len(tasks)))
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        future_map = {
            executor.submit(fn, key, label, payload): (key, label)
            for key, label, payload in tasks
        }
        for future in as_completed(future_map):
            key, label = future_map[future]
            try:
                results[(key, label)] = future.result()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{key}:{label}: {exc}")
                results[(key, label)] = None
    return results, errors


def collect_subreddit_items(
    subreddit: str,
    posts_limit: int,
    comments_limit: int,
    *,
    cache_dir: Path,
    cache_ttl_sec: int,
    budget: RequestBudget | None,
    network_warnings: list[str],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []

    posts_url = f"https://www.reddit.com/r/{subreddit}/new.json?limit={posts_limit}&raw_json=1"
    comments_url = f"https://www.reddit.com/r/{subreddit}/comments.json?limit={comments_limit}&raw_json=1"

    posts_payload = fetch_json_cached(
        url=posts_url,
        cache_dir=cache_dir,
        namespace="subreddit-new",
        cache_key=f"{subreddit}-{posts_limit}",
        ttl_sec=cache_ttl_sec,
        budget=budget,
        network_warnings=network_warnings,
    )
    for child_data in extract_children(posts_payload):
        items.append(build_post_item(child_data, subreddit))

    comments_payload = fetch_json_cached(
        url=comments_url,
        cache_dir=cache_dir,
        namespace="subreddit-comments",
        cache_key=f"{subreddit}-{comments_limit}",
        ttl_sec=cache_ttl_sec,
        budget=budget,
        network_warnings=network_warnings,
    )
    for child_data in extract_children(comments_payload):
        items.append(build_comment_item(child_data, subreddit))

    return items


def collect_search_items(
    query: str,
    search_limit: int,
    *,
    cache_dir: Path,
    cache_ttl_sec: int,
    budget: RequestBudget | None,
    network_warnings: list[str],
) -> list[dict[str, Any]]:
    encoded = urllib.parse.quote(query)
    url = f"https://www.reddit.com/search.json?q={encoded}&sort=new&limit={search_limit}&raw_json=1"
    items: list[dict[str, Any]] = []
    payload = fetch_json_cached(
        url=url,
        cache_dir=cache_dir,
        namespace="search",
        cache_key=f"{query}-{search_limit}",
        ttl_sec=cache_ttl_sec,
        budget=budget,
        network_warnings=network_warnings,
    )
    for child_data in extract_children(payload):
        subreddit = str(child_data.get("subreddit") or "")
        items.append(build_post_item(child_data, subreddit=subreddit))
    return items


def collect_subreddit_search_results(
    query: str,
    limit: int,
    *,
    cache_dir: Path,
    cache_ttl_sec: int,
    budget: RequestBudget | None,
    network_warnings: list[str],
) -> list[dict[str, Any]]:
    encoded = urllib.parse.quote(query)
    url = f"https://www.reddit.com/subreddits/search.json?q={encoded}&limit={limit}&raw_json=1"
    items: list[dict[str, Any]] = []
    payload = fetch_json_cached(
        url=url,
        cache_dir=cache_dir,
        namespace="discover",
        cache_key=f"{query}-{limit}",
        ttl_sec=cache_ttl_sec,
        budget=budget,
        network_warnings=network_warnings,
    )
    for child_data in extract_children(payload):
        items.append(build_subreddit_candidate(child_data))
    return items


def fetch_subreddit_preflight_source(
    subreddit: str,
    *,
    cache_dir: Path,
    rules_cache_ttl_sec: int,
    budget: RequestBudget | None,
    network_warnings: list[str],
) -> dict[str, Any]:
    about_url = f"https://www.reddit.com/r/{subreddit}/about.json"
    rules_url = f"https://www.reddit.com/r/{subreddit}/about/rules.json"

    about_payload = fetch_json_cached(
        url=about_url,
        cache_dir=cache_dir,
        namespace="about",
        cache_key=subreddit,
        ttl_sec=rules_cache_ttl_sec,
        budget=budget,
        network_warnings=network_warnings,
    )
    rules_payload = fetch_json_cached(
        url=rules_url,
        cache_dir=cache_dir,
        namespace="rules",
        cache_key=subreddit,
        ttl_sec=rules_cache_ttl_sec,
        budget=budget,
        network_warnings=network_warnings,
    )

    about = about_payload.get("data") if isinstance(about_payload.get("data"), dict) else {}
    rules = rules_payload.get("rules") if isinstance(rules_payload.get("rules"), list) else []

    rule_texts: list[str] = []
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        short_name = normalize_whitespace(str(rule.get("short_name") or ""))
        description = normalize_whitespace(
            strip_html(str(rule.get("description_html") or rule.get("description") or ""))
        )
        if short_name:
            rule_texts.append(short_name)
        if description:
            rule_texts.append(description)

    supplemental_texts = [
        normalize_whitespace(strip_html(str(about.get("submit_text_html") or ""))),
        normalize_whitespace(str(about.get("public_description") or "")),
        normalize_whitespace(str(about.get("description") or "")),
        normalize_whitespace(str(about.get("title") or "")),
    ]

    combined_text = "\n".join(part for part in [*rule_texts, *supplemental_texts] if part)

    return {
        "subreddit": subreddit,
        "rules": rules,
        "about": about,
        "rule_texts": rule_texts,
        "combined_text": combined_text,
    }


def detect_account_age_requirement(text: str) -> tuple[int | None, str]:
    for pattern in ACCOUNT_AGE_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        count = parse_numeric_token(match.group("count"))
        if count is None:
            continue
        return unit_to_days(count, match.group("unit")), normalize_whitespace(match.group(0))
    return None, ""


def detect_karma_requirement(text: str) -> tuple[int | None, str]:
    for pattern in KARMA_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        return int(match.group("count")), normalize_whitespace(match.group(0))
    return None, ""


def detect_comment_requirement(text: str) -> tuple[int | None, str]:
    for pattern in COMMENT_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        return int(match.group("count")), normalize_whitespace(match.group(0))
    if re.search(r"\b(comment first|prior comment|community participation|participation required|activity required)\b", text, flags=re.IGNORECASE):
        return 1, "Community participation required before posting"
    return None, ""


def detect_title_requirement(texts: list[str]) -> str:
    for text in texts:
        normalized = normalize_whitespace(text)
        if not normalized:
            continue
        if any(pattern.search(normalized) for pattern in TITLE_FORMAT_PATTERNS):
            return normalized
    return ""


def detect_disclosure_requirement(texts: list[str]) -> str:
    for text in texts:
        normalized = normalize_whitespace(text)
        if not normalized:
            continue
        if re.search(r"\b(disclose|disclosure|affiliate|affiliation|self[- ]promo|self promotion|promotion)\b", normalized, flags=re.IGNORECASE):
            return normalized
    return ""


def detect_promo_restriction(texts: list[str]) -> tuple[bool, str]:
    for text in texts:
        normalized = normalize_whitespace(text)
        if not normalized:
            continue
        if re.search(
            r"\b(no advertising|no ads|no self[- ]promo|no promotion|no spam|contact the moderators|modmail)\b",
            normalized,
            flags=re.IGNORECASE,
        ):
            return True, normalized
    return False, ""


def build_discovery_queries(
    audience_keywords: list[str],
    pain_points: list[str],
    solution_keywords: list[str],
    seed_queries: list[str],
) -> list[str]:
    queries: list[str] = []
    for phrase in seed_queries:
        if phrase.strip():
            queries.append(phrase.strip())

    for phrase in audience_keywords[:5]:
        if phrase.strip():
            queries.append(phrase.strip())

    for phrase in pain_points[:4]:
        if phrase.strip():
            queries.append(phrase.strip())

    for phrase in solution_keywords[:4]:
        if phrase.strip():
            queries.append(phrase.strip())

    seen: set[str] = set()
    deduped: list[str] = []
    for query in queries:
        lowered = query.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        deduped.append(query)
    return deduped


def score_discovery_candidate(
    candidate: dict[str, Any],
    audience_keywords: list[str],
    pain_points: list[str],
    solution_keywords: list[str],
    preflight: dict[str, Any],
) -> dict[str, Any]:
    text = " ".join(
        [
            str(candidate.get("subreddit") or ""),
            str(candidate.get("title") or ""),
            str(candidate.get("public_description") or ""),
            str(candidate.get("description") or ""),
            " ".join(str(note) for note in preflight.get("rule_notes") or []),
        ]
    )

    audience_hits, audience_signal = count_signal_matches(text, audience_keywords)
    pain_hits, pain_signal = count_signal_matches(text, pain_points)
    solution_hits, solution_signal = count_signal_matches(text, solution_keywords)

    subscribers = int(candidate.get("subscribers") or 0)
    reach_score = min(1.0, subscribers / 250000)

    posting_risk = str(preflight.get("posting_risk") or "high")
    if posting_risk == "low":
        policy_score = 1.0
    elif posting_risk == "medium":
        policy_score = 0.55
    else:
        policy_score = 0.2

    audience_score = min(1.0, (audience_hits * 0.22) + (audience_signal * 0.18))
    pain_score = min(1.0, (pain_hits * 0.2) + (pain_signal * 0.18))
    solution_score = min(1.0, (solution_hits * 0.22) + (solution_signal * 0.18))
    overall_score = (
        (audience_score * 0.35)
        + (pain_score * 0.2)
        + (solution_score * 0.2)
        + (reach_score * 0.1)
        + (policy_score * 0.15)
    )

    rationale: list[str] = []
    if audience_signal:
        rationale.append(f"Audience fit from {audience_hits} strong and {audience_signal:.2f} total audience signals.")
    if pain_signal:
        rationale.append(f"Pain fit from {pain_hits} strong and {pain_signal:.2f} total pain signals.")
    if solution_signal:
        rationale.append(f"Solution fit from {solution_hits} strong and {solution_signal:.2f} total solution signals.")
    if reach_score >= 0.5:
        rationale.append(f"Meaningful reach with about {subscribers} subscribers.")
    if posting_risk != "low":
        rationale.append(f"Policy risk is {posting_risk}, so discovery fit may not mean posting fit.")
    if not rationale:
        rationale.append("Weak text match; candidate surfaced mostly from search recall.")

    return {
        "audience_score": round(audience_score, 3),
        "pain_score": round(pain_score, 3),
        "solution_score": round(solution_score, 3),
        "reach_score": round(reach_score, 3),
        "policy_score": round(policy_score, 3),
        "overall_score": round(overall_score, 3),
        "rationale": rationale,
    }


def run_discovery(
    discovery: DiscoverySettings,
    pain_points: list[str],
    account: PostingAccount,
    runtime: RunStateSettings,
) -> dict[str, Any]:
    audience_keywords = list_of_strings(discovery.audience_keywords or [])
    solution_keywords = list_of_strings(discovery.solution_keywords or [])
    seed_queries = list_of_strings(discovery.seed_queries or [])
    exclude_subreddits = {sub.lower() for sub in list_of_strings(discovery.exclude_subreddits or [])}

    queries = build_discovery_queries(
        audience_keywords=audience_keywords,
        pain_points=pain_points,
        solution_keywords=solution_keywords,
        seed_queries=seed_queries,
    )

    cache_dir = Path(runtime.cache_dir)
    budget = RequestBudget(runtime.http_budget)
    network_warnings: list[str] = []

    def discover_task(_: str, label: str, payload: tuple[str, int]) -> list[dict[str, Any]]:
        query, limit = payload
        return collect_subreddit_search_results(
            query,
            limit=limit,
            cache_dir=cache_dir,
            cache_ttl_sec=runtime.cache_ttl_sec,
            budget=budget,
            network_warnings=network_warnings,
        )

    raw_candidates: list[dict[str, Any]] = []
    discover_tasks = [
        ("discover", query, (query, min(discovery.max_subreddits, 25)))
        for query in queries
        if query.strip()
    ]
    task_results, discovery_errors = run_parallel_tasks(discover_tasks, discover_task)
    for _, query, _ in discover_tasks:
        result = task_results.get(("discover", query))
        if isinstance(result, list):
            raw_candidates.extend(result)

    deduped: dict[str, dict[str, Any]] = {}

    for candidate in raw_candidates:
        subreddit = str(candidate.get("subreddit") or "").strip()
        subreddit_key = subreddit.lower()
        if not subreddit or subreddit_key in exclude_subreddits:
            continue
        existing = deduped.get(subreddit_key)
        if existing is None or int(candidate.get("subscribers") or 0) > int(existing.get("subscribers") or 0):
            deduped[subreddit_key] = candidate

    ranked_candidates = sorted(
        deduped.values(),
        key=lambda candidate: int(candidate.get("subscribers") or 0),
        reverse=True,
    )[: runtime.shortlist_limit]
    preflight_sources, preflight_errors = fetch_preflight_map(
        [str(candidate.get("subreddit") or "") for candidate in ranked_candidates],
        cache_dir=cache_dir,
        rules_cache_ttl_sec=runtime.rules_cache_ttl_sec,
        budget=budget,
        network_warnings=network_warnings,
    )

    ranked: list[dict[str, Any]] = []
    for candidate in ranked_candidates:
        subreddit_key = str(candidate.get("subreddit") or "").lower()
        subreddit = str(candidate.get("subreddit") or "")
        preflight = build_subreddit_preflight(
            subreddit=subreddit,
            account=account,
            source=preflight_sources.get(subreddit_key),
        )
        scores = score_discovery_candidate(
            candidate=candidate,
            audience_keywords=audience_keywords,
            pain_points=pain_points,
            solution_keywords=solution_keywords,
            preflight=preflight,
        )
        if float(scores["overall_score"]) < discovery.min_score:
            continue
        ranked.append(
            {
                **candidate,
                "discovery_scores": scores,
                "subreddit_preflight": preflight,
                "posting_risk": preflight.get("posting_risk"),
            }
        )

    ranked.sort(
        key=lambda item: (
            float(item["discovery_scores"]["overall_score"]),
            int(item.get("subscribers") or 0),
        ),
        reverse=True,
    )

    return {
        "generated_at": now_iso(),
        "queries": queries,
        "budget_used": budget.used,
        "budget_limit": budget.limit,
        "network_warnings": network_warnings + discovery_errors + preflight_errors,
        "matches": ranked[: discovery.max_subreddits],
    }


def account_age_days(account: PostingAccount) -> int | None:
    if account.account_age_days is not None:
        return account.account_age_days
    created_at = iso_to_datetime(account.account_created_at)
    if created_at is None:
        return None
    delta = datetime.now(timezone.utc) - created_at
    return max(0, int(delta.total_seconds() // 86400))


def combined_karma(account: PostingAccount) -> int | None:
    if account.combined_karma is not None:
        return account.combined_karma
    values = [value for value in [account.link_karma, account.comment_karma] if value is not None]
    if not values:
        return None
    return sum(values)


def subreddit_comment_count(account: PostingAccount, subreddit: str) -> int | None:
    normalized = subreddit.strip().lower()
    if normalized and account.prior_subreddit_comments_map and normalized in account.prior_subreddit_comments_map:
        return account.prior_subreddit_comments_map[normalized]
    return account.prior_subreddit_comments


def subreddit_post_count(account: PostingAccount, subreddit: str) -> int | None:
    normalized = subreddit.strip().lower()
    if normalized and account.prior_subreddit_posts_map and normalized in account.prior_subreddit_posts_map:
        return account.prior_subreddit_posts_map[normalized]
    return account.prior_subreddit_posts


def build_fallback_plan(
    subreddit: str,
    age_required_days: int | None,
    comment_required: int | None,
    promo_restricted: bool,
    age_known_days: int | None,
    known_comment_count: int | None,
    known_post_count: int | None,
    assumptions: list[str],
) -> list[str]:
    fallback: list[str] = []
    if comment_required is not None:
        remaining_comments = max(0, comment_required - (known_comment_count or 0))
        if known_comment_count is None:
            fallback.append(
                f"Comment-first warmup plan: build about {comment_required} helpful comment(s) in r/{subreddit} before any submission."
            )
        elif remaining_comments > 0:
            fallback.append(
                f"Comment-first warmup plan: add about {remaining_comments} more helpful comment(s) in r/{subreddit} before any submission."
            )
        else:
            fallback.append(f"Recent comment volume in r/{subreddit} looks sufficient; keep engaging naturally before posting.")
    elif any("comment" in assumption.lower() or "participation" in assumption.lower() for assumption in assumptions):
        fallback.append(
            f"Comment-first warmup plan: establish recent participation in r/{subreddit} before posting."
        )

    if known_comment_count == 0 and known_post_count == 0:
        fallback.append(
            f"Pre-warm the account in r/{subreddit}: leave 2-3 genuinely useful comments across recent threads before posting anything promotional."
        )

    if age_required_days is not None:
        if age_known_days is not None and age_known_days < age_required_days:
            wait_days = age_required_days - age_known_days
            fallback.append(f"Wait until the account is at least {age_required_days} days old (about {wait_days} more day(s)).")
        else:
            fallback.append(f"Verify the account is at least {age_required_days} days old before posting.")

    if promo_restricted:
        fallback.append(f"Use an alternate subreddit or keep the in-thread response advice-only for r/{subreddit}.")

    fallback.append(f"Ask moderators for pre-clearance in r/{subreddit} if the rules remain ambiguous.")
    return fallback


def build_subreddit_preflight(
    subreddit: str,
    account: PostingAccount,
    source: dict[str, Any] | None,
) -> dict[str, Any]:
    if source is None:
        return {
            "status": "unavailable",
            "assumptions": ["Could not fetch subreddit rules or posting guidance."],
            "posting_risk": "high",
            "posting_risk_reason": "Rules could not be loaded, so posting safety is unknown.",
            "eligibility": {
                "account_age_days_required": None,
                "karma_required": None,
                "prior_comments_required": None,
                "title_format_requirement": "",
                "disclosure_requirement": "",
                "promo_restricted": None,
            },
            "fallback_plan": [
                f"Do not recommend posting in r/{subreddit} until the rules are checked manually.",
                f"Ask moderators for pre-clearance in r/{subreddit}.",
            ],
            "rule_notes": [],
        }

    rule_texts = list(source.get("rule_texts") or [])
    combined_text = str(source.get("combined_text") or "")

    age_required_days, age_note = detect_account_age_requirement(combined_text)
    karma_required, karma_note = detect_karma_requirement(combined_text)
    prior_comments_required, comments_note = detect_comment_requirement(combined_text)
    title_requirement = detect_title_requirement(rule_texts)
    disclosure_requirement = detect_disclosure_requirement(rule_texts)
    promo_restricted, promo_note = detect_promo_restriction(rule_texts)

    assumptions: list[str] = []
    rule_notes: list[str] = []
    if age_note:
        rule_notes.append(age_note)
    if karma_note:
        rule_notes.append(karma_note)
    if comments_note:
        rule_notes.append(comments_note)
    if promo_note:
        rule_notes.append(promo_note)
    if title_requirement:
        rule_notes.append(title_requirement)
    if disclosure_requirement and disclosure_requirement not in rule_notes:
        rule_notes.append(disclosure_requirement)

    risk = "low"
    risk_reason = "No explicit account-age or participation blocker detected in fetched rules."

    known_age_days = account_age_days(account)
    known_comment_count = subreddit_comment_count(account, subreddit)
    known_post_count = subreddit_post_count(account, subreddit)
    if age_required_days is not None:
        if known_age_days is None:
            assumptions.append(f"Rule suggests account age threshold of about {age_required_days} day(s), but account age is unknown.")
            risk = "high"
            risk_reason = "Account age requirement may exist and the posting account age is unknown."
        elif known_age_days < age_required_days:
            assumptions.append(f"Posting account is about {known_age_days} day(s) old vs required {age_required_days}.")
            risk = "high"
            risk_reason = "Posting account appears younger than the subreddit requirement."
        else:
            assumptions.append(f"Posting account age appears to satisfy the {age_required_days}-day rule.")

    known_karma = combined_karma(account)
    if karma_required is not None:
        if known_karma is None:
            assumptions.append(f"Rule suggests at least {karma_required} karma, but account karma is unknown.")
            if risk == "low":
                risk = "high"
                risk_reason = "Karma requirement may exist and the posting account karma is unknown."
        elif known_karma < karma_required:
            assumptions.append(f"Posting account has about {known_karma} combined karma vs required {karma_required}.")
            risk = "high"
            risk_reason = "Posting account appears below the subreddit karma requirement."
        else:
            assumptions.append(f"Posting account karma appears to satisfy the {karma_required}-karma rule.")

    if prior_comments_required is not None:
        if known_comment_count is None:
            assumptions.append(
                f"Rule suggests at least {prior_comments_required} prior subreddit comment(s), but recent participation is unknown."
            )
            if risk == "low":
                risk = "high"
                risk_reason = "Prior-comment requirement may exist and subreddit participation is unknown."
        elif known_comment_count < prior_comments_required:
            assumptions.append(
                f"Posting account has {known_comment_count} prior subreddit comment(s) vs required {prior_comments_required}."
            )
            risk = "high"
            risk_reason = "Posting account appears below the subreddit participation threshold."
        else:
            assumptions.append(
                f"Posting account participation appears to satisfy the {prior_comments_required}-comment threshold."
            )

    if promo_restricted:
        assumptions.append("Fetched rules indicate advertising, promotion, or resource-sharing restrictions.")
        if risk == "low":
            risk = "medium"
            risk_reason = "Posting may be allowed only as advice-first or with moderator approval."

    if title_requirement:
        assumptions.append("A title-format rule appears to exist and should be checked before submission.")
        if risk == "low":
            risk = "medium"
            risk_reason = "Posting requires subreddit-specific title formatting."

    if disclosure_requirement:
        assumptions.append("Rules mention disclosure or self-promo handling; keep affiliation explicit.")
        if risk == "low":
            risk = "medium"
            risk_reason = "Posting may require explicit disclosure or extra moderator caution."

    if not assumptions:
        assumptions.append("No explicit account-eligibility requirement was detected from the fetched rules snapshot.")

    return {
        "status": "ok",
        "assumptions": assumptions,
        "posting_risk": risk,
        "posting_risk_reason": risk_reason,
        "eligibility": {
            "account_age_days_required": age_required_days,
            "karma_required": karma_required,
            "prior_comments_required": prior_comments_required,
            "known_prior_comments": known_comment_count,
            "known_prior_posts": known_post_count,
            "title_format_requirement": title_requirement,
            "disclosure_requirement": disclosure_requirement,
            "promo_restricted": promo_restricted,
        },
        "fallback_plan": build_fallback_plan(
            subreddit=subreddit,
            age_required_days=age_required_days,
            comment_required=prior_comments_required,
            promo_restricted=promo_restricted,
            age_known_days=known_age_days,
            known_comment_count=known_comment_count,
            known_post_count=known_post_count,
            assumptions=assumptions,
        ),
        "rule_notes": rule_notes[:6],
    }


def route_persona_for_candidate(
    *,
    item: dict[str, Any],
    decision: str,
    product_name: str,
    preflight_source_map: dict[str, dict[str, Any] | None],
    personas: list[PersonaProfile],
) -> dict[str, Any]:
    subreddit = str(item.get("subreddit") or "")
    subreddit_lower = subreddit.lower()
    text = " ".join(
        [
            str(item.get("title") or ""),
            str(item.get("text") or ""),
        ]
    )

    ranked: list[dict[str, Any]] = []
    for persona in personas:
        account = persona.posting_account or PostingAccount()
        if persona.avoid_subreddits and subreddit_lower in {sub.lower() for sub in persona.avoid_subreddits}:
            ranked.append(
                {
                    "persona": persona.key,
                    "eligible": False,
                    "score": -1.0,
                    "reason": f"{persona.display_name} is configured to avoid r/{subreddit}.",
                    "voice": persona.voice,
                    "affiliation": persona.affiliation,
                }
            )
            continue

        preflight = build_subreddit_preflight(
            subreddit=subreddit,
            account=account,
            source=preflight_source_map.get(subreddit_lower),
        )
        risk = str(preflight.get("posting_risk") or "high")
        score = 0.0
        reasons: list[str] = []
        if risk == "low":
            score += 1.0
            reasons.append("low posting risk")
        elif risk == "medium":
            score += 0.35
            reasons.append("medium posting risk")
        else:
            score -= 0.6
            reasons.append("high posting risk")

        preferred = {sub.lower() for sub in (persona.preferred_subreddits or [])}
        if subreddit_lower in preferred:
            score += 0.55
            reasons.append("preferred subreddit")

        topic_hits, topic_signal = count_signal_matches(text, persona.topical_keywords or [])
        if topic_signal > 0:
            score += min(0.5, topic_signal * 0.18)
            reasons.append(f"topic fit {topic_signal:.2f}")

        if decision == "reply_disclosed_mention":
            if persona.founder_context:
                score += 0.3
                reasons.append("founder context fits disclosed mention")
            if persona.affiliation == "community":
                score -= 0.25
                reasons.append("community persona is weaker for disclosed mention")
        else:
            if persona.affiliation == "community":
                score += 0.2
                reasons.append("community-style voice fits advice-first reply")
            if persona.founder_context:
                score -= 0.1
                reasons.append("founder framing is unnecessary for advice-only reply")

        eligible = risk != "high"
        ranked.append(
            {
                "persona": persona.key,
                "display_name": persona.display_name,
                "eligible": eligible,
                "score": round(score, 3),
                "reason": ", ".join(reasons) if reasons else "default fit",
                "voice": persona.voice,
                "affiliation": persona.affiliation,
                "posting_risk": risk,
                "posting_account": {
                    "username": account.username,
                    "combined_karma": combined_karma(account),
                    "account_age_days": account_age_days(account),
                },
            }
        )

    ranked.sort(key=lambda entry: (entry["eligible"], entry["score"]), reverse=True)
    selected = ranked[0] if ranked else None
    return {
        "selected": selected,
        "options": ranked[: min(3, len(ranked))],
    }


def contains_any_phrase(text_lower: str, phrases: list[str]) -> int:
    matches = 0
    for phrase in phrases:
        if phrase and phrase.lower() in text_lower:
            matches += 1
    return matches


def calc_scores(
    item: dict[str, Any],
    keywords: list[str],
    pain_points: list[str],
    relevance_keywords: list[str],
    allow_promo_subs: set[str],
    disallow_promo_subs: set[str],
) -> dict[str, Any]:
    text = str(item.get("text") or "")
    text_lower = text.lower()
    word_count = len(WORD_RE.findall(text_lower))

    pain_hits, pain_signal = count_signal_matches(text, pain_points)
    keyword_hits, keyword_signal = count_signal_matches(text, keywords)
    relevance_hits, relevance_signal = count_signal_matches(text, relevance_keywords)

    has_question = "?" in text
    blocked_intent = any(
        phrase in text_lower
        for phrase in [
            "not looking for an app",
            "don't want an app",
            "do not want an app",
            "no app recommendations",
            "without an app",
            "without ai",
            "not ai",
        ]
    )
    has_real_problem = pain_signal > 0 or has_question

    need_score = min(
        1.0,
        (pain_signal * 0.18) + (0.22 if has_question else 0.0) + (0.2 if word_count >= 40 else 0.0),
    )
    fit_score = min(1.0, (keyword_signal * 0.12) + (relevance_signal * 0.22))
    if blocked_intent:
        fit_score = max(0.0, fit_score - 0.3)

    advice_quality = 0.4
    advice_quality += 0.25 if has_real_problem else 0.0
    advice_quality += 0.2 if word_count >= 40 else 0.0
    advice_quality += 0.15 if word_count >= 80 else 0.0
    advice_quality = min(1.0, advice_quality)

    subreddit = str(item.get("subreddit") or "")
    subreddit_lower = subreddit.lower()
    rules_allow_promo = subreddit_lower in allow_promo_subs and subreddit_lower not in disallow_promo_subs

    if subreddit_lower in disallow_promo_subs:
        community_risk = 0.9
    elif subreddit_lower in allow_promo_subs:
        community_risk = 0.25
    else:
        community_risk = 0.7

    return {
        "has_real_problem": has_real_problem,
        "need_score": round(need_score, 3),
        "fit_score": round(fit_score, 3),
        "advice_quality": round(advice_quality, 3),
        "community_risk": round(community_risk, 3),
        "rules_allow_promo": rules_allow_promo,
        "pain_hits": pain_hits,
        "keyword_hits": keyword_hits,
        "relevance_hits": relevance_hits,
        "pain_signal": round(pain_signal, 3),
        "keyword_signal": round(keyword_signal, 3),
        "relevance_signal": round(relevance_signal, 3),
        "word_count": word_count,
        "blocked_intent": blocked_intent,
    }


def classify(scores: dict[str, Any], thresholds: Thresholds) -> tuple[str, str]:
    fit = float(scores["fit_score"])
    advice = float(scores["advice_quality"])
    has_problem = bool(scores["has_real_problem"])
    rules_allow = bool(scores["rules_allow_promo"])
    community_risk = float(scores["community_risk"])

    if not has_problem and fit < thresholds.mention_threshold:
        return "ignore", "No concrete problem detected and fit is below mention threshold."

    if fit < 0.5:
        return "ignore", "Fit score below 0.5."

    if fit >= thresholds.mention_threshold and rules_allow and community_risk < 0.8:
        return "reply_disclosed_mention", "High fit and promo allowed with disclosure."

    if fit >= 0.5 and advice >= 0.7:
        return "reply_pure_advice", "Useful advice possible without product mention."

    if fit >= thresholds.mention_threshold and not rules_allow:
        return "save_manual_outreach", "High fit but subreddit policy blocks product mention."

    return "save_manual_review", "Borderline case or elevated community risk."


def apply_preflight_gate(
    decision: str,
    reason: str,
    preflight: dict[str, Any],
) -> tuple[str, str, str]:
    posting_risk = str(preflight.get("posting_risk") or "high")
    eligibility = preflight.get("eligibility") if isinstance(preflight.get("eligibility"), dict) else {}
    promo_restricted = bool(eligibility.get("promo_restricted"))
    disclosure_requirement = str(eligibility.get("disclosure_requirement") or "").strip()

    if decision == "reply_disclosed_mention" and promo_restricted:
        return (
            "save_manual_outreach",
            f"{reason} Fetched subreddit rules indicate promotion or resource-sharing restrictions.",
            "Do not draft an in-thread product mention; keep any subreddit reply advice-only unless moderators explicitly allow it.",
        )

    if decision == "reply_disclosed_mention" and disclosure_requirement and posting_risk != "low":
        return (
            "save_manual_review",
            f"{reason} Fetched subreddit rules mention disclosure/self-promo handling and need manual confirmation.",
            "Do not recommend a disclosed mention until subreddit-specific self-promo handling is verified.",
        )

    if posting_risk == "high" and decision in {"reply_pure_advice", "reply_disclosed_mention"}:
        return (
            "save_manual_review",
            f"{reason} Subreddit/account preflight is high-risk: {preflight.get('posting_risk_reason')}",
            "Do not recommend posting until subreddit/account eligibility is verified.",
        )

    if posting_risk == "medium":
        return (
            decision,
            f"{reason} Subreddit/account preflight needs manual confirmation: {preflight.get('posting_risk_reason')}",
            "Manual confirmation needed on subreddit posting rules before posting.",
        )

    return decision, reason, ""


def safe_excerpt(text: str, max_len: int = 220) -> str:
    collapsed = re.sub(r"\s+", " ", text).strip()
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max_len - 3].rstrip() + "..."


def build_thread_cue(item: dict[str, Any]) -> str:
    title = str(item.get("title") or "").strip()
    text = str(item.get("text") or "")
    if title:
        return safe_excerpt(title, max_len=100)
    first_line = text.strip().splitlines()[0] if text.strip() else "the issue you described"
    return safe_excerpt(first_line, max_len=100)


def split_sentences(text: str) -> list[str]:
    collapsed = normalize_whitespace(text.replace("\n", " "))
    if not collapsed:
        return []
    parts = re.split(r"(?<=[.!?])\s+", collapsed)
    return [part.strip() for part in parts if part.strip()]


def sentence_starter_family(sentence: str, token_count: int = 3) -> str:
    tokens = WORD_RE.findall(sentence.lower())
    if not tokens:
        return ""
    return " ".join(tokens[:token_count])


def stable_index(value: str, modulo: int) -> int:
    if modulo <= 0:
        return 0
    return sum(ord(char) for char in value) % modulo


def extract_specific_detail(item: dict[str, Any]) -> str:
    title = normalize_whitespace(str(item.get("title") or ""))
    if title:
        lowered = title.lower()
        if "how do i" in lowered:
            return title[title.lower().find("how do i") :]
        return safe_excerpt(title, max_len=70)

    text = normalize_whitespace(str(item.get("text") or ""))
    if not text:
        return "that part"
    tokens = [
        token
        for token in WORD_RE.findall(text)
        if token.lower() not in STOPWORDS and len(token) > 3
    ]
    if not tokens:
        return safe_excerpt(text, max_len=50)
    return " ".join(tokens[: min(6, len(tokens))])


def rewrite_step_as_sentence(step: str, variant: int) -> str:
    cleaned = step.strip().rstrip(".")
    if variant % 3 == 0:
        return cleaned + "."
    if variant % 3 == 1:
        return cleaned[:1].upper() + cleaned[1:] + "."
    return cleaned.replace(" and ", ", then ", 1) + "."


def detect_oddly_specific_phrasing(text: str) -> tuple[list[str], float]:
    normalized = normalize_whitespace(text)
    hits = [
        family
        for family, patterns in ODDLY_SPECIFIC_PATTERNS.items()
        if any(pattern.search(normalized) for pattern in patterns)
    ]
    tokens = [token.lower() for token in WORD_RE.findall(normalized)]
    if not tokens:
        return hits, 0.0

    long_tokens = [token for token in tokens if len(token) >= 8 and token not in STOPWORDS]
    casual_tokens = [token for token in tokens if token in CASUAL_REDDIT_WORDS]
    specificity_ratio = len(long_tokens) / max(1, len(tokens))
    casual_ratio = len(casual_tokens) / max(1, len(tokens))

    if specificity_ratio >= 0.28 and casual_ratio <= 0.12:
        hits.append("high_technical_density")

    return sorted(set(hits)), round(specificity_ratio, 3)


def infer_advice_steps(item: dict[str, Any]) -> list[str]:
    text = str(item.get("text") or "").lower()

    detail = extract_specific_detail(item)
    return [
        f"For {detail}, describe the result you want and what you have already tried.",
        "Try one small change at a time and compare the result against your starting point.",
        "Share the outcome and any constraints so others can give more specific suggestions.",
    ]


def extract_responses_text(payload: dict[str, Any]) -> str:
    output_text = payload.get("output_text")
    if isinstance(output_text, str) and output_text.strip():
        return output_text.strip()
    if isinstance(output_text, list):
        joined = "".join(part for part in output_text if isinstance(part, str)).strip()
        if joined:
            return joined

    output = payload.get("output")
    if not isinstance(output, list):
        return ""

    chunks: list[str] = []
    for block in output:
        if not isinstance(block, dict):
            continue
        content = block.get("content")
        if not isinstance(content, list):
            continue
        for entry in content:
            if not isinstance(entry, dict):
                continue
            text = entry.get("text")
            if isinstance(text, str):
                chunks.append(text)

    return "\n".join(part.strip() for part in chunks if part.strip()).strip()


def humanize_draft_text(text: str, disclosure_line: str, decision: str) -> str:
    cleaned = text.replace("\u2014", ",")

    # Remove common AI-sounding openers and closers.
    cleaned = re.sub(
        r"^\s*(Great question!?|You're absolutely right!?|Thanks for sharing( the context)?[!,.]?)\s*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\b(I hope this helps|Let me know if you want|In summary|Ultimately|At its core)\b[^\n.]*[.]?",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\b(What really helped me was|I've noticed that|In my experience)\b",
        "What tends to help is",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\bI started\b", "A good starting point is", cleaned)
    cleaned = re.sub(r",(?=\S)", ", ", cleaned)
    cleaned = re.sub(r"\.(?=[A-Za-z])", ". ", cleaned)

    # Reduce markdown styling that often reads templated in comments.
    cleaned = cleaned.replace("**", "")
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    # Ensure disclosure is present for disclosed mentions.
    if decision == "reply_disclosed_mention" and disclosure_line.strip():
        disclosure = disclosure_line.strip()
        if disclosure.lower() not in cleaned.lower():
            cleaned = f"{cleaned}\n\n{disclosure}"

    return cleaned.strip()


def build_warmup_template_draft(
    item: dict[str, Any],
    decision: str,
    product_name: str,
    product_description: str,
    disclosure_line: str,
    variant_seed: int = 0,
) -> str:
    detail = extract_specific_detail(item)
    steps = infer_advice_steps(item)
    key = f"{item.get('id')}-{item.get('permalink')}-{variant_seed}"
    variant = stable_index(key, 4)
    opener_options = [
        f"If the hard part is {detail}, shrink the rep size.",
        f"For the {detail} part, I'd make the practice loop smaller.",
        f"If {detail} is where it breaks down, start with one tiny rep.",
        f"On the {detail} bit, I'd stop trying to fix everything at once.",
    ]
    closer_options = [
        "That usually gives you something real to measure.",
        "Short reps beat long sessions here.",
        "You should hear the shift faster that way.",
        "That makes the next live attempt less messy.",
    ]
    opener = opener_options[variant]
    body_parts = [
        rewrite_step_as_sentence(steps[0], variant_seed + 1),
        rewrite_step_as_sentence(steps[1], variant_seed + 2),
    ]
    close = closer_options[(variant + variant_seed) % len(closer_options)]

    if decision == "reply_pure_advice":
        return f"{opener} {body_parts[0]} {body_parts[1]} {close}".strip()

    if decision == "reply_disclosed_mention":
        return (
            f"{opener} {body_parts[0]} {body_parts[1]} "
            f"If you want tighter feedback on that loop, {product_name} can help. {product_description}. "
            f"{disclosure_line} {close}"
        ).strip()

    return ""


def analyze_reddit_humanizer(
    text: str,
    item: dict[str, Any],
    *,
    repeated_starters: set[str] | None = None,
    repeated_phrase_families: set[str] | None = None,
) -> dict[str, Any]:
    repeated_starters = repeated_starters or set()
    repeated_phrase_families = repeated_phrase_families or set()
    normalized = normalize_whitespace(text)
    sentences = split_sentences(normalized)
    starter = sentence_starter_family(sentences[0]) if sentences else ""
    sentence_lengths = [len(WORD_RE.findall(sentence)) for sentence in sentences]
    burstiness_span = (max(sentence_lengths) - min(sentence_lengths)) if sentence_lengths else 0
    detail_tokens = signal_tokens(
        f"{item.get('title') or ''} {extract_specific_detail(item)} {item.get('subreddit') or ''}"
    )
    draft_tokens = signal_tokens(normalized)
    overlap = len(detail_tokens & draft_tokens)
    bullet_count = sum(
        1 for line in str(text).splitlines() if line.strip().startswith("-") or re.match(r"^\d+[.)]\s", line.strip())
    )
    scaffold_hits = [
        family
        for family, patterns in SCAFFOLD_PHRASE_PATTERNS.items()
        if any(pattern.search(normalized) for pattern in patterns)
    ]
    oddly_specific_hits, specificity_ratio = detect_oddly_specific_phrasing(normalized)
    generic_polish_hits = [
        pattern.pattern for pattern in GENERIC_POLISH_PATTERNS if pattern.search(normalized)
    ]

    notes: list[str] = []
    score = 0

    if bullet_count >= 2:
        notes.append("list-heavy structure reads more like a polished mini-essay than a Reddit warmup reply")
        score += 2
    if len(sentences) >= 3 and burstiness_span <= 5:
        notes.append("low burstiness: sentence lengths are too even across the draft")
        score += 2
    if overlap < 2:
        notes.append("low specificity: the draft does not anchor strongly to the thread detail")
        score += 2
    if scaffold_hits:
        notes.append(f"repeated scaffold phrases present: {', '.join(sorted(scaffold_hits))}")
        score += 2
    if oddly_specific_hits:
        notes.append(
            "oddly specific or coached phrasing for Reddit warmup voice: "
            f"{', '.join(sorted(oddly_specific_hits))}"
        )
        score += 2
    if generic_polish_hits:
        notes.append("generic polished phrasing is still present")
        score += 1
    if starter and starter in repeated_starters:
        notes.append(f"batch repetition: opener family '{starter}' appears across multiple drafts")
        score += 2
    repeated_families_here = sorted(set(scaffold_hits) & repeated_phrase_families)
    if repeated_families_here:
        notes.append(
            "batch repetition: scaffold phrase families repeat across the batch "
            f"({', '.join(repeated_families_here)})"
        )
        score += 2

    if score >= 5:
        risk = "high"
    elif score >= 2:
        risk = "medium"
    else:
        risk = "low"

    return {
        "risk": risk,
        "detector_notes": notes,
        "sentence_count": len(sentences),
        "sentence_starter": starter,
        "scaffold_phrase_families": scaffold_hits,
        "oddly_specific_phrase_families": oddly_specific_hits,
        "specificity_overlap": overlap,
        "technical_specificity_ratio": specificity_ratio,
        "low_burstiness": len(sentences) >= 3 and burstiness_span <= 5,
        "polished_structure": bullet_count >= 2,
        "generic_polish": bool(generic_polish_hits),
    }


def revise_warmup_draft(
    item: dict[str, Any],
    decision: str,
    product_name: str,
    product_description: str,
    disclosure_line: str,
    variant_seed: int,
) -> str:
    revised = build_warmup_template_draft(
        item=item,
        decision=decision,
        product_name=product_name,
        product_description=product_description,
        disclosure_line=disclosure_line,
        variant_seed=variant_seed,
    )
    return humanize_draft_text(revised, disclosure_line=disclosure_line, decision=decision)


def apply_warmup_humanizer(
    candidates: list[dict[str, Any]],
    *,
    workflow: WorkflowSettings,
    product_name: str,
    product_description: str,
    disclosure_line: str,
) -> dict[str, Any]:
    actionable = [
        candidate
        for candidate in candidates
        if str(candidate.get("decision") or "") in {"reply_pure_advice", "reply_disclosed_mention"}
        and str(candidate.get("draft") or "").strip()
    ]
    if workflow.draft_batch_mode != "warmup" or not actionable:
        for candidate in candidates:
            candidate["humanizer_audit"] = {"status": "skipped", "risk": "low", "detector_notes": []}
        return {"status": "skipped", "revised": 0, "repeated_starters": [], "repeated_phrase_families": []}

    revised = 0
    batch_notes: dict[str, Any] = {}

    for attempt in range(max(1, workflow.humanizer_max_retries + 1)):
        starter_counts = Counter()
        phrase_counts = Counter()
        for candidate in actionable:
            sentences = split_sentences(str(candidate.get("draft") or ""))
            starter = sentence_starter_family(sentences[0]) if sentences else ""
            if starter:
                starter_counts[starter] += 1
            for family, patterns in SCAFFOLD_PHRASE_PATTERNS.items():
                draft = str(candidate.get("draft") or "")
                if any(pattern.search(draft) for pattern in patterns):
                    phrase_counts[family] += 1

        repeated_starters = {starter for starter, count in starter_counts.items() if count >= 2}
        repeated_phrase_families = {family for family, count in phrase_counts.items() if count >= 2}
        batch_notes = {
            "status": "completed",
            "repeated_starters": sorted(repeated_starters),
            "repeated_phrase_families": sorted(repeated_phrase_families),
            "revised": revised,
        }

        needs_retry = False
        for index, candidate in enumerate(actionable):
            audit = analyze_reddit_humanizer(
                str(candidate.get("draft") or ""),
                candidate,
                repeated_starters=repeated_starters,
                repeated_phrase_families=repeated_phrase_families,
            )
            candidate["humanizer_audit"] = audit

            if attempt >= workflow.humanizer_max_retries:
                continue
            if audit["risk"] not in {"medium", "high"}:
                continue

            candidate["draft"] = revise_warmup_draft(
                item=candidate,
                decision=str(candidate.get("decision") or "reply_pure_advice"),
                product_name=product_name,
                product_description=product_description,
                disclosure_line=disclosure_line,
                variant_seed=attempt + index + 1,
            )
            revised += 1
            needs_retry = True

        if not needs_retry:
            batch_notes["revised"] = revised
            return batch_notes

    batch_notes["revised"] = revised
    return batch_notes


def build_llm_prompts(
    item: dict[str, Any],
    decision: str,
    product_name: str,
    product_description: str,
    disclosure_line: str,
    workflow: WorkflowSettings,
) -> tuple[str, str]:
    cue = build_thread_cue(item)
    subreddit = str(item.get("subreddit") or "")
    title = safe_excerpt(str(item.get("title") or ""), max_len=160)
    text = safe_excerpt(str(item.get("text") or ""), max_len=1800)

    decision_notes = {
        "reply_pure_advice": (
            "Write an advice-only reply. Do not mention the product. Do not include links. "
            "Do not include disclosure."
        ),
        "reply_disclosed_mention": (
            "Write an advice-first reply. Mention the product in one short sentence near the end only if useful, "
            "and append the disclosure line exactly as provided."
        ),
    }
    task_instruction = decision_notes.get(
        decision,
        "Write a concise review note explaining why this item needs manual review.",
    )

    system_prompt = (
        "Draft one Reddit comment for human review before posting. "
        "Write like a real helpful Redditor who actually read the post, not like a marketing assistant. "
        "Use plain, direct language with natural rhythm and varied sentence length. "
        f"Use {'35-90' if workflow.draft_batch_mode == 'warmup' else '60-120'} words. "
        "Use contractions where natural. Include at least one very short sentence (3-6 words). "
        "Structure: short opening sentence + concrete advice body + short close. "
        "Use numbered steps only when they improve clarity; short paragraphs are preferred. "
        "Avoid AI-sounding patterns: no flattery openers, no 'In summary/Ultimately', no em dashes, "
        "no corporate buzzwords, no generic motivational closing. "
        "Reference one concrete detail from the post so it feels specific. "
        "Do not invent facts or pretend personal experience. "
        "Never claim you used a method yourself unless the post explicitly asks for personal anecdote. "
        "Keep it conversational, not essay-like."
    )
    if workflow.draft_batch_mode == "warmup":
        system_prompt += (
            " This is for a Reddit warmup batch: avoid list-heavy structure, avoid repeated opener patterns across drafts, "
            "and prefer slightly rougher Reddit-native cadence over polished mini-essay style."
        )

    user_prompt = (
        f"Task: {task_instruction}\n"
        f"Subreddit: r/{subreddit}\n"
        f"Thread cue: {cue}\n"
        f"Title: {title}\n"
        f"Post excerpt:\n{text}\n\n"
        f"Product name: {product_name}\n"
        f"Product description: {product_description}\n"
        f"Disclosure line: {disclosure_line}\n\n"
        "Hard constraints:\n"
        "- Do not start with: 'Great question', 'You're absolutely right', or 'Thanks for sharing'.\n"
        "- Avoid phrase patterns like: 'In today's fast-paced world', 'at its core', 'I hope this helps'.\n"
        "- Do not use: 'what helped me', 'I started by', 'I've noticed that'.\n"
        "- Keep it practical and grounded in the thread details.\n"
        "- Return only the drafted reply text."
    )

    return system_prompt, user_prompt


def generate_llm_draft(
    item: dict[str, Any],
    decision: str,
    product_name: str,
    product_description: str,
    disclosure_line: str,
    llm: LLMSettings,
    workflow: WorkflowSettings,
) -> str:
    if decision not in {"reply_pure_advice", "reply_disclosed_mention"}:
        return ""
    if not llm.enabled or not llm.api_key.strip():
        return ""

    system_prompt, user_prompt = build_llm_prompts(
        item=item,
        decision=decision,
        product_name=product_name,
        product_description=product_description,
        disclosure_line=disclosure_line,
        workflow=workflow,
    )
    if llm.max_input_chars > 0 and len(user_prompt) > llm.max_input_chars:
        user_prompt = user_prompt[: llm.max_input_chars - 3].rstrip() + "..."

    payload = {
        "model": llm.model,
        "temperature": llm.temperature,
        "max_output_tokens": llm.max_output_tokens,
        "input": [
            {"role": "system", "content": [{"type": "input_text", "text": system_prompt}]},
            {"role": "user", "content": [{"type": "input_text", "text": user_prompt}]},
        ],
    }

    request = urllib.request.Request(
        "https://api.openai.com/v1/responses",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {llm.api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=llm.timeout_sec) as response:  # noqa: S310
            raw = response.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return humanize_draft_text(
                extract_responses_text(parsed),
                disclosure_line=disclosure_line,
                decision=decision,
            )
    except Exception:
        return ""

    return ""


def generate_template_draft(
    item: dict[str, Any],
    decision: str,
    product_name: str,
    product_description: str,
    disclosure_line: str,
    workflow: WorkflowSettings,
    variant_seed: int = 0,
) -> str:
    if workflow.draft_batch_mode == "warmup" and decision in {"reply_pure_advice", "reply_disclosed_mention"}:
        return build_warmup_template_draft(
            item=item,
            decision=decision,
            product_name=product_name,
            product_description=product_description,
            disclosure_line=disclosure_line,
            variant_seed=variant_seed,
        )

    cue = build_thread_cue(item)
    steps = infer_advice_steps(item)
    opener = f'On "{cue}", I would keep it simple.'
    if item.get("kind") == "comment":
        opener = f"On the point about {cue}, I would keep it simple."
    body = "\n".join(f"- {step}" for step in steps)

    if decision == "ignore":
        return ""

    if decision == "reply_pure_advice":
        return (
            f"{opener}\n"
            f"{body}\n\n"
            "That is enough to tell you what is improving and what still needs work."
        )

    if decision == "reply_disclosed_mention":
        return (
            f"{opener}\n"
            f"{body}\n\n"
            f"If you want tighter feedback on the drill loop, {product_name} can help with that. {product_description}.\n"
            f"{disclosure_line}\n\n"
            "The routine still works without any tool."
        )

    if decision == "save_manual_outreach":
        return (
            f"High-fit thread around \"{cue}\". Recommend advice-only reply in-thread and consider manual follow-up "
            "outside the subreddit if appropriate. Do not mention the product in this subreddit reply."
        )

    return (
        f"Needs manual review before drafting. Potentially relevant thread around \"{cue}\", but confidence/risk "
        "gates are not clean yet."
    )


def generate_draft(
    item: dict[str, Any],
    decision: str,
    product_name: str,
    product_description: str,
    disclosure_line: str,
    llm: LLMSettings,
    workflow: WorkflowSettings,
) -> str:
    llm_draft = generate_llm_draft(
        item=item,
        decision=decision,
        product_name=product_name,
        product_description=product_description,
        disclosure_line=disclosure_line,
        llm=llm,
        workflow=workflow,
    )
    if llm_draft:
        return llm_draft

    return generate_template_draft(
        item=item,
        decision=decision,
        product_name=product_name,
        product_description=product_description,
        disclosure_line=disclosure_line,
        workflow=workflow,
    )


def build_reply_target(item: dict[str, Any]) -> dict[str, Any]:
    permalink = str(item.get("permalink") or "")
    kind = str(item.get("kind") or "")
    target_type = "comment_reply" if kind == "comment" else "post_reply"
    return {
        "permalink": permalink,
        "target_type": target_type,
        "subreddit": str(item.get("subreddit") or ""),
        "kind": kind,
    }


def filter_item(
    item: dict[str, Any],
    exclude_authors: set[str],
    exclude_terms: list[str],
    max_item_age_hours: int,
) -> tuple[bool, str]:
    removed_by_category = str(item.get("removed_by_category") or "").lower()
    banned_by = str(item.get("banned_by") or "").strip()
    mod_reason_by = str(item.get("mod_reason_by") or "").strip()
    collapsed_reason_code = str(item.get("collapsed_reason_code") or "").lower()
    if (
        removed_by_category == "moderator"
        or banned_by
        or mod_reason_by
        or ("mod" in collapsed_reason_code)
    ):
        return False, "Hidden or removed by moderators"

    author = str(item.get("author") or "").lower()
    if author and author in exclude_authors:
        return False, "Excluded author"

    text_lower = str(item.get("text") or "").lower()
    if any(term.lower() in text_lower for term in exclude_terms):
        return False, "Contains excluded term"

    created_utc = item.get("created_utc")
    if isinstance(created_utc, (int, float)) and max_item_age_hours > 0:
        age_hours = (time.time() - float(created_utc)) / 3600
        if age_hours > max_item_age_hours:
            return False, f"Item older than {max_item_age_hours}h"

    return True, ""


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def fetch_preflight_map(
    subreddits: list[str],
    *,
    cache_dir: Path,
    rules_cache_ttl_sec: int,
    budget: RequestBudget | None,
    network_warnings: list[str],
) -> tuple[dict[str, dict[str, Any] | None], list[str]]:
    unique_subreddits: list[str] = []
    seen: set[str] = set()
    for subreddit in subreddits:
        normalized = subreddit.strip()
        lowered = normalized.lower()
        if not normalized or lowered in seen:
            continue
        seen.add(lowered)
        unique_subreddits.append(normalized)

    def task_fn(_: str, label: str, payload: str) -> dict[str, Any]:
        return fetch_subreddit_preflight_source(
            payload,
            cache_dir=cache_dir,
            rules_cache_ttl_sec=rules_cache_ttl_sec,
            budget=budget,
            network_warnings=network_warnings,
        )

    task_results, errors = run_parallel_tasks(
        [("preflight", subreddit, subreddit) for subreddit in unique_subreddits],
        task_fn,
    )
    result_map: dict[str, dict[str, Any] | None] = {}
    for subreddit in unique_subreddits:
        result_map[subreddit.lower()] = task_results.get(("preflight", subreddit))
    return result_map, errors


def run_monitor(
    *,
    subreddits: list[str],
    keywords: list[str],
    pain_points: list[str],
    relevance_keywords: list[str],
    product_name: str,
    product_description: str,
    disclosure_line: str,
    allow_promo_subs: set[str],
    disallow_promo_subs: set[str],
    thresholds: Thresholds,
    llm: LLMSettings,
    posting_account: PostingAccount,
    exclude_authors: set[str],
    exclude_terms: list[str],
    posts_limit: int,
    comments_limit: int,
    search_limit: int,
    max_item_age_hours: int,
    runtime: RunStateSettings,
    personas: list[PersonaProfile],
    workflow: WorkflowSettings,
) -> dict[str, Any]:
    cache_dir = Path(runtime.cache_dir)
    state_path = Path(runtime.state_path)
    state = load_runtime_state(state_path)
    seen_permalinks = set(state.get("seen_permalinks") or [])
    budget = RequestBudget(runtime.http_budget)
    raw_items: list[dict[str, Any]] = []
    preflight_errors: list[str] = []
    network_warnings: list[str] = []

    def collect_subreddit_task(_: str, label: str, payload: tuple[str, int, int]) -> list[dict[str, Any]]:
        subreddit, posts, comments = payload
        return collect_subreddit_items(
            subreddit,
            posts,
            comments,
            cache_dir=cache_dir,
            cache_ttl_sec=runtime.cache_ttl_sec,
            budget=budget,
            network_warnings=network_warnings,
        )

    subreddit_tasks = [
        ("subreddit", subreddit, (subreddit, posts_limit, comments_limit))
        for subreddit in subreddits
        if subreddit.strip()
    ]
    subreddit_results, subreddit_errors = run_parallel_tasks(subreddit_tasks, collect_subreddit_task)
    for _, subreddit, _ in subreddit_tasks:
        result = subreddit_results.get(("subreddit", subreddit))
        if isinstance(result, list):
            raw_items.extend(result)
        else:
            raw_items.append(
                {
                    "source": "error",
                    "kind": "error",
                    "subreddit": subreddit,
                    "id": "",
                    "author": "",
                    "title": "",
                    "text": f"Collection error for r/{subreddit}: failed to load subreddit feed.",
                    "permalink": "",
                    "created_utc": None,
                    "created_at": now_iso(),
                }
            )

    def collect_search_task(_: str, label: str, payload: tuple[str, int]) -> list[dict[str, Any]]:
        query, limit = payload
        return collect_search_items(
            query,
            limit,
            cache_dir=cache_dir,
            cache_ttl_sec=runtime.cache_ttl_sec,
            budget=budget,
            network_warnings=network_warnings,
        )

    keyword_counts = Counter(keyword.lower() for keyword in keywords if keyword.strip())
    search_keywords = [keyword for keyword, _ in keyword_counts.most_common(min(4, len(keyword_counts)))]
    search_queries = [
        " ".join([f"subreddit:{s}" for s in subreddits] + [keyword]) if subreddits else keyword
        for keyword in search_keywords
    ]
    search_tasks = [("search", query, (query, search_limit)) for query in search_queries if query.strip()]
    search_results, search_errors = run_parallel_tasks(search_tasks, collect_search_task)
    for _, query, _ in search_tasks:
        result = search_results.get(("search", query))
        if isinstance(result, list):
            raw_items.extend(result)
        else:
            raw_items.append(
                {
                    "source": "error",
                    "kind": "error",
                    "subreddit": "",
                    "id": "",
                    "author": "",
                    "title": "",
                    "text": f"Search error for query '{query}': failed to load Reddit search results.",
                    "permalink": "",
                    "created_utc": None,
                    "created_at": now_iso(),
                }
            )

    raw_items = filter_new_items(raw_items, seen_permalinks)
    seen: set[str] = set()
    preliminary_candidates: list[dict[str, Any]] = []

    for item in raw_items:
        key = item.get("permalink") or f"{item.get('source')}:{item.get('kind')}:{item.get('id')}"
        key = str(key)
        if key in seen:
            continue
        seen.add(key)

        include, filter_reason = filter_item(item, exclude_authors, exclude_terms, max_item_age_hours)
        if not include:
            continue

        if item.get("kind") == "error":
            preliminary_candidates.append(
                {
                    **item,
                    "scores": {},
                    "decision": "save_manual_review",
                    "decision_reason": "Collection/search error requires manual check.",
                    "draft": "",
                    "policy_warning": filter_reason,
                }
            )
            continue

        scores = calc_scores(
            item=item,
            keywords=keywords,
            pain_points=pain_points,
            relevance_keywords=relevance_keywords,
            allow_promo_subs=allow_promo_subs,
            disallow_promo_subs=disallow_promo_subs,
        )
        decision, reason = classify(scores, thresholds)
        preliminary_candidates.append(
            {
                **item,
                "scores": scores,
                "decision": decision,
                "decision_reason": reason,
            }
        )

    shortlist = sorted(
        preliminary_candidates,
        key=lambda candidate: (
            0 if candidate.get("kind") == "error" else 1,
            float((candidate.get("scores") or {}).get("fit_score") or 0.0),
            float((candidate.get("scores") or {}).get("need_score") or 0.0),
        ),
        reverse=True,
    )[: runtime.shortlist_limit]

    shortlist_subreddits = list(
        {
            str(candidate.get("subreddit") or "").lower(): str(candidate.get("subreddit") or "")
            for candidate in shortlist
            if str(candidate.get("subreddit") or "").strip()
        }.values()
    )
    preflight_sources, fetched_preflight_errors = fetch_preflight_map(
        shortlist_subreddits,
        cache_dir=cache_dir,
        rules_cache_ttl_sec=runtime.rules_cache_ttl_sec,
        budget=budget,
        network_warnings=network_warnings,
    )
    preflight_errors.extend(fetched_preflight_errors)

    shortlist_keys = {
        str(candidate.get("permalink") or f"{candidate.get('source')}:{candidate.get('kind')}:{candidate.get('id')}")
        for candidate in shortlist
    }
    candidates: list[dict[str, Any]] = []
    for candidate in preliminary_candidates:
        key = str(candidate.get("permalink") or f"{candidate.get('source')}:{candidate.get('kind')}:{candidate.get('id')}")
        if candidate.get("kind") == "error" or key not in shortlist_keys:
            candidate["subreddit_preflight"] = {
                "status": "skipped",
                "assumptions": ["Skipped detailed subreddit preflight because the candidate was outside the shortlist."],
                "posting_risk": "high",
                "posting_risk_reason": "Detailed preflight was deferred to preserve request budget.",
                "eligibility": {
                    "account_age_days_required": None,
                    "karma_required": None,
                    "prior_comments_required": None,
                    "known_prior_comments": None,
                    "known_prior_posts": None,
                    "title_format_requirement": "",
                    "disclosure_requirement": "",
                    "promo_restricted": None,
                },
                "fallback_plan": ["Re-run or inspect manually if this candidate becomes a priority."],
                "rule_notes": [],
            }
            candidate["posting_risk"] = candidate["subreddit_preflight"]["posting_risk"]
            candidate["draft"] = ""
            candidate["policy_warning"] = "Detailed preflight skipped to preserve HTTP budget."
            candidate["persona_router"] = {
                "selected": None,
                "options": [],
            }
            candidate["reply_target"] = build_reply_target(candidate)
            candidates.append(candidate)
            continue

        subreddit = str(candidate.get("subreddit") or "")
        preflight = build_subreddit_preflight(
            subreddit=subreddit,
            account=posting_account,
            source=preflight_sources.get(subreddit.lower()),
        )
        decision, reason, preflight_warning = apply_preflight_gate(
            str(candidate.get("decision") or "save_manual_review"),
            str(candidate.get("decision_reason") or ""),
            preflight,
        )
        draft = generate_draft(
            item=candidate,
            decision=decision,
            product_name=product_name,
            product_description=product_description,
            disclosure_line=disclosure_line,
            llm=llm,
            workflow=workflow,
        )
        policy_warning = ""
        if decision in {"reply_disclosed_mention", "save_manual_outreach", "save_manual_review"}:
            policy_warning = "Verify subreddit rules manually before posting."
        if preflight_warning:
            policy_warning = preflight_warning if not policy_warning else f"{policy_warning} {preflight_warning}"
        candidate["subreddit_preflight"] = preflight
        candidate["posting_risk"] = preflight.get("posting_risk")
        candidate["decision"] = decision
        candidate["decision_reason"] = reason
        candidate["draft"] = draft
        candidate["policy_warning"] = policy_warning
        candidate["persona_router"] = route_persona_for_candidate(
            item=candidate,
            decision=decision,
            product_name=product_name,
            preflight_source_map=preflight_sources,
            personas=personas,
        )
        candidate["reply_target"] = build_reply_target(candidate)
        candidates.append(candidate)

    warmup_humanizer = apply_warmup_humanizer(
        candidates,
        workflow=workflow,
        product_name=product_name,
        product_description=product_description,
        disclosure_line=disclosure_line,
    )

    summary: dict[str, int] = {}
    for candidate in candidates:
        decision = str(candidate.get("decision") or "unknown")
        summary[decision] = summary.get(decision, 0) + 1

    update_seen_permalinks(state, [candidate for candidate in candidates if candidate.get("kind") != "error"])
    save_runtime_state(state_path, state)

    return {
        "generated_at": now_iso(),
        "config_snapshot": {
            "subreddits": subreddits,
            "keyword_count": len(keywords),
            "pain_point_count": len(pain_points),
            "mention_threshold": thresholds.mention_threshold,
            "llm_enabled": llm.enabled and bool(llm.api_key.strip()),
            "llm_model": llm.model if llm.enabled else "",
            "workflow": {
                "draft_batch_mode": workflow.draft_batch_mode,
                "humanizer_max_retries": workflow.humanizer_max_retries,
            },
            "posting_account": {
                "username": posting_account.username,
                "account_age_days": account_age_days(posting_account),
                "combined_karma": combined_karma(posting_account),
                "prior_subreddit_comments": posting_account.prior_subreddit_comments,
                "prior_subreddit_posts": posting_account.prior_subreddit_posts,
                "prior_subreddit_comments_by_subreddit": posting_account.prior_subreddit_comments_map or {},
                "prior_subreddit_posts_by_subreddit": posting_account.prior_subreddit_posts_map or {},
            },
            "personas": [
                {
                    "key": persona.key,
                    "display_name": persona.display_name,
                    "voice": persona.voice,
                    "affiliation": persona.affiliation,
                    "founder_context": persona.founder_context,
                    "preferred_subreddits": persona.preferred_subreddits or [],
                    "avoid_subreddits": persona.avoid_subreddits or [],
                }
                for persona in personas
            ],
        },
        "budget_used": budget.used,
        "budget_limit": budget.limit,
        "network_warnings": network_warnings + preflight_errors + subreddit_errors + search_errors,
        "warmup_humanizer": warmup_humanizer,
        "summary": summary,
        "candidates": candidates,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Monitor Reddit and draft approval-safe replies.")
    parser.add_argument(
        "--mode",
        choices=["monitor", "discover"],
        default="monitor",
        help="Run thread monitoring or subreddit discovery.",
    )
    parser.add_argument("--config", required=True, help="Path to JSON config")
    parser.add_argument("--out", required=True, help="Path to output JSON file")
    args = parser.parse_args()

    # Load local env files so API keys in repo .env/.env.local are available.
    repo_root = Path(__file__).resolve().parents[4]
    load_env_file(repo_root / ".env")
    load_env_file(repo_root / ".env.local")
    load_env_file(Path(".env"))
    load_env_file(Path(".env.local"))

    config = load_json(Path(args.config))

    subreddits = list_of_strings(config.get("subreddits"))
    keywords = list_of_strings(config.get("keywords"))
    pain_points = list_of_strings(config.get("pain_points"))

    product = config.get("product") if isinstance(config.get("product"), dict) else {}
    product_name = str(product.get("name") or "Product")
    product_description = str(product.get("description") or "")
    relevance_keywords = list_of_strings(product.get("relevance_keywords"))
    disclosure_line = str(product.get("disclosure") or "Disclosure: I work on this product.")

    rules = config.get("rules") if isinstance(config.get("rules"), dict) else {}
    allow_promo_subs = {sub.lower() for sub in list_of_strings(rules.get("allow_promo_subreddits"))}
    disallow_promo_subs = {sub.lower() for sub in list_of_strings(rules.get("disallow_promo_subreddits"))}
    thresholds = Thresholds(mention_threshold=float(rules.get("mention_threshold") or 0.8))

    llm_cfg = config.get("llm") if isinstance(config.get("llm"), dict) else {}
    llm_api_key_env = str(llm_cfg.get("api_key_env") or "OPENAI_API_KEY")
    llm = LLMSettings(
        enabled=bool(llm_cfg.get("enabled", False)),
        api_key=os.getenv(llm_api_key_env, ""),
        model=str(llm_cfg.get("model") or "gpt-4.1-mini"),
        max_input_chars=int(llm_cfg.get("max_input_chars") or 2500),
        max_output_tokens=int(llm_cfg.get("max_output_tokens") or 260),
        temperature=float(llm_cfg.get("temperature") or 0.4),
        timeout_sec=int(llm_cfg.get("timeout_sec") or 30),
    )
    discovery_cfg = config.get("discovery") if isinstance(config.get("discovery"), dict) else {}
    discovery = DiscoverySettings(
        enabled=bool(discovery_cfg.get("enabled", False)),
        audience_keywords=list_of_strings(discovery_cfg.get("audience_keywords")),
        solution_keywords=list_of_strings(
            discovery_cfg.get("solution_keywords") or product.get("relevance_keywords")
        ),
        seed_queries=list_of_strings(discovery_cfg.get("seed_queries")),
        exclude_subreddits=list_of_strings(discovery_cfg.get("exclude_subreddits")),
        max_subreddits=int(discovery_cfg.get("max_subreddits") or 25),
        min_score=float(discovery_cfg.get("min_score") or 0.45),
        shortlist_limit=int(discovery_cfg.get("shortlist_limit") or DEFAULT_SHORTLIST_LIMIT),
    )
    runtime_cfg = config.get("runtime") if isinstance(config.get("runtime"), dict) else {}
    runtime = RunStateSettings(
        state_path=str(runtime_cfg.get("state_path") or "output/reddit-monitor/state.json"),
        cache_dir=str(runtime_cfg.get("cache_dir") or "output/reddit-monitor/cache"),
        cache_ttl_sec=int(runtime_cfg.get("cache_ttl_sec") or DEFAULT_CACHE_TTL_SEC),
        rules_cache_ttl_sec=int(runtime_cfg.get("rules_cache_ttl_sec") or DEFAULT_RULES_CACHE_TTL_SEC),
        http_budget=int(runtime_cfg.get("http_budget") or DEFAULT_HTTP_BUDGET),
        shortlist_limit=int(
            runtime_cfg.get("shortlist_limit")
            or discovery_cfg.get("shortlist_limit")
            or DEFAULT_SHORTLIST_LIMIT
        ),
    )
    workflow_cfg = config.get("workflow") if isinstance(config.get("workflow"), dict) else {}
    workflow = WorkflowSettings(
        draft_batch_mode=str(workflow_cfg.get("draft_batch_mode") or "standard").lower(),
        humanizer_max_retries=int(workflow_cfg.get("humanizer_max_retries") or 1),
    )

    posting_account_cfg = config.get("posting_account") if isinstance(config.get("posting_account"), dict) else {}
    posting_account = build_posting_account(posting_account_cfg)
    personas = build_personas(config, posting_account)

    exclusions = config.get("exclusions") if isinstance(config.get("exclusions"), dict) else {}
    exclude_authors = {author.lower() for author in list_of_strings(exclusions.get("exclude_authors"))}
    exclude_terms = list_of_strings(exclusions.get("exclude_terms"))

    limits = config.get("limits") if isinstance(config.get("limits"), dict) else {}
    posts_limit = int(limits.get("posts_per_subreddit") or 25)
    comments_limit = int(limits.get("comments_per_subreddit") or 25)
    search_limit = int(limits.get("search_results") or 25)
    max_item_age_hours = int(limits.get("max_item_age_hours") or 48)

    if args.mode == "discover":
        output = run_discovery(
            discovery=discovery,
            pain_points=pain_points,
            account=posting_account,
            runtime=runtime,
        )
        out_path = Path(args.out)
        ensure_parent(out_path)
        out_path.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Wrote {len(output.get('matches', []))} discovery matches to {out_path}")
        return

    output = run_monitor(
        subreddits=subreddits,
        keywords=keywords,
        pain_points=pain_points,
        relevance_keywords=relevance_keywords,
        product_name=product_name,
        product_description=product_description,
        disclosure_line=disclosure_line,
        allow_promo_subs=allow_promo_subs,
        disallow_promo_subs=disallow_promo_subs,
        thresholds=thresholds,
        llm=llm,
        posting_account=posting_account,
        exclude_authors=exclude_authors,
        exclude_terms=exclude_terms,
        posts_limit=posts_limit,
        comments_limit=comments_limit,
        search_limit=search_limit,
        max_item_age_hours=max_item_age_hours,
        runtime=runtime,
        personas=personas,
        workflow=workflow,
    )

    out_path = Path(args.out)
    ensure_parent(out_path)
    out_path.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"Wrote {len(output.get('candidates', []))} candidates to {out_path}")
    print("Decision counts:")
    for key in sorted(output.get("summary", {})):
        print(f"- {key}: {output['summary'][key]}")


if __name__ == "__main__":
    main()
