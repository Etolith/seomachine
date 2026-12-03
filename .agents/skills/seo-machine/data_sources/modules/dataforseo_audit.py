"""Cost-controlled DataForSEO v3 client with explicit provenance and fallbacks."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import tempfile
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional
from urllib.parse import quote_plus, urlparse, urlunparse

import requests


DEFAULT_SERP_DEPTH = 10
MAX_BATCH_TASKS = 100
DEFAULT_MAX_KEYWORDS = 20
DEFAULT_MAX_REQUESTS = 25
DEFAULT_BACKLINK_OPPORTUNITIES = 3


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    try:
        return int(raw) if raw not in (None, "") else default
    except ValueError:
        return default


def env_float(name: str, default: Optional[float] = None) -> Optional[float]:
    raw = os.getenv(name)
    try:
        return float(raw) if raw not in (None, "") else default
    except ValueError:
        return default


def normalize_keyword(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", " ", normalized.strip().lower())


def dedupe_keywords(values: Iterable[str]) -> list[str]:
    unique: dict[str, str] = {}
    for value in values:
        normalized = normalize_keyword(value)
        if normalized and normalized not in unique:
            unique[normalized] = normalized
    return list(unique.values())


def normalize_domain(value: str) -> str:
    candidate = str(value or "").strip().lower()
    if not candidate:
        return ""
    if "://" not in candidate:
        candidate = "https://" + candidate
    parsed = urlparse(candidate)
    host = (parsed.hostname or parsed.path).lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def normalize_url(value: str) -> str:
    candidate = str(value or "").strip()
    if not candidate:
        return ""
    if "://" not in candidate:
        candidate = "https://" + candidate
    parsed = urlparse(candidate)
    host = normalize_domain(parsed.netloc)
    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    if path != "/":
        path = path.rstrip("/")
    return urlunparse((parsed.scheme.lower() or "https", host, path, "", parsed.query, ""))


def normalize_target(value: str) -> str:
    """Preserve page URLs for backlink endpoints; normalize bare targets as domains."""
    raw = str(value or "").strip()
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    if parsed.path and parsed.path != "/":
        return normalize_url(raw)
    return normalize_domain(raw)


def classify_page_type(item: Mapping[str, Any]) -> str:
    result_type = str(item.get("type") or "").lower()
    url = str(item.get("url") or "").lower()
    title = str(item.get("title") or "").lower()
    domain = normalize_domain(str(item.get("domain") or url))
    path = urlparse(url).path.lower()
    combined = f"{title} {path}"

    if result_type in {"video", "short_videos"} or "youtube.com" in domain:
        return "video"
    if any(host in domain for host in ("reddit.com", "quora.com", "forum", "community")):
        return "community_discussion"
    if any(token in combined for token in ("/compare/", " vs ", " versus ", "best ", "top ")):
        return "comparison_listicle"
    if any(token in path for token in ("/tool", "/calculator", "/checker", "/generator")):
        return "tool"
    if any(token in path for token in ("/pricing", "/product", "/features", "/app")):
        return "product_landing_page"
    if any(token in path for token in ("/tag/", "/category/", "/topics/")):
        return "category_page"
    if any(token in combined for token in ("how to", "guide", "tutorial", "/blog/", "/learn/")):
        return "instructional_article"
    return "other"


def dominant_page_type(results: Iterable[Mapping[str, Any]], limit: int = 5) -> str:
    counts: dict[str, int] = {}
    for row in list(results)[:limit]:
        page_type = str(row.get("page_type") or classify_page_type(row))
        counts[page_type] = counts.get(page_type, 0) + 1
    if not counts:
        return "unknown"
    highest = max(counts.values())
    winners = sorted(key for key, count in counts.items() if count == highest)
    return winners[0] if len(winners) == 1 else "mixed_intent"


class DataForSEO:
    """DataForSEO client that cannot spend without two explicit enablement gates."""

    ENDPOINTS = {
        "keyword_overview": "/v3/dataforseo_labs/google/keyword_overview/live",
        "search_intent": "/v3/dataforseo_labs/google/search_intent/live",
        "bulk_keyword_difficulty": "/v3/dataforseo_labs/google/bulk_keyword_difficulty/live",
        "related_keywords": "/v3/dataforseo_labs/google/related_keywords/live",
        "keyword_suggestions": "/v3/dataforseo_labs/google/keyword_suggestions/live",
        "keyword_ideas": "/v3/dataforseo_labs/google/keyword_ideas/live",
        "historical_keyword_data": "/v3/dataforseo_labs/google/historical_keyword_data/live",
        "ranked_keywords": "/v3/dataforseo_labs/google/ranked_keywords/live",
        "serp_competitors": "/v3/dataforseo_labs/google/serp_competitors/live",
        "competitors_domain": "/v3/dataforseo_labs/google/competitors_domain/live",
        "domain_intersection": "/v3/dataforseo_labs/google/domain_intersection/live",
        "page_intersection": "/v3/dataforseo_labs/google/page_intersection/live",
        "relevant_pages": "/v3/dataforseo_labs/google/relevant_pages/live",
        "domain_rank_overview": "/v3/dataforseo_labs/google/domain_rank_overview/live",
        "serp_live_advanced": "/v3/serp/google/organic/live/advanced",
        "backlinks": "/v3/backlinks/backlinks/live",
        "backlinks_summary": "/v3/backlinks/summary/live",
        "backlinks_referring_domains": "/v3/backlinks/referring_domains/live",
        "backlinks_domain_intersection": "/v3/backlinks/domain_intersection/live",
        "backlinks_anchors": "/v3/backlinks/anchors/live",
    }

    def __init__(
        self,
        login: Optional[str] = None,
        password: Optional[str] = None,
        *,
        repo_root: Optional[Path] = None,
        allow_paid: bool = False,
        budget_usd: Optional[float] = None,
        max_requests: Optional[int] = None,
        max_keywords: Optional[int] = None,
        cache_ttl_seconds: Optional[int] = None,
        cache_dir: Optional[Path] = None,
        pricing_estimates: Optional[Mapping[str, float]] = None,
        pricing_as_of: Optional[str] = None,
        session: Optional[requests.Session] = None,
        sleep_fn: Any = time.sleep,
    ) -> None:
        self.repo_root = (repo_root or Path.cwd()).resolve()
        self.login = login or os.getenv("DATAFORSEO_LOGIN")
        self.password = password or os.getenv("DATAFORSEO_PASSWORD")
        self.base_url = os.getenv("DATAFORSEO_BASE_URL", "https://api.dataforseo.com").rstrip("/")
        self.location_code = env_int("DATAFORSEO_DEFAULT_LOCATION_CODE", 2840)
        self.language_code = os.getenv("DATAFORSEO_DEFAULT_LANGUAGE_CODE", "en")
        self.device = os.getenv("DATAFORSEO_DEFAULT_DEVICE", "desktop").lower()
        self.serp_depth = env_int("DATAFORSEO_DEFAULT_SERP_DEPTH", DEFAULT_SERP_DEPTH)
        self.cache_ttl_seconds = (
            cache_ttl_seconds
            if cache_ttl_seconds is not None
            else env_int("DATAFORSEO_CACHE_TTL_SECONDS", 86400)
        )
        raw_cache_dir = cache_dir or Path(os.getenv("DATAFORSEO_CACHE_DIR", ".tmp/dataforseo-cache"))
        self.cache_dir = raw_cache_dir if raw_cache_dir.is_absolute() else self.repo_root / raw_cache_dir
        self.budget_usd = (
            float(budget_usd)
            if budget_usd is not None
            else float(env_float("DATAFORSEO_RUN_BUDGET_USD", 0.0) or 0.0)
        )
        self.max_requests = max_requests or env_int("DATAFORSEO_MAX_REQUESTS", DEFAULT_MAX_REQUESTS)
        self.max_keywords = max_keywords or env_int("DATAFORSEO_MAX_KEYWORDS", DEFAULT_MAX_KEYWORDS)
        self.max_backlink_opportunities = env_int(
            "DATAFORSEO_MAX_BACKLINK_OPPORTUNITIES", DEFAULT_BACKLINK_OPPORTUNITIES
        )
        self.has_dataforseo_credentials = bool(self.login and self.password)
        self.paid_env_enabled = env_bool("DATAFORSEO_PAID_ENABLED", False)
        self.paid_enabled = bool(allow_paid and self.paid_env_enabled and self.has_dataforseo_credentials)
        self.jina_fallback_enabled = env_bool("SEO_SERP_JINA_FALLBACK", False)
        self.jina_timeout_seconds = env_int("SEO_SERP_JINA_TIMEOUT_SECONDS", 30)
        self.pricing_as_of = pricing_as_of or os.getenv("DATAFORSEO_PRICING_AS_OF")
        self.pricing_estimates: dict[str, float] = {}
        for key in self.ENDPOINTS:
            env_name = "DATAFORSEO_ESTIMATE_" + re.sub(r"[^A-Z0-9]+", "_", key.upper()) + "_USD"
            configured = env_float(env_name)
            if configured is not None:
                self.pricing_estimates[key] = configured
        self.pricing_estimates.update(dict(pricing_estimates or {}))

        self.session = session or requests.Session()
        if self.has_dataforseo_credentials:
            credentials = f"{self.login}:{self.password}"
            encoded = base64.b64encode(credentials.encode("ascii")).decode("ascii")
            self.session.headers.update({
                "Authorization": f"Basic {encoded}",
                "Content-Type": "application/json",
            })
        self.sleep_fn = sleep_fn
        self.request_count = 0
        self.http_attempts = 0
        self.actual_cost_usd = 0.0
        self.estimated_committed_usd = 0.0

    def public_config(self) -> dict[str, Any]:
        return {
            "base_url": self.base_url,
            "credentials": "present" if self.has_dataforseo_credentials else "missing",
            "paid_env_enabled": self.paid_env_enabled,
            "paid_enabled_for_run": self.paid_enabled,
            "location_code": self.location_code,
            "language_code": self.language_code,
            "device": self.device,
            "serp_depth": self.serp_depth,
            "budget_usd": self.budget_usd,
            "max_requests": self.max_requests,
            "max_keywords": self.max_keywords,
            "cache_ttl_seconds": self.cache_ttl_seconds,
            "cache_dir": str(self.cache_dir),
            "pricing_as_of": self.pricing_as_of,
            "configured_price_keys": sorted(self.pricing_estimates),
        }

    def _locale(
        self,
        location_code: Optional[int],
        language_code: Optional[str],
        device: Optional[str],
        depth: Optional[int],
    ) -> dict[str, Any]:
        selected_device = (device or self.device).lower()
        if selected_device not in {"desktop", "mobile"}:
            raise ValueError("device must be 'desktop' or 'mobile'")
        return {
            "location_code": int(location_code or self.location_code),
            "language_code": language_code or self.language_code,
            "device": selected_device,
            "depth": int(depth or self.serp_depth),
        }

    def _provenance(
        self,
        *,
        source: str,
        endpoint: str,
        locale: Mapping[str, Any],
        request_timestamp: str,
        cache_status: str,
        reported_api_cost: float = 0.0,
        charged_cost: float = 0.0,
        data_timestamp: Optional[str] = None,
    ) -> dict[str, Any]:
        return {
            "source": source,
            "endpoint": endpoint,
            "request_timestamp": request_timestamp,
            "data_timestamp": data_timestamp,
            "location_code": locale.get("location_code"),
            "language_code": locale.get("language_code"),
            "device": locale.get("device"),
            "depth": locale.get("depth"),
            "reported_api_cost_usd": round(float(reported_api_cost or 0), 6),
            "charged_cost_usd": round(float(charged_cost or 0), 6),
            "cache_status": cache_status,
        }

    @staticmethod
    def _error(error_type: str, message: str, **details: Any) -> dict[str, Any]:
        return {"type": error_type, "message": message, **details}

    @staticmethod
    def classify_error(
        *,
        http_status: Optional[int] = None,
        status_code: Optional[int] = None,
        message: str = "",
    ) -> str:
        lowered = message.lower()
        if http_status in {401, 403} or status_code in {40100, 40104}:
            return "authentication_failure"
        if http_status == 402 or status_code in {40200, 40210} or "balance" in lowered or "fund" in lowered:
            return "insufficient_balance"
        if http_status == 429 or status_code in {40202, 40205, 40206, 40209} or "rate-limit" in lowered:
            return "rate_limit"
        if status_code == 40203:
            return "provider_cost_limit"
        if http_status in {400, 404, 405, 422} or (status_code and 40000 <= status_code < 50000):
            return "invalid_endpoint_or_payload"
        if http_status and http_status >= 500 or (status_code and status_code >= 50000):
            return "transient_server_failure"
        return "api_failure"

    def _cache_key(self, endpoint: str, tasks: list[dict[str, Any]]) -> str:
        canonical = json.dumps(
            {"endpoint": endpoint, "tasks": tasks},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _read_cache(self, key: str) -> Optional[dict[str, Any]]:
        path = self.cache_dir / f"{key}.json"
        if not path.is_file() or self.cache_ttl_seconds <= 0:
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            age = time.time() - float(payload.get("cached_at_epoch", 0))
            return payload.get("value") if age <= self.cache_ttl_seconds else None
        except (OSError, ValueError, json.JSONDecodeError):
            return None

    def _write_cache(self, key: str, value: Mapping[str, Any]) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        payload = {"cached_at_epoch": time.time(), "value": value}
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=self.cache_dir, prefix=".cache-", delete=False
        ) as handle:
            json.dump(payload, handle, ensure_ascii=False)
            temp_path = Path(handle.name)
        temp_path.replace(self.cache_dir / f"{key}.json")

    def estimate_cost(self, pricing_key: str, units: int) -> Optional[float]:
        if units <= 0:
            return 0.0
        unit_price = self.pricing_estimates.get(pricing_key)
        return round(float(unit_price) * max(0, units), 6) if unit_price is not None else None

    def estimate_plan(self, plan: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
        items = []
        total = 0.0
        unknown = []
        requires_pricing_date = False
        for row in plan:
            pricing_key = str(row.get("pricing_key") or "")
            units = int(row.get("units", 0) or 0)
            requires_pricing_date = requires_pricing_date or units > 0
            estimate = self.estimate_cost(pricing_key, units)
            items.append({**dict(row), "estimated_max_cost_usd": estimate})
            if estimate is None:
                unknown.append(pricing_key)
            else:
                total += estimate
        return {
            "items": items,
            "estimated_max_cost_usd": None if unknown else round(total, 6),
            "pricing_as_of": self.pricing_as_of,
            "pricing_date_missing": bool(requires_pricing_date and not self.pricing_as_of),
            "missing_price_keys": sorted(set(unknown)),
            "within_budget": (
                not unknown and (bool(self.pricing_as_of) or not requires_pricing_date)
                and total <= self.budget_usd
            ),
        }

    def _request(
        self,
        *,
        endpoint: str,
        tasks: list[dict[str, Any]],
        pricing_key: str,
        units: int,
        locale: Mapping[str, Any],
        max_retries: int = 2,
    ) -> dict[str, Any]:
        request_timestamp = utc_now()
        if not tasks:
            return {
                "ok": False,
                "data": None,
                "errors": [self._error("invalid_endpoint_or_payload", "No request tasks were supplied.")],
                "provenance": self._provenance(
                    source="dataforseo", endpoint=endpoint, locale=locale,
                    request_timestamp=request_timestamp, cache_status="not_checked"
                ),
            }
        if len(tasks) > MAX_BATCH_TASKS:
            return {
                "ok": False,
                "data": None,
                "errors": [self._error("invalid_endpoint_or_payload", f"Maximum batch size is {MAX_BATCH_TASKS} tasks.")],
                "provenance": self._provenance(
                    source="dataforseo", endpoint=endpoint, locale=locale,
                    request_timestamp=request_timestamp, cache_status="not_checked"
                ),
            }

        key = self._cache_key(endpoint, tasks)
        cached = self._read_cache(key)
        if cached is not None:
            cached = dict(cached)
            provenance = dict(cached.get("provenance") or {})
            provenance.update({"cache_status": "hit", "charged_cost_usd": 0.0})
            cached["provenance"] = provenance
            return cached

        base_provenance = self._provenance(
            source="dataforseo", endpoint=endpoint, locale=locale,
            request_timestamp=request_timestamp, cache_status="miss"
        )
        if not self.has_dataforseo_credentials:
            return {
                "ok": False, "data": None,
                "errors": [self._error("missing_credentials", "DataForSEO credentials are not configured.")],
                "provenance": base_provenance,
            }
        if not self.paid_enabled:
            return {
                "ok": False, "data": None,
                "errors": [self._error(
                    "paid_requests_disabled",
                    "Paid calls require DATAFORSEO_PAID_ENABLED=true and explicit per-run enablement."
                )],
                "provenance": base_provenance,
            }
        if self.request_count >= self.max_requests:
            return {
                "ok": False, "data": None,
                "errors": [self._error("request_limit", "Per-run DataForSEO request limit reached.")],
                "provenance": base_provenance,
            }
        estimated = self.estimate_cost(pricing_key, units)
        if estimated is None:
            return {
                "ok": False, "data": None,
                "errors": [self._error(
                    "cost_estimate_unavailable",
                    f"Configure a dated cost estimate for '{pricing_key}' before enabling paid calls."
                )],
                "provenance": base_provenance,
            }
        if not self.pricing_as_of:
            return {
                "ok": False, "data": None,
                "errors": [self._error(
                    "cost_estimate_unavailable",
                    "A DATAFORSEO_PRICING_AS_OF date is required before paid calls can use configured estimates."
                )],
                "provenance": base_provenance,
            }
        if self.actual_cost_usd + estimated > self.budget_usd:
            return {
                "ok": False, "data": None,
                "errors": [self._error(
                    "budget_exhausted",
                    "The next request could exceed the configured per-run budget.",
                    estimated_next_cost_usd=estimated,
                    actual_cost_usd=round(self.actual_cost_usd, 6),
                    budget_usd=self.budget_usd,
                )],
                "provenance": base_provenance,
            }

        self.request_count += 1
        self.estimated_committed_usd += estimated
        url = f"{self.base_url}{endpoint}"
        response: Optional[requests.Response] = None
        for attempt in range(max_retries + 1):
            self.http_attempts += 1
            try:
                response = self.session.post(url, json=tasks, timeout=60)
            except requests.RequestException as exc:
                if attempt < max_retries:
                    self.sleep_fn(2 ** attempt)
                    continue
                return {
                    "ok": False, "data": None,
                    "errors": [self._error("transient_server_failure", str(exc))],
                    "provenance": base_provenance,
                }
            if response.status_code == 429 or response.status_code >= 500:
                if attempt < max_retries:
                    self.sleep_fn(2 ** attempt)
                    continue
            break

        assert response is not None
        try:
            payload = response.json()
        except ValueError:
            error_type = self.classify_error(http_status=response.status_code, message="Non-JSON response")
            return {
                "ok": False, "data": None,
                "errors": [self._error(error_type, "DataForSEO returned a non-JSON response.", http_status=response.status_code)],
                "provenance": base_provenance,
            }

        top_status = int(payload.get("status_code", 0) or 0)
        top_message = str(payload.get("status_message") or "")
        tasks_payload = list(payload.get("tasks") or [])
        reported_cost = float(payload.get("cost", 0) or 0)
        if not reported_cost:
            reported_cost = sum(float(task.get("cost", 0) or 0) for task in tasks_payload)
        self.actual_cost_usd += reported_cost
        provenance = self._provenance(
            source="dataforseo", endpoint=endpoint, locale=locale,
            request_timestamp=request_timestamp, cache_status="miss",
            reported_api_cost=reported_cost, charged_cost=reported_cost,
        )

        errors = []
        if response.status_code >= 400 or top_status != 20000:
            errors.append(self._error(
                self.classify_error(
                    http_status=response.status_code,
                    status_code=top_status,
                    message=top_message,
                ),
                top_message or f"HTTP {response.status_code}",
                http_status=response.status_code,
                status_code=top_status,
            ))
        successful_tasks = []
        for task in tasks_payload:
            task_status = int(task.get("status_code", 0) or 0)
            if task_status == 20000:
                successful_tasks.append(task)
            else:
                message = str(task.get("status_message") or "Task failed")
                errors.append(self._error(
                    self.classify_error(status_code=task_status, message=message),
                    message,
                    status_code=task_status,
                    task_data=task.get("data"),
                ))
        if self.actual_cost_usd > self.budget_usd:
            errors.append(self._error(
                "budget_overrun_reported",
                "The provider-reported cost exceeded the configured estimate; further paid calls are blocked.",
                actual_cost_usd=round(self.actual_cost_usd, 6),
                budget_usd=self.budget_usd,
            ))

        result = {
            "ok": bool(successful_tasks) and not (top_status and top_status != 20000),
            "partial": bool(successful_tasks and errors),
            "data": payload,
            "successful_tasks": successful_tasks,
            "errors": errors,
            "provenance": provenance,
        }
        if successful_tasks:
            self._write_cache(key, result)
        return result

    def _extract_items(self, envelope: Mapping[str, Any]) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        provenance = dict(envelope.get("provenance") or {})
        for task in envelope.get("successful_tasks", []) or []:
            task_provenance = dict(task.get("_provenance") or provenance)
            for result in task.get("result", []) or []:
                for item in result.get("items", []) or []:
                    row = dict(item)
                    row["provenance"] = task_provenance
                    items.append(row)
        return items

    def _request_live_tasks(
        self,
        *,
        endpoint: str,
        tasks: list[dict[str, Any]],
        pricing_key: str,
        units_per_task: int,
        locale: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Execute Live endpoints that permit exactly one task per HTTP call."""
        if not tasks:
            return self._request(
                endpoint=endpoint, tasks=[], pricing_key=pricing_key,
                units=0, locale=locale,
            )

        successful_tasks: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        provenances: list[dict[str, Any]] = []
        responses: list[Any] = []
        for task in tasks:
            envelope = self._request(
                endpoint=endpoint,
                tasks=[task],
                pricing_key=pricing_key,
                units=units_per_task,
                locale=locale,
            )
            task_provenance = dict(envelope.get("provenance") or {})
            provenances.append(task_provenance)
            responses.append(envelope.get("data"))
            for successful in envelope.get("successful_tasks", []) or []:
                annotated = dict(successful)
                annotated["_provenance"] = task_provenance
                successful_tasks.append(annotated)
            errors.extend(envelope.get("errors") or [])

            error_types = {str(row.get("type")) for row in envelope.get("errors") or []}
            if error_types & {
                "authentication_failure", "insufficient_balance", "provider_cost_limit",
                "budget_exhausted", "budget_overrun_reported", "request_limit",
                "cost_estimate_unavailable",
            }:
                break

        cache_states = {str(row.get("cache_status") or "unknown") for row in provenances}
        combined_provenance = {
            "source": "dataforseo",
            "endpoint": endpoint,
            "request_timestamp": provenances[0].get("request_timestamp") if provenances else utc_now(),
            "data_timestamp": None,
            "location_code": locale.get("location_code"),
            "language_code": locale.get("language_code"),
            "device": locale.get("device"),
            "depth": locale.get("depth"),
            "reported_api_cost_usd": round(sum(float(row.get("reported_api_cost_usd") or 0) for row in provenances), 6),
            "charged_cost_usd": round(sum(float(row.get("charged_cost_usd") or 0) for row in provenances), 6),
            "cache_status": next(iter(cache_states)) if len(cache_states) == 1 else "mixed",
            "request_count": len(provenances),
        }
        return {
            "ok": bool(successful_tasks),
            "partial": bool(successful_tasks and errors),
            "data": responses,
            "successful_tasks": successful_tasks,
            "errors": errors,
            "provenance": combined_provenance,
        }

    def keyword_overview(
        self,
        keywords: Iterable[str],
        *,
        location_code: Optional[int] = None,
        language_code: Optional[str] = None,
    ) -> dict[str, Any]:
        selected = dedupe_keywords(keywords)[: self.max_keywords]
        locale = self._locale(location_code, language_code, self.device, DEFAULT_SERP_DEPTH)
        if not selected:
            envelope = self._request(
                endpoint=self.ENDPOINTS["keyword_overview"], tasks=[],
                pricing_key="keyword_overview", units=0, locale=locale,
            )
            return {**envelope, "items": []}
        task = {
            "keywords": selected,
            "location_code": locale["location_code"],
            "language_code": locale["language_code"],
            "include_serp_info": True,
        }
        envelope = self._request(
            endpoint=self.ENDPOINTS["keyword_overview"], tasks=[task],
            pricing_key="keyword_overview", units=len(selected), locale=locale,
        )
        rows = []
        for item in self._extract_items(envelope):
            info = dict(item.get("keyword_info") or {})
            properties = dict(item.get("keyword_properties") or {})
            intent = dict(item.get("search_intent_info") or {})
            serp_info = dict(item.get("serp_info") or {})
            data_timestamp = info.get("last_updated_time") or intent.get("last_updated_time")
            provenance = {**dict(item.get("provenance") or {}), "data_timestamp": data_timestamp}
            rows.append({
                "keyword": normalize_keyword(str(item.get("keyword") or "")),
                "search_volume": info.get("search_volume"),
                "cpc": info.get("cpc"),
                "competition": info.get("competition"),
                "keyword_difficulty": properties.get("keyword_difficulty"),
                "search_intent": intent.get("main_intent"),
                "secondary_intents": intent.get("foreign_intent") or [],
                "serp_features": serp_info.get("serp_item_types") or [],
                "serp_results_count": serp_info.get("se_results_count"),
                "monthly_searches": info.get("monthly_searches") or [],
                "provenance": provenance,
            })
        if envelope.get("ok") and not rows:
            envelope = dict(envelope)
            envelope["ok"] = False
            envelope["errors"] = list(envelope.get("errors") or []) + [
                self._error("empty_result", "DataForSEO returned no keyword overview items.")
            ]
        return {**envelope, "items": rows}

    def _keyword_batch(
        self,
        endpoint_key: str,
        keywords: Iterable[str],
        *,
        location_code: Optional[int] = None,
        language_code: Optional[str] = None,
    ) -> dict[str, Any]:
        selected = dedupe_keywords(keywords)[: self.max_keywords]
        locale = self._locale(location_code, language_code, self.device, DEFAULT_SERP_DEPTH)
        if not selected:
            envelope = self._request(
                endpoint=self.ENDPOINTS[endpoint_key], tasks=[],
                pricing_key=endpoint_key, units=0, locale=locale,
            )
            return {**envelope, "items": []}
        task = {
            "keywords": selected,
            "location_code": locale["location_code"],
            "language_code": locale["language_code"],
        }
        envelope = self._request(
            endpoint=self.ENDPOINTS[endpoint_key], tasks=[task],
            pricing_key=endpoint_key, units=len(selected), locale=locale,
        )
        items = self._extract_items(envelope)
        if envelope.get("ok") and not items:
            envelope = dict(envelope)
            envelope["ok"] = False
            envelope["errors"] = list(envelope.get("errors") or []) + [
                self._error("empty_result", f"DataForSEO returned no items for {endpoint_key}.")
            ]
        return {**envelope, "items": items}

    def search_intent(self, keywords: Iterable[str], **locale: Any) -> dict[str, Any]:
        return self._keyword_batch("search_intent", keywords, **locale)

    def bulk_keyword_difficulty(self, keywords: Iterable[str], **locale: Any) -> dict[str, Any]:
        return self._keyword_batch("bulk_keyword_difficulty", keywords, **locale)

    def historical_keyword_data(self, keywords: Iterable[str], **locale: Any) -> dict[str, Any]:
        return self._keyword_batch("historical_keyword_data", keywords, **locale)

    def _seed_keyword_tasks(
        self,
        endpoint_key: str,
        keywords: Iterable[str],
        *,
        limit: int,
        location_code: Optional[int] = None,
        language_code: Optional[str] = None,
    ) -> dict[str, Any]:
        selected = dedupe_keywords(keywords)[: self.max_keywords]
        locale = self._locale(location_code, language_code, self.device, DEFAULT_SERP_DEPTH)
        tasks = [
            {
                "keyword": keyword,
                "location_code": locale["location_code"],
                "language_code": locale["language_code"],
                "limit": limit,
            }
            for keyword in selected
        ]
        envelope = self._request_live_tasks(
            endpoint=self.ENDPOINTS[endpoint_key], tasks=tasks,
            pricing_key=endpoint_key, units_per_task=1, locale=locale,
        )
        return {**envelope, "items": self._extract_items(envelope)}

    def related_keywords(self, keywords: Iterable[str], *, limit: int = 50, **locale: Any) -> dict[str, Any]:
        return self._seed_keyword_tasks("related_keywords", keywords, limit=limit, **locale)

    def keyword_suggestions(self, keywords: Iterable[str], *, limit: int = 50, **locale: Any) -> dict[str, Any]:
        return self._seed_keyword_tasks("keyword_suggestions", keywords, limit=limit, **locale)

    def keyword_ideas(
        self,
        keywords: Iterable[str],
        *,
        limit: int = 50,
        location_code: Optional[int] = None,
        language_code: Optional[str] = None,
    ) -> dict[str, Any]:
        """Return category-adjacent ideas using one Live task with a keywords array."""
        selected = dedupe_keywords(keywords)[: self.max_keywords]
        selected_locale = self._locale(location_code, language_code, self.device, DEFAULT_SERP_DEPTH)
        tasks = [{
            "keywords": selected,
            "location_code": selected_locale["location_code"],
            "language_code": selected_locale["language_code"],
            "limit": limit,
        }] if selected else []
        envelope = self._request(
            endpoint=self.ENDPOINTS["keyword_ideas"], tasks=tasks,
            pricing_key="keyword_ideas", units=1 if tasks else 0, locale=selected_locale,
        )
        return {**envelope, "items": self._extract_items(envelope)}

    def _google_locale(self, location_code: int, language_code: str) -> dict[str, str]:
        configured_gl = os.getenv("DATAFORSEO_JINA_GL")
        if configured_gl:
            gl = configured_gl.lower()
        else:
            gl = {2840: "us", 2250: "fr", 2826: "gb", 2276: "de", 2724: "es"}.get(location_code, "us")
        return {"gl": gl, "hl": language_code}

    def _fetch_serp_via_jina(self, keyword: str, locale: Mapping[str, Any], depth: int) -> dict[str, Any]:
        request_timestamp = utc_now()
        google_locale = self._google_locale(int(locale["location_code"]), str(locale["language_code"]))
        google_url = (
            f"http://www.google.com/search?q={quote_plus(keyword)}"
            f"&hl={google_locale['hl']}&gl={google_locale['gl']}&num={min(depth, 10)}&pws=0"
        )
        endpoint = "https://r.jina.ai/http://www.google.com/search"
        provenance = self._provenance(
            source="jina_fallback", endpoint=endpoint, locale={**dict(locale), "depth": min(depth, 10)},
            request_timestamp=request_timestamp, cache_status="not_cached",
        )
        try:
            response = requests.get(f"https://r.jina.ai/{google_url}", timeout=self.jina_timeout_seconds)
            response.raise_for_status()
        except requests.RequestException as exc:
            return {
                "keyword": keyword, "organic_results": [], "serp_features": [],
                "dominant_top_five_page_type": "unknown", "site_results": [],
                "error": self._error("fallback_result", f"Jina fallback failed: {exc}"),
                "provenance": provenance,
            }
        pattern = re.compile(r"^\[###\s+(.+?)\]\((https?://[^)\s]+)\)\s*$", re.MULTILINE)
        organic = []
        for rank, (raw_title, url) in enumerate(pattern.findall(response.text)[: min(depth, 10)], 1):
            row = {
                "organic_rank": rank,
                "absolute_rank": rank,
                "url": normalize_url(url),
                "domain": normalize_domain(url),
                "title": re.sub(r"\s+", " ", raw_title).strip(),
                "description": None,
                "breadcrumb": None,
                "result_type": "organic",
                "freshness": None,
            }
            row["page_type"] = classify_page_type({**row, "type": "organic"})
            row["provenance"] = provenance
            organic.append(row)
        features = []
        if "AI Overview" in response.text:
            features.append("ai_overview")
        if "People also ask" in response.text:
            features.append("people_also_ask")
        return {
            "keyword": keyword,
            "organic_results": organic,
            "serp_features": features,
            "dominant_top_five_page_type": dominant_page_type(organic),
            "site_results": [],
            "provenance": provenance,
            "warning": self._error(
                "fallback_result",
                "This is a Jina-rendered Google snapshot, not DataForSEO data; volume and difficulty are unavailable."
            ),
        }

    def serp_batch(
        self,
        keywords: Iterable[str],
        *,
        target_domain: Optional[str] = None,
        location_code: Optional[int] = None,
        language_code: Optional[str] = None,
        device: Optional[str] = None,
        depth: int = DEFAULT_SERP_DEPTH,
        allow_deep: bool = False,
        use_fallback: bool = True,
    ) -> dict[str, Any]:
        if depth > DEFAULT_SERP_DEPTH and not allow_deep:
            raise ValueError("SERP depth above 10 requires explicit allow_deep=True.")
        selected = dedupe_keywords(keywords)[: self.max_keywords]
        locale = self._locale(location_code, language_code, device, depth)
        tasks = [
            {
                "keyword": keyword,
                "location_code": locale["location_code"],
                "language_code": locale["language_code"],
                "device": locale["device"],
                "os": "windows" if locale["device"] == "desktop" else "android",
                "depth": depth,
            }
            for keyword in selected
        ]
        envelope = self._request_live_tasks(
            endpoint=self.ENDPOINTS["serp_live_advanced"], tasks=tasks,
            pricing_key="serp_live_advanced", units_per_task=max(1, (depth + 9) // 10), locale=locale,
        )
        normalized_target = normalize_domain(target_domain or "")
        results = []
        for task in envelope.get("successful_tasks", []) or []:
            task_provenance = dict(task.get("_provenance") or envelope.get("provenance") or {})
            task_keyword = normalize_keyword(str((task.get("data") or {}).get("keyword") or ""))
            for raw_result in task.get("result", []) or []:
                organic = []
                features = []
                for item in raw_result.get("items", []) or []:
                    item_type = str(item.get("type") or "unknown")
                    if item_type != "organic":
                        features.append(item_type)
                        continue
                    row = {
                        "organic_rank": item.get("rank_group"),
                        "absolute_rank": item.get("rank_absolute"),
                        "url": normalize_url(str(item.get("url") or "")),
                        "domain": normalize_domain(str(item.get("domain") or item.get("url") or "")),
                        "title": item.get("title"),
                        "description": item.get("description"),
                        "breadcrumb": item.get("breadcrumb"),
                        "result_type": item_type,
                        "freshness": item.get("timestamp") or item.get("date"),
                        "provenance": {
                            **task_provenance,
                            "data_timestamp": raw_result.get("datetime"),
                        },
                    }
                    row["page_type"] = classify_page_type({**row, "type": item_type})
                    organic.append(row)
                site_results = [row for row in organic if normalized_target and row["domain"] == normalized_target]
                results.append({
                    "keyword": task_keyword or normalize_keyword(str(raw_result.get("keyword") or "")),
                    "organic_results": organic[:depth],
                    "serp_features": sorted(
                        feature for feature in set(features + list(raw_result.get("item_types") or []))
                        if feature != "organic"
                    ),
                    "dominant_top_five_page_type": dominant_page_type(organic),
                    "site_results": site_results,
                    "multiple_site_pages": len(site_results) > 1,
                    "provenance": {
                        **task_provenance,
                        "data_timestamp": raw_result.get("datetime"),
                    },
                })

        if not results and use_fallback and self.jina_fallback_enabled:
            results = [self._fetch_serp_via_jina(keyword, locale, depth) for keyword in selected]
            return {
                "ok": bool(results), "partial": False, "results": results,
                "errors": list(envelope.get("errors") or []),
                "provenance": self._provenance(
                    source="jina_fallback", endpoint="https://r.jina.ai/http://www.google.com/search",
                    locale=locale, request_timestamp=utc_now(), cache_status="not_cached"
                ),
            }
        if envelope.get("ok") and not results:
            envelope = dict(envelope)
            envelope["ok"] = False
            envelope["errors"] = list(envelope.get("errors") or []) + [
                self._error("empty_result", "DataForSEO returned no SERP results.")
            ]
        return {**envelope, "results": results}

    def get_serp_data(
        self,
        keyword: str,
        location_code: Optional[int] = None,
        limit: int = DEFAULT_SERP_DEPTH,
        *,
        language_code: Optional[str] = None,
        device: Optional[str] = None,
        allow_deep: bool = False,
    ) -> dict[str, Any]:
        batch = self.serp_batch(
            [keyword], location_code=location_code, language_code=language_code,
            device=device, depth=limit, allow_deep=allow_deep,
        )
        if batch.get("results"):
            return dict(batch["results"][0])
        return {
            "keyword": normalize_keyword(keyword), "organic_results": [], "serp_features": [],
            "errors": batch.get("errors") or [], "provenance": batch.get("provenance") or {},
        }

    def get_rankings(
        self,
        domain: str,
        keywords: Iterable[str],
        location_code: Optional[int] = None,
        language_code: Optional[str] = None,
        *,
        device: Optional[str] = None,
        depth: int = DEFAULT_SERP_DEPTH,
        allow_deep: bool = False,
    ) -> list[dict[str, Any]]:
        batch = self.serp_batch(
            keywords, target_domain=domain, location_code=location_code,
            language_code=language_code, device=device, depth=depth, allow_deep=allow_deep,
        )
        rankings = []
        for result in batch.get("results", []) or []:
            matches = list(result.get("site_results") or [])
            if not matches:
                normalized = normalize_domain(domain)
                matches = [row for row in result.get("organic_results", []) if row.get("domain") == normalized]
            best = min(matches, key=lambda row: row.get("organic_rank") or 9999) if matches else {}
            rankings.append({
                "keyword": result.get("keyword"),
                "domain": normalize_domain(domain),
                "organic_position": best.get("organic_rank"),
                "absolute_position": best.get("absolute_rank"),
                "url": best.get("url"),
                "ranking": bool(best),
                "matching_results": matches,
                "multiple_domain_results": len(matches) > 1,
                "provenance": result.get("provenance"),
            })
        return rankings

    def _single_task_endpoint(
        self,
        endpoint_key: str,
        task: Mapping[str, Any],
        *,
        units: int = 1,
        location_code: Optional[int] = None,
        language_code: Optional[str] = None,
        device: Optional[str] = None,
        depth: int = DEFAULT_SERP_DEPTH,
    ) -> dict[str, Any]:
        locale = self._locale(location_code, language_code, device, depth)
        payload = {**dict(task)}
        if endpoint_key.startswith("backlinks_"):
            pass
        else:
            payload.setdefault("location_code", locale["location_code"])
            payload.setdefault("language_code", locale["language_code"])
        envelope = self._request(
            endpoint=self.ENDPOINTS[endpoint_key], tasks=[payload],
            pricing_key=endpoint_key, units=units, locale=locale,
        )
        return {**envelope, "items": self._extract_items(envelope)}

    def ranked_keywords(self, domain: str, *, limit: int = 100, **locale: Any) -> dict[str, Any]:
        return self._single_task_endpoint("ranked_keywords", {"target": normalize_domain(domain), "limit": limit}, **locale)

    def serp_competitors(self, keywords: Iterable[str], *, limit: int = 20, **locale: Any) -> dict[str, Any]:
        selected = dedupe_keywords(keywords)[: self.max_keywords]
        return self._single_task_endpoint("serp_competitors", {"keywords": selected, "limit": limit}, units=len(selected), **locale)

    def competitors_domain(self, domain: str, *, limit: int = 50, **locale: Any) -> dict[str, Any]:
        return self._single_task_endpoint("competitors_domain", {"target": normalize_domain(domain), "limit": limit}, **locale)

    def domain_intersection(self, target1: str, target2: str, *, limit: int = 100, **locale: Any) -> dict[str, Any]:
        return self._single_task_endpoint(
            "domain_intersection",
            {"target1": normalize_domain(target1), "target2": normalize_domain(target2), "limit": limit},
            **locale,
        )

    def page_intersection(self, pages: Mapping[str, str], *, limit: int = 100, **locale: Any) -> dict[str, Any]:
        normalized_pages = {key: normalize_url(value) for key, value in pages.items()}
        return self._single_task_endpoint("page_intersection", {"pages": normalized_pages, "limit": limit}, **locale)

    def relevant_pages(
        self,
        domain: str,
        *,
        limit: int = 100,
        offset: int = 0,
        order_by: Optional[Iterable[str]] = None,
        item_types: Optional[Iterable[str]] = None,
        ignore_synonyms: bool = True,
        historical_serp_mode: str = "live",
        **locale: Any,
    ) -> dict[str, Any]:
        """Return a domain's pages with estimated organic ranking and traffic metrics."""
        if not 1 <= int(limit) <= 1000:
            raise ValueError("Relevant Pages limit must be between 1 and 1000.")
        if int(offset) < 0:
            raise ValueError("Relevant Pages offset must be zero or greater.")
        if historical_serp_mode not in {"live", "lost", "all"}:
            raise ValueError("historical_serp_mode must be live, lost, or all.")
        task = {
            "target": normalize_domain(domain),
            "limit": int(limit),
            "offset": int(offset),
            "order_by": list(order_by or ["metrics.organic.etv,desc"]),
            "item_types": list(item_types or ["organic"]),
            "ignore_synonyms": bool(ignore_synonyms),
            "historical_serp_mode": historical_serp_mode,
        }
        return self._single_task_endpoint("relevant_pages", task, **locale)

    def domain_rank_overview(self, domain: str, **locale: Any) -> dict[str, Any]:
        return self._single_task_endpoint("domain_rank_overview", {"target": normalize_domain(domain)}, **locale)

    def backlinks_summary(self, target: str, **locale: Any) -> dict[str, Any]:
        return self._single_task_endpoint("backlinks_summary", {"target": normalize_target(target)}, **locale)

    def backlinks(
        self,
        target: str,
        *,
        limit: int = 1000,
        offset: int = 0,
        dofollow_only: bool = False,
        live_only: bool = True,
        include_subdomains: bool = True,
        exclude_internal_backlinks: bool = True,
        order_by: Optional[Iterable[str]] = None,
        **locale: Any,
    ) -> dict[str, Any]:
        """Return unique referring-page backlinks for a domain, subdomain, or page."""
        if not 1 <= int(limit) <= 1000:
            raise ValueError("Backlinks limit must be between 1 and 1000.")
        if int(offset) < 0:
            raise ValueError("Backlinks offset must be zero or greater.")
        task: dict[str, Any] = {
            "target": normalize_target(target),
            "mode": "as_is",
            "limit": int(limit),
            "offset": int(offset),
            "backlinks_status_type": "live" if live_only else "all",
            "include_subdomains": bool(include_subdomains),
            "exclude_internal_backlinks": bool(exclude_internal_backlinks),
            "order_by": list(order_by or ["rank,desc"]),
        }
        if dofollow_only:
            task["filters"] = ["dofollow", "=", True]
        return self._single_task_endpoint("backlinks", task, **locale)

    def referring_domains(self, target: str, *, limit: int = 100, **locale: Any) -> dict[str, Any]:
        return self._single_task_endpoint(
            "backlinks_referring_domains",
            {"target": normalize_target(target), "limit": limit, "backlinks_status_type": "live"},
            **locale,
        )

    def backlink_domain_intersection(
        self,
        targets: Mapping[str, str],
        *,
        exclude_targets: Optional[Iterable[str]] = None,
        limit: int = 100,
        **locale: Any,
    ) -> dict[str, Any]:
        normalized_targets = {key: normalize_domain(value) for key, value in targets.items()}
        task = {
            "targets": normalized_targets,
            "exclude_targets": [normalize_domain(value) for value in (exclude_targets or [])],
            "limit": limit,
            "backlinks_status_type": "live",
        }
        return self._single_task_endpoint("backlinks_domain_intersection", task, **locale)

    def backlink_anchors(self, target: str, *, limit: int = 100, **locale: Any) -> dict[str, Any]:
        return self._single_task_endpoint(
            "backlinks_anchors",
            {"target": normalize_target(target), "limit": limit, "backlinks_status_type": "live"},
            **locale,
        )

    # Compatibility wrappers with corrected semantics.
    def get_keyword_ideas(self, seed_keyword: str, location_code: Optional[int] = None, limit: int = 100) -> list[dict[str, Any]]:
        return self.keyword_ideas([seed_keyword], location_code=location_code, limit=limit).get("items", [])

    def get_questions(self, keyword: str, location_code: Optional[int] = None, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.related_keywords([keyword], location_code=location_code, limit=limit).get("items", [])
        prefixes = ("how", "what", "why", "when", "where", "who", "can", "should", "is", "are", "does")
        return [row for row in rows if normalize_keyword(str(row.get("keyword_data", {}).get("keyword") or "")).startswith(prefixes)]

    def get_domain_metrics(self, domain: str) -> dict[str, Any]:
        return self.domain_rank_overview(domain)

    def analyze_competitor(self, competitor_domain: str, keywords: Iterable[str], your_domain: Optional[str] = None) -> dict[str, Any]:
        competitor = self.get_rankings(competitor_domain, keywords)
        yours = self.get_rankings(your_domain, keywords) if your_domain else []
        yours_by_keyword = {row["keyword"]: row for row in yours}
        comparison = []
        for row in competitor:
            own = yours_by_keyword.get(row["keyword"], {})
            competitor_position = row.get("organic_position")
            your_position = own.get("organic_position")
            comparison.append({
                "keyword": row.get("keyword"),
                "competitor_position": competitor_position,
                "your_position": your_position,
                "gap": (your_position - competitor_position) if your_position and competitor_position else None,
                "provenance": row.get("provenance"),
            })
        return {"competitor": normalize_domain(competitor_domain), "your_domain": normalize_domain(your_domain or ""), "comparison": comparison}

    def check_ranking_history(self, domain: str, keyword: str, months_back: int = 3) -> dict[str, Any]:
        return {
            "ok": False,
            "error": self._error(
                "unsupported_semantics",
                "The former ranking_history endpoint was not a valid DataForSEO v3 implementation. "
                "Use dated GSC query/page rows for Site ranking trends; use historical_keyword_data only for keyword demand history.",
            ),
            "domain": normalize_domain(domain),
            "keyword": normalize_keyword(keyword),
            "months_back": months_back,
            "source": "none",
        }

    def cost_summary(self) -> dict[str, Any]:
        return {
            "budget_usd": self.budget_usd,
            "estimated_committed_usd": round(self.estimated_committed_usd, 6),
            "actual_cost_usd": round(self.actual_cost_usd, 6),
            "remaining_budget_usd": round(max(0.0, self.budget_usd - self.actual_cost_usd), 6),
            "request_count": self.request_count,
            "http_attempts": self.http_attempts,
            "max_requests": self.max_requests,
            "pricing_as_of": self.pricing_as_of,
        }


if __name__ == "__main__":
    client = DataForSEO(allow_paid=False)
    print(json.dumps(client.public_config(), indent=2))
