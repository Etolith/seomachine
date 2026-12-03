"""
Google Search Console Data Integration

Fetches search performance, keyword rankings, and SERP data.
"""

import os
import gzip
import json
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Any, Set
from googleapiclient.discovery import build
from google.oauth2 import service_account

class GoogleSearchConsole:
    """Google Search Console data fetcher"""

    def __init__(self, site_url: Optional[str] = None, credentials_path: Optional[str] = None, read_write: bool = False):
        """
        Initialize GSC client

        Args:
            site_url: Site URL (e.g., "https://example.com")
            credentials_path: Path to credentials JSON
            read_write: If True, use webmasters scope (needed for sitemap submit/delete).
                        Default stays webmasters.readonly.
        """
        raw_site_url = site_url or os.getenv('GSC_SITE_URL')
        self.site_url = raw_site_url
        credentials_path = credentials_path or os.getenv('GSC_CREDENTIALS_PATH')

        if not self.site_url:
            raise ValueError("GSC_SITE_URL must be provided or set in environment")

        # URL-prefix properties in Search Console are slash-sensitive.
        # Normalize "https://example.com" -> "https://example.com/" to avoid URL Inspection 403s.
        if (
            self.site_url.startswith('http://') or self.site_url.startswith('https://')
        ) and not self.site_url.endswith('/'):
            self.site_url = f"{self.site_url}/"

        if not credentials_path or not os.path.exists(credentials_path):
            raise ValueError(f"Credentials file not found: {credentials_path}")

        self.credentials_path = credentials_path
        self.read_write = read_write

        scope = 'https://www.googleapis.com/auth/webmasters' if read_write else 'https://www.googleapis.com/auth/webmasters.readonly'

        credentials = service_account.Credentials.from_service_account_file(
            credentials_path,
            scopes=[scope]
        )

        self.service = build('searchconsole', 'v1', credentials=credentials)

    def _site_base_url(self) -> str:
        """
        Return a normalized absolute base URL for URL-level operations.

        GSC can use domain properties in the form "sc-domain:example.com".
        URL inspection and auxiliary HTTP checks need a concrete absolute URL.
        """
        if self.site_url.startswith('sc-domain:'):
            domain = self.site_url.split(':', 1)[1].strip()
            return f"https://{domain}"
        return self.site_url

    def _normalize_url(self, url: str) -> str:
        """Normalize a URL/path to an absolute URL."""
        if url.startswith('http://') or url.startswith('https://'):
            return url

        base = self._site_base_url().rstrip('/') + '/'
        return urllib.parse.urljoin(base, url.lstrip('/'))

    def _fetch_json(self, url: str, timeout: int = 30) -> Dict[str, Any]:
        """Fetch and parse JSON from a URL."""
        request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode('utf-8'))

    def get_keyword_positions(
        self,
        days: int = 30,
        limit: int = 1000
    ) -> List[Dict[str, Any]]:
        """
        Get keyword rankings and performance

        Args:
            days: Number of days to analyze
            limit: Max number of keywords to return

        Returns:
            List of keywords with position, clicks, impressions
        """
        start_date = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')
        end_date = datetime.now().strftime('%Y-%m-%d')

        request = {
            'startDate': start_date,
            'endDate': end_date,
            'dimensions': ['query'],
            'rowLimit': limit,
            'dimensionFilterGroups': []
        }

        response = self.service.searchanalytics().query(
            siteUrl=self.site_url,
            body=request
        ).execute()

        results = []
        for row in response.get('rows', []):
            query = row['keys'][0]
            results.append({
                'keyword': query,
                'clicks': row['clicks'],
                'impressions': row['impressions'],
                'ctr': row['ctr'],
                'position': round(row['position'], 1)
            })

        # Sort by impressions (potential)
        results.sort(key=lambda x: x['impressions'], reverse=True)

        return results

    def get_query_page_performance(
        self,
        days: int = 30,
        row_limit: int = 25000,
        end_lag_days: int = 3,
        include_previous: bool = True,
    ) -> Dict[str, Any]:
        """Return dated query/page rows for GSC-first opportunity analysis.

        The default window ends three days ago because Search Console's freshest
        rows can still change. CTR remains a fraction, matching the API.
        """
        if days < 1:
            raise ValueError("days must be at least 1")
        if not 1 <= row_limit <= 25000:
            raise ValueError("row_limit must be between 1 and 25000")

        end = (datetime.now() - timedelta(days=end_lag_days)).date()
        start = end - timedelta(days=days - 1)

        def fetch(period_start: Any, period_end: Any) -> List[Dict[str, Any]]:
            body = {
                'startDate': period_start.isoformat(),
                'endDate': period_end.isoformat(),
                'dimensions': ['query', 'page'],
                'rowLimit': row_limit,
                'dataState': 'final',
            }
            response = self.service.searchanalytics().query(
                siteUrl=self.site_url,
                body=body,
            ).execute()
            rows = []
            for row in response.get('rows', []):
                keys = row.get('keys', [])
                if len(keys) < 2:
                    continue
                rows.append({
                    'query': keys[0],
                    'page': keys[1],
                    'clicks': float(row.get('clicks', 0) or 0),
                    'impressions': float(row.get('impressions', 0) or 0),
                    'ctr': float(row.get('ctr', 0) or 0),
                    'position': round(float(row.get('position', 0) or 0), 2),
                })
            return rows

        current_rows = fetch(start, end)
        previous = None
        if include_previous:
            previous_end = start - timedelta(days=1)
            previous_start = previous_end - timedelta(days=days - 1)
            previous = {
                'start_date': previous_start.isoformat(),
                'end_date': previous_end.isoformat(),
                'rows': fetch(previous_start, previous_end),
            }

        return {
            'source': 'google_search_console',
            'site_url': self.site_url,
            'data_state': 'final',
            'end_lag_days': end_lag_days,
            'current': {
                'start_date': start.isoformat(),
                'end_date': end.isoformat(),
                'rows': current_rows,
            },
            'previous': previous,
            'requested_row_limit': row_limit,
        }

    def get_quick_wins(
        self,
        days: int = 30,
        position_min: int = 11,
        position_max: int = 20,
        min_impressions: int = 50,
        prioritize_commercial: bool = True
    ) -> List[Dict[str, Any]]:
        """
        Find "quick win" opportunities - keywords ranking 11-20

        These are closest to page 1 and easiest to improve.

        Args:
            days: Number of days to analyze
            position_min: Minimum position (default 11)
            position_max: Maximum position (default 20)
            min_impressions: Minimum impressions threshold
            prioritize_commercial: Weight score by commercial intent (default True)

        Returns:
            List of quick win opportunities
        """
        all_keywords = self.get_keyword_positions(days=days)

        quick_wins = []
        for kw in all_keywords:
            if (position_min <= kw['position'] <= position_max and
                kw['impressions'] >= min_impressions):

                keyword = kw['keyword'].lower()

                # Calculate commercial intent score (0.1 to 3.0)
                commercial_intent = self._calculate_commercial_intent(keyword)

                # Calculate opportunity score
                # Factors: impressions, proximity to page 1, commercial intent
                distance_from_10 = kw['position'] - 10
                base_score = kw['impressions'] / (distance_from_10 + 1)

                if prioritize_commercial:
                    opportunity_score = base_score * commercial_intent
                else:
                    opportunity_score = base_score

                quick_wins.append({
                    **kw,
                    'commercial_intent': commercial_intent,
                    'commercial_intent_category': self._get_intent_category(commercial_intent),
                    'opportunity_score': round(opportunity_score, 2),
                    'priority': 'high' if kw['position'] <= 15 else 'medium'
                })

        # Sort by opportunity score
        quick_wins.sort(key=lambda x: x['opportunity_score'], reverse=True)

        return quick_wins

    def _calculate_commercial_intent(self, keyword: str) -> float:
        """
        Calculate commercial intent score for a keyword

        Returns:
            Float between 0.1 (informational) and 3.0 (transactional)
        """
        keyword = keyword.lower()

        # HIGH INTENT (3.0): Transactional - ready to buy
        high_intent_terms = [
            'pricing', 'price', 'cost', 'buy', 'purchase', 'vs', 'versus',
            'alternative', 'alternatives', 'best', 'top', 'review', 'reviews',
            'comparison', 'compare', 'plan', 'plans', 'trial', 'free trial',
            'discount', 'coupon', 'deal', 'hosting', 'service', 'services',
            'platform', 'software', 'tool', 'tools', 'solution', 'solutions',
            'provider', 'providers'
        ]

        # MEDIUM-HIGH INTENT (2.0): Commercial investigation
        medium_high_intent = [
            'how to', 'guide', 'tutorial', 'tips', 'strategies', 'examples',
            'ideas', 'ways to', 'for business', 'for companies', 'professional',
            'analytics', 'monetization', 'monetize', 'grow', 'increase',
            'improve', 'optimize', 'setup', 'set up'
        ]

        # MEDIUM INTENT (1.0): Informational with potential
        medium_intent = [
            'what is', 'how does', 'why', 'benefits', 'features',
            'podcast', 'podcasting', 'media', 'video', 'rss', 'marketing'
        ]

        # LOW INTENT (0.1): Pure informational/celebrity/news
        low_intent_terms = [
            'who is', 'biography', 'age', 'net worth', 'height', 'wife',
            'husband', 'dating', 'married', 'death', 'died', 'born',
            'pewdiepie', 'youtube stars', 'celebrity', 'famous'
        ]

        # Check for low intent first (these override everything)
        for term in low_intent_terms:
            if term in keyword:
                return 0.1

        # Check for high intent
        for term in high_intent_terms:
            if term in keyword:
                return 3.0

        # Check for medium-high intent
        for term in medium_high_intent:
            if term in keyword:
                return 2.0

        # Check for medium intent
        for term in medium_intent:
            if term in keyword:
                return 1.0

        # Default: low-medium intent
        return 0.5

    def _get_intent_category(self, score: float) -> str:
        """Get human-readable intent category"""
        if score >= 2.5:
            return 'Transactional'
        elif score >= 1.5:
            return 'Commercial Investigation'
        elif score >= 0.8:
            return 'Informational (Relevant)'
        else:
            return 'Informational (Low Value)'

    def get_page_performance(
        self,
        url: str,
        days: int = 30
    ) -> Dict[str, Any]:
        """
        Get search performance for a specific page

        Args:
            url: Page URL or path
            days: Number of days to analyze

        Returns:
            Dict with page performance data
        """
        start_date = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')
        end_date = datetime.now().strftime('%Y-%m-%d')

        # Get page-level data
        request = {
            'startDate': start_date,
            'endDate': end_date,
            'dimensions': ['page'],
            'dimensionFilterGroups': [{
                'filters': [{
                    'dimension': 'page',
                    'operator': 'equals' if url.startswith('http') else 'contains',
                    'expression': url
                }]
            }]
        }

        response = self.service.searchanalytics().query(
            siteUrl=self.site_url,
            body=request
        ).execute()

        if not response.get('rows'):
            return {'url': url, 'error': 'No data found'}

        row = response['rows'][0]

        page_data = {
            'url': row['keys'][0],
            'clicks': row['clicks'],
            'impressions': row['impressions'],
            'ctr': round(row['ctr'] * 100, 2),
            'avg_position': round(row['position'], 1)
        }

        # Get keywords for this page
        keywords_request = {
            'startDate': start_date,
            'endDate': end_date,
            'dimensions': ['query'],
            'dimensionFilterGroups': [{
                'filters': [{
                    'dimension': 'page',
                    'operator': 'equals' if url.startswith('http') else 'contains',
                    'expression': url
                }]
            }],
            'rowLimit': 50
        }

        keywords_response = self.service.searchanalytics().query(
            siteUrl=self.site_url,
            body=keywords_request
        ).execute()

        keywords = []
        for kw_row in keywords_response.get('rows', []):
            keywords.append({
                'keyword': kw_row['keys'][0],
                'clicks': kw_row['clicks'],
                'impressions': kw_row['impressions'],
                'position': round(kw_row['position'], 1)
            })

        keywords.sort(key=lambda x: x['clicks'], reverse=True)
        page_data['top_keywords'] = keywords[:10]

        return page_data

    def get_low_ctr_pages(
        self,
        days: int = 30,
        ctr_threshold: float = 0.03,  # 3%
        min_impressions: int = 100,
        path_filter: Optional[str] = "/blog/"
    ) -> List[Dict[str, Any]]:
        """
        Find pages with high impressions but low CTR

        These need better titles/descriptions.

        Args:
            days: Number of days to analyze
            ctr_threshold: CTR below this is considered low
            min_impressions: Minimum impressions to consider
            path_filter: Filter by path

        Returns:
            List of pages with low CTR
        """
        start_date = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')
        end_date = datetime.now().strftime('%Y-%m-%d')

        request = {
            'startDate': start_date,
            'endDate': end_date,
            'dimensions': ['page'],
            'rowLimit': 1000
        }

        if path_filter:
            request['dimensionFilterGroups'] = [{
                'filters': [{
                    'dimension': 'page',
                    'operator': 'contains',
                    'expression': path_filter
                }]
            }]

        response = self.service.searchanalytics().query(
            siteUrl=self.site_url,
            body=request
        ).execute()

        low_ctr = []
        for row in response.get('rows', []):
            impressions = row['impressions']
            ctr = row['ctr']

            if impressions >= min_impressions and ctr < ctr_threshold:
                # Calculate potential clicks if CTR improved
                target_ctr = 0.05  # 5% target
                potential_clicks = int(impressions * target_ctr)
                missed_clicks = potential_clicks - row['clicks']

                low_ctr.append({
                    'url': row['keys'][0],
                    'impressions': impressions,
                    'clicks': row['clicks'],
                    'ctr': round(ctr * 100, 2),
                    'avg_position': round(row['position'], 1),
                    'potential_clicks': potential_clicks,
                    'missed_clicks': missed_clicks,
                    'priority': 'high' if missed_clicks > 50 else 'medium'
                })

        # Sort by missed opportunity
        low_ctr.sort(key=lambda x: x['missed_clicks'], reverse=True)

        return low_ctr

    def get_trending_queries(
        self,
        days_recent: int = 7,
        days_comparison: int = 30,
        min_impressions: int = 20
    ) -> List[Dict[str, Any]]:
        """
        Find queries gaining traction (rising impressions)

        Args:
            days_recent: Recent period to analyze
            days_comparison: Previous period to compare against
            min_impressions: Minimum impressions in recent period

        Returns:
            List of trending queries
        """
        # Get recent data
        recent_end = datetime.now().strftime('%Y-%m-%d')
        recent_start = (datetime.now() - timedelta(days=days_recent)).strftime('%Y-%m-%d')

        recent_request = {
            'startDate': recent_start,
            'endDate': recent_end,
            'dimensions': ['query'],
            'rowLimit': 1000
        }

        recent_response = self.service.searchanalytics().query(
            siteUrl=self.site_url,
            body=recent_request
        ).execute()

        # Get comparison data
        comparison_end = (datetime.now() - timedelta(days=days_recent)).strftime('%Y-%m-%d')
        comparison_start = (datetime.now() - timedelta(days=days_comparison)).strftime('%Y-%m-%d')

        comparison_request = {
            'startDate': comparison_start,
            'endDate': comparison_end,
            'dimensions': ['query'],
            'rowLimit': 1000
        }

        comparison_response = self.service.searchanalytics().query(
            siteUrl=self.site_url,
            body=comparison_request
        ).execute()

        # Create lookup for comparison data
        comparison_lookup = {
            row['keys'][0]: row['impressions']
            for row in comparison_response.get('rows', [])
        }

        trending = []
        for row in recent_response.get('rows', []):
            query = row['keys'][0]
            recent_impressions = row['impressions']

            if recent_impressions < min_impressions:
                continue

            previous_impressions = comparison_lookup.get(query, 0)

            if previous_impressions > 0:
                change_percent = ((recent_impressions - previous_impressions) / previous_impressions) * 100
            else:
                change_percent = 100  # New query

            # Only include queries showing growth
            if change_percent > 20:
                trending.append({
                    'query': query,
                    'recent_impressions': recent_impressions,
                    'previous_impressions': previous_impressions,
                    'change_percent': round(change_percent, 1),
                    'clicks': row['clicks'],
                    'position': round(row['position'], 1)
                })

        # Sort by growth percentage
        trending.sort(key=lambda x: x['change_percent'], reverse=True)

        return trending

    def get_position_changes(
        self,
        days_recent: int = 7,
        days_comparison: int = 30
    ) -> Dict[str, List[Dict[str, Any]]]:
        """
        Track keyword position changes

        Args:
            days_recent: Recent period
            days_comparison: Previous period to compare

        Returns:
            Dict with 'improved', 'declined', and 'stable' lists
        """
        # Get recent positions
        recent_data = self.get_keyword_positions(days=days_recent)

        # Get comparison positions
        comparison_data = self.get_keyword_positions(days=days_comparison)

        # Create lookup
        comparison_lookup = {
            kw['keyword']: kw['position']
            for kw in comparison_data
        }

        improved = []
        declined = []
        stable = []

        for kw in recent_data:
            keyword = kw['keyword']
            current_pos = kw['position']
            previous_pos = comparison_lookup.get(keyword)

            if not previous_pos:
                continue  # New keyword

            position_change = previous_pos - current_pos  # Positive = improved

            result = {
                **kw,
                'previous_position': previous_pos,
                'position_change': round(position_change, 1)
            }

            if position_change >= 2:  # Improved by 2+ positions
                improved.append(result)
            elif position_change <= -2:  # Declined by 2+ positions
                declined.append(result)
            else:
                stable.append(result)

        # Sort by magnitude of change
        improved.sort(key=lambda x: x['position_change'], reverse=True)
        declined.sort(key=lambda x: x['position_change'])

        return {
            'improved': improved,
            'declined': declined,
            'stable': stable
        }

    # ── URL Inspection ──────────────────────────────────────────────

    def inspect_url(self, url: str) -> Dict[str, Any]:
        """
        Inspect a single URL via the URL Inspection API.

        Returns index status, crawl info, mobile usability, and rich results status.

        Args:
            url: Fully-qualified URL to inspect

        Returns:
            Dict with inspectionResult fields
        """
        body = {
            'inspectionUrl': url,
            'siteUrl': self.site_url
        }

        response = self.service.urlInspection().index().inspect(body=body).execute()
        result = response.get('inspectionResult', {})

        index_status = result.get('indexStatusResult', {})
        crawl = index_status.get('crawledAs', 'UNKNOWN')
        mobile = result.get('mobileUsabilityResult', {})
        rich = result.get('richResultsResult', {})

        return {
            'url': url,
            'index_status': index_status.get('verdict', 'UNKNOWN'),
            'coverage_state': index_status.get('coverageState', 'UNKNOWN'),
            'indexing_state': index_status.get('indexingState', 'UNKNOWN'),
            'last_crawl_time': index_status.get('lastCrawlTime'),
            'crawled_as': crawl,
            'robots_txt_state': index_status.get('robotsTxtState', 'UNKNOWN'),
            'page_fetch_state': index_status.get('pageFetchState', 'UNKNOWN'),
            'referring_urls': index_status.get('referringUrls', []),
            'mobile_usability': mobile.get('verdict', 'UNKNOWN'),
            'mobile_issues': [
                issue.get('message', '') for issue in mobile.get('issues', [])
            ],
            'rich_results': rich.get('verdict', 'UNKNOWN'),
            'rich_results_items': [
                {'type': item.get('name', ''), 'issues': item.get('issues', [])}
                for item in rich.get('detectedItems', [])
            ]
        }

    @staticmethod
    def classify_inspection_error(exc: Exception) -> Dict[str, Any]:
        """Classify URL Inspection failures without confusing them with index states."""
        message = str(exc)
        message_lower = message.lower()
        response = getattr(exc, 'resp', None)
        status = getattr(response, 'status', None)

        if status == 429 or 'quota' in message_lower or 'rate limit' in message_lower:
            error_type = 'quota_error'
        elif status in (401, 403) or 'permission' in message_lower or 'forbidden' in message_lower:
            error_type = 'permission_error'
        elif status in (408, 425, 500, 502, 503, 504) or isinstance(
            exc, (TimeoutError, socket.timeout, urllib.error.URLError)
        ):
            error_type = 'transient_api_error'
        else:
            error_type = 'api_error'

        return {
            'error_type': error_type,
            'http_status': status,
            'error': message,
        }

    def _inspect_url_with_retry(
        self,
        url: str,
        max_retries: int = 2,
        backoff_seconds: float = 1.0,
    ) -> Dict[str, Any]:
        """Inspect one URL with bounded backoff for transient failures."""
        attempts = 0
        while True:
            attempts += 1
            try:
                result = self.inspect_url(url)
                result['attempts'] = attempts
                return result
            except Exception as exc:
                classified = self.classify_inspection_error(exc)
                retryable = classified['error_type'] == 'transient_api_error'
                if attempts > max_retries or not retryable:
                    return {'url': url, 'attempts': attempts, **classified}
                time.sleep(backoff_seconds * (2 ** (attempts - 1)))

    def inspect_urls_batch(
        self,
        urls: List[str],
        previous_results: Optional[Dict[str, Dict[str, Any]]] = None,
        max_retries: int = 2,
        backoff_seconds: float = 1.0,
        concurrency: int = 1,
        progress_callback: Optional[Callable[[int, int, int, Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        """
        Inspect a list of URLs. Returns summary + per-URL details.

        Args:
            urls: List of fully-qualified URLs

        Returns:
            Dict with 'summary' counts and 'results' list
        """
        ordered_urls = list(dict.fromkeys(urls))
        previous_results = previous_results or {}
        result_by_url: Dict[str, Dict[str, Any]] = {}
        pending: List[str] = []

        for url in ordered_urls:
            previous = previous_results.get(url)
            if previous and previous.get('index_status') and not previous.get('error'):
                result_by_url[url] = previous
            else:
                pending.append(url)

        completed = len(result_by_url)
        error_count = 0

        def record(result: Dict[str, Any]) -> None:
            nonlocal completed, error_count
            result_by_url[result['url']] = result
            completed += 1
            if result.get('error'):
                error_count += 1
            if progress_callback:
                progress_callback(completed, len(ordered_urls), error_count, result)

        if concurrency <= 1:
            for url in pending:
                record(self._inspect_url_with_retry(url, max_retries, backoff_seconds))
        else:
            worker_count = max(1, min(int(concurrency), 4))

            def inspect_with_isolated_client(url: str) -> Dict[str, Any]:
                worker = GoogleSearchConsole(
                    site_url=self.site_url,
                    credentials_path=self.credentials_path,
                    read_write=self.read_write,
                )
                return worker._inspect_url_with_retry(url, max_retries, backoff_seconds)

            with ThreadPoolExecutor(max_workers=worker_count) as executor:
                futures = {executor.submit(inspect_with_isolated_client, url): url for url in pending}
                for future in as_completed(futures):
                    url = futures[future]
                    try:
                        record(future.result())
                    except Exception as exc:
                        record({'url': url, **self.classify_inspection_error(exc)})

        results = [result_by_url[url] for url in ordered_urls if url in result_by_url]
        summary = {
            'total': len(ordered_urls),
            'indexed': sum(1 for row in results if row.get('index_status') == 'PASS'),
            'not_indexed': sum(
                1 for row in results if not row.get('error') and row.get('index_status') != 'PASS'
            ),
            'errors': sum(1 for row in results if row.get('error')),
            'resumed': len(ordered_urls) - len(pending),
        }

        return {'summary': summary, 'results': results}

    def get_indexing_issues(self, urls: List[str]) -> List[Dict[str, Any]]:
        """
        Filter inspect_urls_batch to only problematic URLs.

        Args:
            urls: List of fully-qualified URLs to check

        Returns:
            List of URL inspection results that have issues
        """
        batch = self.inspect_urls_batch(urls)
        issues = []
        for r in batch['results']:
            if r.get('error') or r.get('index_status') != 'PASS':
                issues.append(r)
        return issues

    # ── Sitemaps ────────────────────────────────────────────────────

    def list_sitemaps(self) -> List[Dict[str, Any]]:
        """
        List all submitted sitemaps with error/warning counts.

        Returns:
            List of sitemap dicts with path, type, status, counts
        """
        response = self.service.sitemaps().list(siteUrl=self.site_url).execute()
        sitemaps = []
        for sm in response.get('sitemap', []):
            sitemaps.append({
                'path': sm.get('path', ''),
                'type': sm.get('type', 'UNKNOWN'),
                'last_submitted': sm.get('lastSubmitted'),
                'last_downloaded': sm.get('lastDownloaded'),
                'is_pending': sm.get('isPending', False),
                'warnings': sm.get('warnings', 0),
                'errors': sm.get('errors', 0),
                'contents': [
                    {
                        'type': c.get('type', ''),
                        'submitted': c.get('submitted', 0),
                        'indexed': c.get('indexed', 0)
                    }
                    for c in sm.get('contents', [])
                ]
            })
        return sitemaps

    def get_sitemap_details(self, feedpath: str) -> Dict[str, Any]:
        """
        Get details for a specific sitemap.

        Args:
            feedpath: Full URL of the sitemap

        Returns:
            Dict with sitemap details
        """
        response = self.service.sitemaps().get(
            siteUrl=self.site_url, feedpath=feedpath
        ).execute()

        return {
            'path': response.get('path', ''),
            'type': response.get('type', 'UNKNOWN'),
            'last_submitted': response.get('lastSubmitted'),
            'last_downloaded': response.get('lastDownloaded'),
            'is_pending': response.get('isPending', False),
            'warnings': response.get('warnings', 0),
            'errors': response.get('errors', 0),
            'contents': [
                {
                    'type': c.get('type', ''),
                    'submitted': c.get('submitted', 0),
                    'indexed': c.get('indexed', 0)
                }
                for c in response.get('contents', [])
            ]
        }

    def submit_sitemap(self, feedpath: str) -> bool:
        """
        Submit a new sitemap URL. Requires read_write=True.

        Args:
            feedpath: Full URL of the sitemap to submit

        Returns:
            True on success
        """
        self.service.sitemaps().submit(
            siteUrl=self.site_url, feedpath=feedpath
        ).execute()
        return True

    def delete_sitemap(self, feedpath: str) -> bool:
        """
        Remove a submitted sitemap. Requires read_write=True.

        Args:
            feedpath: Full URL of the sitemap to delete

        Returns:
            True on success
        """
        self.service.sitemaps().delete(
            siteUrl=self.site_url, feedpath=feedpath
        ).execute()
        return True

    def _extract_urls_from_sitemap(
        self,
        sitemap_url: str,
        max_urls: int,
        visited: Set[str],
        diagnostics: Optional[Dict[str, Dict[str, Any]]] = None,
        failures: Optional[List[Dict[str, Any]]] = None,
    ) -> List[str]:
        """
        Parse a sitemap URL and return discovered URLs.

        Supports both urlset and sitemapindex files, including .xml.gz files.
        """
        if sitemap_url in visited:
            return []
        visited.add(sitemap_url)

        diagnostics = diagnostics if diagnostics is not None else {}
        failures = failures if failures is not None else []
        document: Dict[str, Any] = {
            'url': sitemap_url,
            'reachable': False,
            'http_status': None,
            'contains_urls': False,
            'url_count': 0,
            'image_count': 0,
            'is_sitemap_index': False,
            'error_type': None,
            'error': None,
        }
        diagnostics[sitemap_url] = document

        request = urllib.request.Request(sitemap_url, headers={'User-Agent': 'Mozilla/5.0'})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                document['http_status'] = getattr(response, 'status', 200)
                document['reachable'] = True
                payload = response.read()
        except urllib.error.HTTPError as exc:
            document.update(
                http_status=exc.code,
                error_type='http_error',
                error=f'HTTP {exc.code}',
            )
            failures.append(dict(document))
            return []
        except (TimeoutError, socket.timeout) as exc:
            document.update(error_type='timeout', error=str(exc))
            failures.append(dict(document))
            return []
        except urllib.error.URLError as exc:
            error_type = 'timeout' if isinstance(exc.reason, (TimeoutError, socket.timeout)) else 'network_error'
            document.update(error_type=error_type, error=str(exc))
            failures.append(dict(document))
            return []
        except Exception as exc:
            document.update(error_type='network_error', error=str(exc))
            failures.append(dict(document))
            return []

        # Some sitemap endpoints are served as pre-compressed gzip XML.
        try:
            if sitemap_url.endswith('.gz') or payload[:2] == b'\x1f\x8b':
                payload = gzip.decompress(payload)
        except (OSError, EOFError) as exc:
            document.update(error_type='gzip_error', error=str(exc))
            failures.append(dict(document))
            return []

        try:
            root = ET.fromstring(payload)
        except ET.ParseError as exc:
            document.update(error_type='malformed_xml', error=str(exc))
            failures.append(dict(document))
            return []
        namespace = ''
        if root.tag.startswith('{') and '}' in root.tag:
            namespace = root.tag[1:].split('}', 1)[0]

        def q(tag_name: str) -> str:
            return f"{{{namespace}}}{tag_name}" if namespace else tag_name

        root_tag = root.tag.split('}', 1)[-1].lower()
        urls: List[str] = []

        if root_tag == 'urlset':
            all_urls: List[str] = []
            for loc in root.findall(f'./{q("url")}/{q("loc")}'):
                if loc.text:
                    all_urls.append(loc.text.strip())
            document['url_count'] = len(all_urls)
            document['image_count'] = sum(
                1 for element in root.iter() if element.tag.split('}', 1)[-1].lower() == 'loc'
            ) - len(all_urls)
            document['contains_urls'] = bool(all_urls)
            return all_urls[:max_urls]

        if root_tag == 'sitemapindex':
            document['is_sitemap_index'] = True
            for loc in root.findall(f'./{q("sitemap")}/{q("loc")}'):
                if not loc.text:
                    continue
                child_sitemap = loc.text.strip()
                remaining = max_urls - len(urls)
                if remaining <= 0:
                    break
                child_urls = self._extract_urls_from_sitemap(
                    child_sitemap,
                    max_urls=remaining,
                    visited=visited,
                    diagnostics=diagnostics,
                    failures=failures,
                )
                urls.extend(child_urls)
            document['url_count'] = len(urls)
            document['contains_urls'] = bool(urls)
            return urls[:max_urls]

        document.update(
            error_type='unsupported_xml_root',
            error=f'Unsupported sitemap root element: {root_tag}',
        )
        failures.append(dict(document))
        return urls

    def _robots_sitemap_urls(self) -> Dict[str, Any]:
        """Read sitemap advertisements from robots.txt without failing discovery."""
        robots_url = f"{self._site_base_url().rstrip('/')}/robots.txt"
        request = urllib.request.Request(robots_url, headers={'User-Agent': 'Mozilla/5.0'})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                text = response.read().decode('utf-8', errors='replace')
            urls = []
            for raw_line in text.splitlines():
                key, separator, value = raw_line.partition(':')
                if separator and key.strip().lower() == 'sitemap' and value.strip():
                    urls.append(value.strip())
            return {'url': robots_url, 'reachable': True, 'sitemaps': list(dict.fromkeys(urls))}
        except Exception as exc:
            return {
                'url': robots_url,
                'reachable': False,
                'sitemaps': [],
                'error': str(exc),
            }

    def discover_sitemap_urls(self, max_urls: int = 500) -> Dict[str, Any]:
        """Discover URLs while preserving status for every submitted/advertised sitemap."""
        submitted_error = None
        try:
            submitted_entries = self.list_sitemaps()
        except Exception as exc:
            submitted_entries = []
            submitted_error = str(exc)

        submitted_by_url = {
            entry.get('path'): entry for entry in submitted_entries if entry.get('path')
        }
        robots = self._robots_sitemap_urls()
        advertised_urls = robots.get('sitemaps', [])
        sitemap_paths = list(dict.fromkeys(list(submitted_by_url) + advertised_urls))

        if not sitemap_paths:
            sitemap_paths = [f"{self._site_base_url().rstrip('/')}/sitemap.xml"]

        urls: List[str] = []
        visited: Set[str] = set()
        diagnostics: Dict[str, Dict[str, Any]] = {}
        failures: List[Dict[str, Any]] = []

        for sitemap_url in sitemap_paths:
            remaining = max_urls - len(urls)
            discovered = self._extract_urls_from_sitemap(
                sitemap_url,
                max_urls=max(remaining, 0),
                visited=visited,
                diagnostics=diagnostics,
                failures=failures,
            )
            urls.extend(discovered)

        deduped = list(dict.fromkeys(url.strip() for url in urls if url.strip()))[:max_urls]
        inventory: List[Dict[str, Any]] = []
        for sitemap_url in list(dict.fromkeys(sitemap_paths + list(diagnostics))):
            document = diagnostics.get(sitemap_url, {
                'url': sitemap_url,
                'reachable': None,
                'http_status': None,
                'contains_urls': False,
                'url_count': 0,
                'image_count': 0,
                'is_sitemap_index': False,
                'error_type': None,
                'error': None,
            })
            submitted = submitted_by_url.get(sitemap_url)
            inventory.append({
                **document,
                'submitted_in_gsc': bool(submitted),
                'advertised_in_robots': sitemap_url in advertised_urls,
                'gsc_warnings': submitted.get('warnings', 0) if submitted else 0,
                'gsc_errors': submitted.get('errors', 0) if submitted else 0,
                'gsc_contents': submitted.get('contents', []) if submitted else [],
                'counter_note': (
                    'Search Console sitemap indexed counters may be delayed or incomplete; '
                    'reconcile them with URL Inspection.'
                ),
            })

        return {
            'urls': deduped,
            'sitemaps': inventory,
            'failures': failures,
            'robots': robots,
            'submitted_sitemaps_error': submitted_error,
        }

    def get_sitemap_urls(self, max_urls: int = 500) -> List[str]:
        """
        Collect canonical URLs from submitted sitemaps.

        Args:
            max_urls: Maximum number of URLs to return

        Returns:
            Deduplicated URL list
        """
        return self.discover_sitemap_urls(max_urls=max_urls)['urls']

    def _select_urls_for_audit(
        self,
        urls: Optional[List[str]] = None,
        max_urls: int = 100
    ) -> Dict[str, Any]:
        """Select and normalize URLs for URL-level audits."""
        source = 'provided_urls'
        selected: List[str] = []

        if urls:
            selected = [self._normalize_url(url) for url in urls]
        else:
            source = 'sitemaps'
            try:
                selected = self.get_sitemap_urls(max_urls=max_urls)
            except Exception:
                source = 'site_root_fallback'
                selected = [self._site_base_url()]

        deduped: List[str] = []
        seen: Set[str] = set()
        for url in selected:
            if url in seen:
                continue
            seen.add(url)
            deduped.append(url)
            if len(deduped) >= max_urls:
                break

        return {
            'source': source,
            'urls': deduped
        }

    def get_page_indexing_report(
        self,
        urls: Optional[List[str]] = None,
        max_urls: int = 100
    ) -> Dict[str, Any]:
        """
        Build a sitemap URL Inspection report.

        This is not the all-known Page indexing dashboard aggregate. The
        historical method name is retained for compatibility.

        Args:
            urls: Optional explicit list of URLs to inspect
            max_urls: Maximum URLs to inspect

        Returns:
            Dict with summary, issue reasons, and representative examples
        """
        selection = self._select_urls_for_audit(urls=urls, max_urls=max_urls)
        audit_urls = selection['urls']

        if not audit_urls:
            return {
                'source': selection['source'],
                'report_scope': 'sitemap_url_inspection',
                'scope_note': 'Not the all-known Page indexing dashboard aggregate.',
                'summary': {'total': 0, 'indexed': 0, 'not_indexed': 0, 'errors': 0},
                'coverage_breakdown': [],
                'indexing_state_breakdown': [],
                'issue_reasons': [],
                'issue_examples': {}
            }

        batch = self.inspect_urls_batch(audit_urls)
        results = batch.get('results', [])

        coverage_counts: Dict[str, int] = {}
        indexing_state_counts: Dict[str, int] = {}
        issue_reason_counts: Dict[str, int] = {}
        issue_examples: Dict[str, List[str]] = {}
        inspection_error_counts: Dict[str, int] = {}

        for result in results:
            if result.get('error'):
                reason = 'inspection_error'
                issue_reason_counts[reason] = issue_reason_counts.get(reason, 0) + 1
                error_message = str(result.get('error', 'unknown_error'))
                inspection_error_counts[error_message] = inspection_error_counts.get(error_message, 0) + 1
                issue_examples.setdefault(reason, [])
                if len(issue_examples[reason]) < 5 and result.get('url'):
                    issue_examples[reason].append(result['url'])
                continue

            coverage = result.get('coverage_state', 'UNKNOWN')
            indexing_state = result.get('indexing_state', 'UNKNOWN')

            coverage_counts[coverage] = coverage_counts.get(coverage, 0) + 1
            indexing_state_counts[indexing_state] = indexing_state_counts.get(indexing_state, 0) + 1

            if result.get('index_status') != 'PASS':
                reason = coverage or indexing_state or 'UNKNOWN'
                issue_reason_counts[reason] = issue_reason_counts.get(reason, 0) + 1
                issue_examples.setdefault(reason, [])
                if len(issue_examples[reason]) < 5 and result.get('url'):
                    issue_examples[reason].append(result['url'])

        return {
            'source': selection['source'],
            'report_scope': 'sitemap_url_inspection',
            'scope_note': 'Not the all-known Page indexing dashboard aggregate.',
            'summary': batch.get('summary', {}),
            'coverage_breakdown': [
                {'coverage_state': key, 'count': value}
                for key, value in sorted(coverage_counts.items(), key=lambda item: item[1], reverse=True)
            ],
            'indexing_state_breakdown': [
                {'indexing_state': key, 'count': value}
                for key, value in sorted(indexing_state_counts.items(), key=lambda item: item[1], reverse=True)
            ],
            'issue_reasons': [
                {'reason': key, 'count': value}
                for key, value in sorted(issue_reason_counts.items(), key=lambda item: item[1], reverse=True)
            ],
            'issue_examples': issue_examples,
            'inspection_errors': [
                {'error': key, 'count': value}
                for key, value in sorted(inspection_error_counts.items(), key=lambda item: item[1], reverse=True)
            ]
        }

    def get_sitemap_url_inspection_report(
        self,
        urls: Optional[List[str]] = None,
        max_urls: int = 100
    ) -> Dict[str, Any]:
        """Preferred name for the sitemap-scoped URL Inspection report."""
        return self.get_page_indexing_report(urls=urls, max_urls=max_urls)

    def get_search_appearance_breakdown(
        self,
        days: int = 30,
        search_type: str = 'web'
    ) -> List[Dict[str, Any]]:
        """
        Return search appearance breakdown from Search Analytics.

        Useful for merchant listings, product snippets, and HTTPS appearance.
        """
        rows = self._query_analytics(
            dimensions=['searchAppearance'],
            days=days,
            limit=2000,
            search_type=search_type
        )

        breakdown: List[Dict[str, Any]] = []
        for row in rows:
            appearance = row.get('keys', ['UNKNOWN'])[0]
            breakdown.append({
                'appearance': appearance,
                'clicks': row.get('clicks', 0),
                'impressions': row.get('impressions', 0),
                'ctr': round(row.get('ctr', 0) * 100, 2),
                'position': round(row.get('position', 0), 1)
            })

        breakdown.sort(key=lambda item: item['impressions'], reverse=True)
        return breakdown

    def _appearance_matches(self, appearance: str, keywords: List[str]) -> bool:
        """Case-insensitive appearance matching helper."""
        text = (appearance or '').lower()
        return any(keyword in text for keyword in keywords)

    def get_rich_results_report(
        self,
        urls: Optional[List[str]] = None,
        max_urls: int = 75,
        target_type_keywords: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """
        Aggregate rich result detections across inspected URLs.

        Args:
            urls: Optional explicit URL list to inspect
            max_urls: Maximum URLs to inspect
            target_type_keywords: Optional lowercase filters for rich-result types

        Returns:
            Dict with rich-results totals and type breakdown
        """
        filters = [k.lower() for k in (target_type_keywords or [])]
        selection = self._select_urls_for_audit(urls=urls, max_urls=max_urls)
        audit_urls = selection['urls']

        if not audit_urls:
            return {
                'source': selection['source'],
                'inspected_urls': 0,
                'urls_with_rich_results': 0,
                'urls_with_target_types': 0,
                'type_breakdown': [],
                'errors': 0
            }

        batch = self.inspect_urls_batch(audit_urls)
        results = batch.get('results', [])

        type_stats: Dict[str, Dict[str, Any]] = {}
        rich_urls: Set[str] = set()
        target_urls: Set[str] = set()
        errors = 0

        for result in results:
            if result.get('error'):
                errors += 1
                continue

            url = result.get('url', '')
            items = result.get('rich_results_items', [])
            if items:
                rich_urls.add(url)

            for item in items:
                item_type = item.get('type', 'UNKNOWN') or 'UNKNOWN'
                item_type_lc = item_type.lower()
                if filters and not any(keyword in item_type_lc for keyword in filters):
                    continue

                stats = type_stats.setdefault(
                    item_type,
                    {'urls': set(), 'issues': 0}
                )
                stats['urls'].add(url)
                stats['issues'] += len(item.get('issues', []))
                target_urls.add(url)

        type_breakdown = []
        for item_type, stats in type_stats.items():
            type_breakdown.append({
                'type': item_type,
                'urls': len(stats['urls']),
                'issues': stats['issues']
            })
        type_breakdown.sort(key=lambda item: item['urls'], reverse=True)

        return {
            'source': selection['source'],
            'inspected_urls': len(audit_urls),
            'urls_with_rich_results': len(rich_urls),
            'urls_with_target_types': len(target_urls) if filters else len(rich_urls),
            'type_breakdown': type_breakdown,
            'errors': errors
        }

    def get_merchant_listings_report(
        self,
        days: int = 30,
        urls: Optional[List[str]] = None,
        max_urls: int = 75
    ) -> Dict[str, Any]:
        """
        Report merchant listings visibility and URL-level detections.
        """
        appearance = self.get_search_appearance_breakdown(days=days)
        merchant_appearance = [
            row for row in appearance
            if self._appearance_matches(row['appearance'], ['merchant', 'shopping'])
        ]
        rich_results = self.get_rich_results_report(
            urls=urls,
            max_urls=max_urls,
            target_type_keywords=['merchant', 'shopping']
        )

        return {
            'days': days,
            'search_appearance': merchant_appearance,
            'totals': {
                'clicks': sum(row['clicks'] for row in merchant_appearance),
                'impressions': sum(row['impressions'] for row in merchant_appearance),
            },
            'rich_results': rich_results
        }

    def get_product_snippets_report(
        self,
        days: int = 30,
        urls: Optional[List[str]] = None,
        max_urls: int = 75
    ) -> Dict[str, Any]:
        """
        Report product snippet visibility and URL-level detections.
        """
        appearance = self.get_search_appearance_breakdown(days=days)
        product_appearance = [
            row for row in appearance
            if self._appearance_matches(row['appearance'], ['product snippet', 'product'])
        ]
        rich_results = self.get_rich_results_report(
            urls=urls,
            max_urls=max_urls,
            target_type_keywords=['product snippet', 'product']
        )

        return {
            'days': days,
            'search_appearance': product_appearance,
            'totals': {
                'clicks': sum(row['clicks'] for row in product_appearance),
                'impressions': sum(row['impressions'] for row in product_appearance),
            },
            'rich_results': rich_results
        }

    def _get_tls_certificate_status(self, hostname: str) -> Dict[str, Any]:
        """Return TLS certificate validity information for a hostname."""
        context = ssl.create_default_context()
        with socket.create_connection((hostname, 443), timeout=10) as sock:
            with context.wrap_socket(sock, server_hostname=hostname) as secure_sock:
                cert = secure_sock.getpeercert()

        not_after_raw = cert.get('notAfter')
        expires_at = None
        days_to_expiry = None

        if not_after_raw:
            expires_at = datetime.strptime(not_after_raw, '%b %d %H:%M:%S %Y %Z')
            days_to_expiry = (expires_at - datetime.utcnow()).days

        return {
            'subject': dict(item[0] for item in cert.get('subject', [])),
            'issuer': dict(item[0] for item in cert.get('issuer', [])),
            'expires_at': expires_at.isoformat() if expires_at else None,
            'days_to_expiry': days_to_expiry
        }

    def get_https_report(
        self,
        days: int = 30,
        urls: Optional[List[str]] = None,
        max_urls: int = 100
    ) -> Dict[str, Any]:
        """
        Build an HTTPS health report.

        Includes search appearance signals, URL scheme distribution,
        root HTTP->HTTPS redirect behavior, and TLS certificate metadata.
        """
        base_url = self._site_base_url()
        parsed = urllib.parse.urlparse(base_url)
        hostname = parsed.hostname

        selection = self._select_urls_for_audit(urls=urls, max_urls=max_urls)
        audited_urls = selection['urls']
        https_urls = [url for url in audited_urls if urllib.parse.urlparse(url).scheme == 'https']
        http_urls = [url for url in audited_urls if urllib.parse.urlparse(url).scheme == 'http']

        try:
            appearance_rows = self.get_search_appearance_breakdown(days=days)
            https_appearance = [
                row for row in appearance_rows
                if self._appearance_matches(row['appearance'], ['https'])
            ]
        except Exception as exc:
            https_appearance = [{'error': str(exc)}]

        redirect_check: Dict[str, Any] = {}
        if hostname:
            http_root = f"http://{hostname}"
            request = urllib.request.Request(http_root, headers={'User-Agent': 'Mozilla/5.0'})
            try:
                with urllib.request.urlopen(request, timeout=15) as response:
                    final_url = response.geturl()
                    redirect_check = {
                        'url': http_root,
                        'final_url': final_url,
                        'redirects_to_https': final_url.startswith('https://'),
                        'status': getattr(response, 'status', None)
                    }
            except urllib.error.HTTPError as exc:
                redirect_check = {
                    'url': http_root,
                    'status': exc.code,
                    'error': str(exc)
                }
            except Exception as exc:
                redirect_check = {
                    'url': http_root,
                    'error': str(exc)
                }

        tls_status: Dict[str, Any] = {}
        if hostname:
            try:
                tls_status = self._get_tls_certificate_status(hostname)
            except Exception as exc:
                tls_status = {'error': str(exc)}

        return {
            'days': days,
            'source': selection['source'],
            'inspected_urls': len(audited_urls),
            'https_url_count': len(https_urls),
            'http_url_count': len(http_urls),
            'non_https_examples': http_urls[:10],
            'search_appearance': https_appearance,
            'root_redirect_check': redirect_check,
            'tls_certificate': tls_status
        }

    def _classify_cwv_metric(self, metric: str, value: Optional[float]) -> str:
        """Classify CWV metric into good / needs-improvement / poor / unknown."""
        if value is None:
            return 'unknown'

        if metric == 'lcp':
            if value <= 2500:
                return 'good'
            if value <= 4000:
                return 'needs-improvement'
            return 'poor'

        if metric == 'inp':
            if value <= 200:
                return 'good'
            if value <= 500:
                return 'needs-improvement'
            return 'poor'

        if metric == 'cls':
            if value <= 0.1:
                return 'good'
            if value <= 0.25:
                return 'needs-improvement'
            return 'poor'

        return 'unknown'

    def _run_pagespeed(self, url: str, strategy: str, api_key: Optional[str] = None) -> Dict[str, Any]:
        """Run PageSpeed Insights for one URL/strategy and extract CWV metrics."""
        params = {
            'url': url,
            'strategy': strategy,
            'category': 'performance',
        }
        if api_key:
            params['key'] = api_key

        endpoint = (
            "https://www.googleapis.com/pagespeedonline/v5/runPagespeed?"
            f"{urllib.parse.urlencode(params)}"
        )

        try:
            data = self._fetch_json(endpoint, timeout=45)
        except urllib.error.HTTPError as exc:
            details = exc.read().decode('utf-8', errors='ignore')
            return {
                'url': url,
                'strategy': strategy,
                'error': f"HTTP {exc.code}",
                'details': details[:400]
            }
        except Exception as exc:
            return {
                'url': url,
                'strategy': strategy,
                'error': str(exc)
            }

        loading_experience = data.get('loadingExperience', {})
        origin_experience = data.get('originLoadingExperience', {})

        if loading_experience.get('metrics'):
            field_source = 'url'
            field_metrics = loading_experience.get('metrics', {})
            overall_category = loading_experience.get('overall_category')
        else:
            field_source = 'origin'
            field_metrics = origin_experience.get('metrics', {})
            overall_category = origin_experience.get('overall_category')

        def percentile(metric_name: str, normalize_cls: bool = False) -> Optional[float]:
            metric = field_metrics.get(metric_name, {})
            value = metric.get('percentile')
            if value is None:
                return None
            if normalize_cls and value > 1:
                value = value / 100
            return round(value, 3 if normalize_cls else 1)

        lcp = percentile('LARGEST_CONTENTFUL_PAINT_MS')
        inp = percentile('INTERACTION_TO_NEXT_PAINT')
        cls = percentile('CUMULATIVE_LAYOUT_SHIFT_SCORE', normalize_cls=True)

        audits = data.get('lighthouseResult', {}).get('audits', {})
        perf_category = data.get('lighthouseResult', {}).get('categories', {}).get('performance', {})
        perf_score = perf_category.get('score')
        perf_score = round(perf_score * 100, 1) if isinstance(perf_score, (int, float)) else None

        lab_lcp = audits.get('largest-contentful-paint', {}).get('numericValue')
        lab_inp = audits.get('interaction-to-next-paint', {}).get('numericValue')
        lab_cls = audits.get('cumulative-layout-shift', {}).get('numericValue')

        return {
            'url': url,
            'strategy': strategy,
            'field_source': field_source,
            'overall_category': overall_category,
            'lcp': {
                'value_ms': lcp,
                'status': self._classify_cwv_metric('lcp', lcp)
            },
            'inp': {
                'value_ms': inp,
                'status': self._classify_cwv_metric('inp', inp)
            },
            'cls': {
                'value': cls,
                'status': self._classify_cwv_metric('cls', cls)
            },
            'lab_data': {
                'performance_score': perf_score,
                'lcp_ms': round(lab_lcp, 1) if isinstance(lab_lcp, (int, float)) else None,
                'inp_ms': round(lab_inp, 1) if isinstance(lab_inp, (int, float)) else None,
                'cls': round(lab_cls, 3) if isinstance(lab_cls, (int, float)) else None,
            }
        }

    def get_core_web_vitals_report(
        self,
        urls: Optional[List[str]] = None,
        max_urls: int = 5,
        include_mobile: bool = True,
        include_desktop: bool = True,
        psi_api_key: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Collect Core Web Vitals diagnostics for mobile/desktop via PageSpeed API.

        Args:
            urls: Optional explicit URLs to test
            max_urls: Maximum URLs to sample
            include_mobile: Include mobile strategy checks
            include_desktop: Include desktop strategy checks
            psi_api_key: Optional PSI API key (falls back to PAGESPEED_API_KEY)

        Returns:
            Dict with per-URL results and strategy-level summaries
        """
        key = psi_api_key or os.getenv('PAGESPEED_API_KEY')
        selection = self._select_urls_for_audit(urls=urls, max_urls=max_urls)
        sampled_urls = selection['urls'] or [self._site_base_url()]

        strategies: List[str] = []
        if include_mobile:
            strategies.append('mobile')
        if include_desktop:
            strategies.append('desktop')
        if not strategies:
            strategies = ['mobile']

        results: List[Dict[str, Any]] = []
        for strategy in strategies:
            for url in sampled_urls:
                results.append(self._run_pagespeed(url=url, strategy=strategy, api_key=key))

        summary: Dict[str, Any] = {}
        for strategy in strategies:
            strategy_rows = [row for row in results if row.get('strategy') == strategy]
            metric_totals = {
                'lcp': {'good': 0, 'needs-improvement': 0, 'poor': 0, 'unknown': 0},
                'inp': {'good': 0, 'needs-improvement': 0, 'poor': 0, 'unknown': 0},
                'cls': {'good': 0, 'needs-improvement': 0, 'poor': 0, 'unknown': 0},
            }
            errors = 0

            for row in strategy_rows:
                if row.get('error'):
                    errors += 1
                    continue
                for metric_name in ('lcp', 'inp', 'cls'):
                    status = row.get(metric_name, {}).get('status', 'unknown')
                    metric_totals[metric_name][status] = metric_totals[metric_name].get(status, 0) + 1

            summary[strategy] = {
                'urls_sampled': len(sampled_urls),
                'results_received': len(strategy_rows) - errors,
                'errors': errors,
                'metrics': metric_totals
            }

        return {
            'source': selection['source'],
            'sampled_urls': sampled_urls,
            'strategies': strategies,
            'used_api_key': bool(key),
            'summary': summary,
            'results': results
        }

    # ── Richer Search Analytics ─────────────────────────────────────

    def _query_analytics(
        self,
        dimensions: List[str],
        days: int = 30,
        limit: int = 1000,
        filters: Optional[List[Dict]] = None,
        search_type: str = 'web'
    ) -> List[Dict[str, Any]]:
        """Shared helper for search analytics queries."""
        start_date = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')
        end_date = datetime.now().strftime('%Y-%m-%d')

        request: Dict[str, Any] = {
            'startDate': start_date,
            'endDate': end_date,
            'dimensions': dimensions,
            'rowLimit': limit,
            'type': search_type,
        }
        if filters:
            request['dimensionFilterGroups'] = [{'filters': filters}]

        response = self.service.searchanalytics().query(
            siteUrl=self.site_url, body=request
        ).execute()

        return response.get('rows', [])

    def get_performance_by_device(self, days: int = 30) -> List[Dict[str, Any]]:
        """
        Breakdown by mobile / desktop / tablet.

        Args:
            days: Number of days to analyze

        Returns:
            List of dicts with device, clicks, impressions, ctr, position
        """
        rows = self._query_analytics(dimensions=['device'], days=days)
        results = []
        for row in rows:
            results.append({
                'device': row['keys'][0],
                'clicks': row['clicks'],
                'impressions': row['impressions'],
                'ctr': round(row['ctr'] * 100, 2),
                'position': round(row['position'], 1)
            })
        results.sort(key=lambda x: x['clicks'], reverse=True)
        return results

    def get_performance_by_country(self, days: int = 30, limit: int = 25) -> List[Dict[str, Any]]:
        """
        Breakdown by country.

        Args:
            days: Number of days to analyze
            limit: Max countries to return

        Returns:
            List of dicts with country, clicks, impressions, ctr, position
        """
        rows = self._query_analytics(dimensions=['country'], days=days, limit=limit)
        results = []
        for row in rows:
            results.append({
                'country': row['keys'][0],
                'clicks': row['clicks'],
                'impressions': row['impressions'],
                'ctr': round(row['ctr'] * 100, 2),
                'position': round(row['position'], 1)
            })
        results.sort(key=lambda x: x['clicks'], reverse=True)
        return results

    def get_performance_by_date(self, days: int = 30) -> List[Dict[str, Any]]:
        """
        Daily time series for trend charts.

        Args:
            days: Number of days to analyze

        Returns:
            List of dicts with date, clicks, impressions, ctr, position
        """
        rows = self._query_analytics(dimensions=['date'], days=days, limit=days)
        results = []
        for row in rows:
            results.append({
                'date': row['keys'][0],
                'clicks': row['clicks'],
                'impressions': row['impressions'],
                'ctr': round(row['ctr'] * 100, 2),
                'position': round(row['position'], 1)
            })
        results.sort(key=lambda x: x['date'])
        return results

    def get_keyword_cannibalization(self, days: int = 30, min_impressions: int = 50) -> List[Dict[str, Any]]:
        """
        Find queries where multiple pages compete for the same keyword.

        Args:
            days: Number of days to analyze
            min_impressions: Minimum impressions to consider a query

        Returns:
            List of dicts with query, pages list, and total metrics
        """
        rows = self._query_analytics(dimensions=['query', 'page'], days=days, limit=5000)

        # Group rows by query
        query_pages: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            query = row['keys'][0]
            page = row['keys'][1]
            if query not in query_pages:
                query_pages[query] = []
            query_pages[query].append({
                'page': page,
                'clicks': row['clicks'],
                'impressions': row['impressions'],
                'ctr': round(row['ctr'] * 100, 2),
                'position': round(row['position'], 1)
            })

        # Filter to queries with 2+ pages and enough impressions
        cannibalized = []
        for query, pages in query_pages.items():
            total_impressions = sum(p['impressions'] for p in pages)
            if len(pages) >= 2 and total_impressions >= min_impressions:
                pages.sort(key=lambda x: x['clicks'], reverse=True)
                cannibalized.append({
                    'query': query,
                    'page_count': len(pages),
                    'total_clicks': sum(p['clicks'] for p in pages),
                    'total_impressions': total_impressions,
                    'pages': pages
                })

        cannibalized.sort(key=lambda x: x['total_impressions'], reverse=True)
        return cannibalized

    def get_content_decay(
        self,
        days_recent: int = 30,
        days_comparison: int = 90,
        min_clicks: int = 10
    ) -> List[Dict[str, Any]]:
        """
        Find pages losing clicks significantly compared to a previous period.

        Args:
            days_recent: Recent period length in days
            days_comparison: Previous period length in days (compared against)
            min_clicks: Minimum clicks in previous period to consider

        Returns:
            List of decaying pages sorted by click loss
        """
        recent_rows = self._query_analytics(dimensions=['page'], days=days_recent, limit=2000)
        comparison_rows = self._query_analytics(dimensions=['page'], days=days_comparison, limit=2000)

        # Normalize comparison to same period length
        ratio = days_recent / days_comparison

        comparison_lookup: Dict[str, Dict[str, Any]] = {}
        for row in comparison_rows:
            page = row['keys'][0]
            comparison_lookup[page] = {
                'clicks': row['clicks'] * ratio,
                'impressions': row['impressions'] * ratio,
                'position': row['position']
            }

        recent_lookup: Dict[str, Dict[str, Any]] = {}
        for row in recent_rows:
            page = row['keys'][0]
            recent_lookup[page] = {
                'clicks': row['clicks'],
                'impressions': row['impressions'],
                'position': row['position']
            }

        decaying = []
        for page, prev in comparison_lookup.items():
            if prev['clicks'] < min_clicks:
                continue
            current = recent_lookup.get(page, {'clicks': 0, 'impressions': 0, 'position': 0})
            click_change = current['clicks'] - prev['clicks']
            if click_change >= 0:
                continue  # Not decaying

            change_pct = (click_change / prev['clicks']) * 100 if prev['clicks'] else 0

            decaying.append({
                'page': page,
                'recent_clicks': current['clicks'],
                'previous_clicks': round(prev['clicks'], 1),
                'click_change': round(click_change, 1),
                'change_percent': round(change_pct, 1),
                'recent_impressions': current['impressions'],
                'previous_impressions': round(prev['impressions'], 1),
                'recent_position': round(current['position'], 1) if current['position'] else None,
                'previous_position': round(prev['position'], 1),
            })

        decaying.sort(key=lambda x: x['click_change'])
        return decaying


# Example usage
if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv('config/.env')

    gsc = GoogleSearchConsole()

    print("Quick Win Opportunities (Position 11-20):")
    quick_wins = gsc.get_quick_wins()
    for i, kw in enumerate(quick_wins[:10], 1):
        print(f"{i}. {kw['keyword']}")
        print(f"   Position: {kw['position']} | Impressions: {kw['impressions']:,}")
        print(f"   Opportunity Score: {kw['opportunity_score']:.1f}")
        print()

    print("\nLow CTR Pages (Need Better Meta):")
    low_ctr = gsc.get_low_ctr_pages()
    for page in low_ctr[:5]:
        print(f"- {page['url']}")
        print(f"  {page['impressions']:,} impressions | {page['ctr']:.2f}% CTR")
        print(f"  Missing {page['missed_clicks']} potential clicks")
        print()

    print("\nTrending Queries:")
    trending = gsc.get_trending_queries()
    for query in trending[:5]:
        print(f"- {query['query']}")
        print(f"  +{query['change_percent']:.1f}% impressions")
        print()
