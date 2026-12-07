"""
Data Aggregator

Combines data from multiple sources (GA4, GSC, DataForSEO) for comprehensive analysis.
"""

import os
from pathlib import Path
from typing import Dict, List, Optional, Any
from datetime import datetime
from dotenv import load_dotenv

try:
    from .google_analytics import GoogleAnalytics
    from .google_search_console import GoogleSearchConsole
    from .dataforseo_audit import DataForSEO
    from .seo_opportunities import SEOOpportunityWorkflow
    from .exa_search import ExaSearch
except ImportError:
    # Fallback for direct execution
    from google_analytics import GoogleAnalytics
    from google_search_console import GoogleSearchConsole
    from dataforseo_audit import DataForSEO
    from seo_opportunities import SEOOpportunityWorkflow
    from exa_search import ExaSearch


class DataAggregator:
    """
    Aggregates data from multiple sources for comprehensive content analysis
    """

    def __init__(
        self,
        *,
        allow_paid_dataforseo: bool = False,
        dataforseo_budget_usd: Optional[float] = None,
        dataforseo_options: Optional[Dict[str, Any]] = None,
    ):
        """Initialize all data source clients"""
        root = Path.cwd().resolve()
        load_dotenv(root / '.env', override=False)
        load_dotenv(root / 'config' / '.env', override=False)

        for key in ('GSC_CREDENTIALS_PATH', 'GA4_CREDENTIALS_PATH'):
            raw_path = os.getenv(key)
            if not raw_path:
                continue
            resolved = Path(raw_path).expanduser()
            if not resolved.is_absolute():
                resolved = root / resolved
            os.environ[key] = str(resolved.resolve())

        self.provider_status: Dict[str, Dict[str, Any]] = {}
        try:
            self.ga = GoogleAnalytics()
        except Exception as e:
            self.ga = None
            self.provider_status['ga4'] = {'status': 'unavailable', 'error': str(e)}
        else:
            self.provider_status['ga4'] = {'status': 'configured'}

        try:
            self.gsc = GoogleSearchConsole()
        except Exception as e:
            self.gsc = None
            self.provider_status['gsc'] = {'status': 'unavailable', 'error': str(e)}
        else:
            self.provider_status['gsc'] = {'status': 'configured'}

        try:
            options = dict(dataforseo_options or {})
            self.dfs = DataForSEO(
                allow_paid=allow_paid_dataforseo,
                budget_usd=dataforseo_budget_usd,
                **options,
            )
        except Exception as e:
            self.dfs = None
            self.provider_status['dataforseo'] = {'status': 'unavailable', 'error': str(e)}
        else:
            config = self.dfs.public_config()
            self.provider_status['dataforseo'] = {
                'status': 'enabled' if config['paid_enabled_for_run'] else 'paid_disabled',
                'credentials': config['credentials'],
            }

        self.exa = None
        if os.getenv("EXA_API_KEY"):
            try:
                self.exa = ExaSearch()
            except Exception as exc:
                self.provider_status["exa"] = {"status": "unavailable", "error": type(exc).__name__}


    def get_comprehensive_page_performance(
        self,
        url: str,
        days: int = 30
    ) -> Dict[str, Any]:
        """
        Get all available data for a specific page

        Args:
            url: Page path or full URL
            days: Days to analyze

        Returns:
            Dict with data from all sources
        """
        result = {
            'url': url,
            'analyzed_at': datetime.now().isoformat(),
            'period_days': days,
            'ga4': None,
            'gsc': None,
            'dataforseo': None
        }

        # Google Analytics data
        if self.ga:
            try:
                trends = self.ga.get_page_trends(url, days=days)
                result['ga4'] = {
                    'total_pageviews': trends['total_pageviews'],
                    'trend_direction': trends['trend_direction'],
                    'trend_percent': trends['trend_percent'],
                    'timeline': trends['timeline']
                }
            except Exception as e:
                result['ga4'] = {'error': str(e)}

        # Google Search Console data
        if self.gsc:
            try:
                page_perf = self.gsc.get_page_performance(url, days=days)
                result['gsc'] = page_perf
            except Exception as e:
                result['gsc'] = {'error': str(e)}

        result['dataforseo'] = {'status': 'not_requested', 'reason': 'Use generate_seo_opportunities with explicit paid enablement.'}

        return result

    def identify_content_opportunities(
        self,
        days: int = 30,
        min_monthly_pageviews: int = 100
    ) -> Dict[str, List[Dict[str, Any]]]:
        """
        Identify content opportunities across all data sources

        Returns:
            Dict with categorized opportunities
        """
        opportunities = {
            'quick_wins': [],          # Keywords ranking 11-20
            'declining_content': [],   # Pages losing traffic
            'low_ctr': [],            # High impressions, low CTR
            'trending_topics': [],     # Rising queries
            'competitor_gaps': []      # Keywords competitors rank for
        }

        # Quick wins from GSC
        if self.gsc:
            try:
                quick_wins = self.gsc.get_quick_wins(days=days)
                opportunities['quick_wins'] = quick_wins[:20]
            except Exception as e:
                print(f"Error getting quick wins: {e}")

        # Declining content from GA4
        if self.ga:
            try:
                declining = self.ga.get_declining_pages(
                    comparison_days=days,
                    threshold_percent=-20.0
                )
                opportunities['declining_content'] = declining[:15]
            except Exception as e:
                print(f"Error getting declining pages: {e}")

        # Low CTR pages from GSC
        if self.gsc:
            try:
                low_ctr = self.gsc.get_low_ctr_pages(days=days)
                opportunities['low_ctr'] = low_ctr[:15]
            except Exception as e:
                print(f"Error getting low CTR pages: {e}")

        # Trending topics from GSC
        if self.gsc:
            try:
                trending = self.gsc.get_trending_queries()
                opportunities['trending_topics'] = trending[:15]
            except Exception as e:
                print(f"Error getting trending queries: {e}")

        return opportunities

    def generate_performance_report(
        self,
        days: int = 30
    ) -> Dict[str, Any]:
        """
        Generate comprehensive performance report

        Args:
            days: Days to analyze

        Returns:
            Complete performance report
        """
        report = {
            'generated_at': datetime.now().isoformat(),
            'period_days': days,
            'summary': {},
            'top_performers': [],
            'opportunities': {},
            'recommendations': []
        }

        # Summary metrics
        if self.ga:
            try:
                top_pages = self.ga.get_top_pages(days=days, limit=100)
                report['summary']['total_pageviews'] = sum(p['pageviews'] for p in top_pages)
                report['summary']['total_sessions'] = sum(p['sessions'] for p in top_pages)
                report['summary']['avg_engagement_rate'] = sum(p['engagement_rate'] for p in top_pages) / len(top_pages)
                report['top_performers'] = top_pages[:10]
            except Exception as e:
                print(f"Error getting GA4 summary: {e}")

        if self.gsc:
            try:
                keywords = self.gsc.get_keyword_positions(days=days)
                report['summary']['total_keywords'] = len(keywords)
                report['summary']['total_clicks'] = sum(kw['clicks'] for kw in keywords)
                report['summary']['total_impressions'] = sum(kw['impressions'] for kw in keywords)
                report['summary']['avg_ctr'] = sum(kw['ctr'] for kw in keywords) / len(keywords) if keywords else 0
            except Exception as e:
                print(f"Error getting GSC summary: {e}")

        # Opportunities
        report['opportunities'] = self.identify_content_opportunities(days=days)

        # Generate recommendations
        report['recommendations'] = self._generate_recommendations(report['opportunities'])

        return report

    def _generate_recommendations(
        self,
        opportunities: Dict[str, List[Dict[str, Any]]]
    ) -> List[Dict[str, str]]:
        """
        Generate actionable recommendations from opportunities

        Args:
            opportunities: Opportunities dict from identify_content_opportunities

        Returns:
            List of recommendations
        """
        recommendations = []

        # Quick wins
        if opportunities.get('quick_wins'):
            top_quick_win = opportunities['quick_wins'][0]
            recommendations.append({
                'priority': 'high',
                'type': 'optimize',
                'action': f"Optimize for '{top_quick_win['keyword']}'",
                'reason': f"Currently ranking #{top_quick_win['position']:.0f} with {top_quick_win['impressions']:,} impressions. Small improvements could push to page 1.",
                'keyword': top_quick_win['keyword'],
                'current_position': top_quick_win['position']
            })

        # Declining content
        if opportunities.get('declining_content'):
            worst_decline = opportunities['declining_content'][0]
            recommendations.append({
                'priority': 'high',
                'type': 'update',
                'action': f"Update declining article: {worst_decline['title']}",
                'reason': f"Traffic down {abs(worst_decline['change_percent']):.1f}% ({worst_decline['previous_pageviews']:,} → {worst_decline['pageviews']:,} pageviews). Needs refresh.",
                'url': worst_decline['path'],
                'change_percent': worst_decline['change_percent']
            })

        # Low CTR
        if opportunities.get('low_ctr'):
            worst_ctr = opportunities['low_ctr'][0]
            recommendations.append({
                'priority': 'medium',
                'type': 'optimize_meta',
                'action': f"Improve meta elements for: {worst_ctr['url']}",
                'reason': f"Getting {worst_ctr['impressions']:,} impressions but only {worst_ctr['ctr']}% CTR. Better title/description could add {worst_ctr['missed_clicks']:,} clicks/month.",
                'url': worst_ctr['url'],
                'potential_clicks': worst_ctr['missed_clicks']
            })

        # Trending topics
        if opportunities.get('trending_topics'):
            top_trend = opportunities['trending_topics'][0]
            recommendations.append({
                'priority': 'medium',
                'type': 'create_new',
                'action': f"Create content for trending topic: '{top_trend['query']}'",
                'reason': f"Search interest up {top_trend['change_percent']:.1f}% with {top_trend['recent_impressions']:,} recent impressions. Strike while hot!",
                'query': top_trend['query'],
                'growth': top_trend['change_percent']
            })

        return recommendations

    def generate_seo_opportunities(self, **options: Any) -> Dict[str, Any]:
        """Run the bounded GSC-first opportunity workflow."""
        if not self.gsc:
            return {
                'schema_version': 'site-seo-opportunities/v1',
                'provider_status': self.provider_status,
                'opportunities': [],
                'errors': [{'type': 'missing_gsc', 'message': 'Google Search Console is unavailable.'}],
            }
        return SEOOpportunityWorkflow(self.gsc, self.dfs).run(**options)


    def get_site_health(
        self,
        urls_to_inspect: Optional[List[str]] = None,
        days: int = 30,
        decay_days_recent: int = 30,
        decay_days_comparison: int = 90,
        indexing_max_urls: int = 100,
        rich_results_max_urls: int = 75,
        cwv_max_urls: int = 5
    ) -> Dict[str, Any]:
        """
        Run a comprehensive site health check using GSC data.

        Surfaces indexing issues, sitemap problems, keyword cannibalization,
        content decay, rich result coverage, HTTPS readiness, and Core Web Vitals.

        Args:
            urls_to_inspect: Optional list of URLs to run through URL Inspection API.
                             If None, skips URL inspection.
            days: Days for analytics queries
            decay_days_recent: Recent period for content decay detection
            decay_days_comparison: Comparison period for content decay
            indexing_max_urls: Max URLs used for indexing report sampling
            rich_results_max_urls: Max URLs used for merchant/product rich result sampling
            cwv_max_urls: Max URLs sampled for CWV (mobile + desktop)

        Returns:
            Dict with health check sections
        """
        health: Dict[str, Any] = {
            'generated_at': datetime.now().isoformat(),
            'indexing_issues': None,
            'sitemaps': None,
            'cannibalization': None,
            'content_decay': None,
            'performance_by_device': None,
            'performance_by_country': None,
            'sitemap_url_inspection': None,
            'page_indexing_report': None,
            'merchant_listings': None,
            'product_snippets': None,
            'https_report': None,
            'core_web_vitals': None,
        }

        if not self.gsc:
            health["provider_status"] = self.provider_status
            health["errors"] = [{"type": "missing_gsc", "message": "Google Search Console is unavailable"}]
            return health

        # URL Inspection
        if urls_to_inspect:
            try:
                health['indexing_issues'] = self.gsc.get_indexing_issues(urls_to_inspect)
            except Exception as e:
                health['indexing_issues'] = {'error': str(e)}

        # Sitemaps
        try:
            health['sitemaps'] = self.gsc.list_sitemaps()
        except Exception as e:
            health['sitemaps'] = {'error': str(e)}

        # Keyword cannibalization
        try:
            health['cannibalization'] = self.gsc.get_keyword_cannibalization(days=days)
        except Exception as e:
            health['cannibalization'] = {'error': str(e)}

        # Content decay
        try:
            health['content_decay'] = self.gsc.get_content_decay(
                days_recent=decay_days_recent,
                days_comparison=decay_days_comparison
            )
        except Exception as e:
            health['content_decay'] = {'error': str(e)}

        # Device breakdown
        try:
            health['performance_by_device'] = self.gsc.get_performance_by_device(days=days)
        except Exception as e:
            health['performance_by_device'] = {'error': str(e)}

        # Country breakdown
        try:
            health['performance_by_country'] = self.gsc.get_performance_by_country(days=days)
        except Exception as e:
            health['performance_by_country'] = {'error': str(e)}

        # Sitemap-scoped URL Inspection report (legacy alias retained below)
        try:
            sitemap_inspection = self.gsc.get_sitemap_url_inspection_report(
                urls=urls_to_inspect,
                max_urls=indexing_max_urls
            )
            health['sitemap_url_inspection'] = sitemap_inspection
            health['page_indexing_report'] = sitemap_inspection  # legacy alias
        except Exception as e:
            error = {'error': str(e)}
            health['sitemap_url_inspection'] = error
            health['page_indexing_report'] = error

        # Merchant listings report
        try:
            health['merchant_listings'] = self.gsc.get_merchant_listings_report(
                days=days,
                urls=urls_to_inspect,
                max_urls=rich_results_max_urls
            )
        except Exception as e:
            health['merchant_listings'] = {'error': str(e)}

        # Product snippets report
        try:
            health['product_snippets'] = self.gsc.get_product_snippets_report(
                days=days,
                urls=urls_to_inspect,
                max_urls=rich_results_max_urls
            )
        except Exception as e:
            health['product_snippets'] = {'error': str(e)}

        # HTTPS report
        try:
            health['https_report'] = self.gsc.get_https_report(
                days=days,
                urls=urls_to_inspect,
                max_urls=indexing_max_urls
            )
        except Exception as e:
            health['https_report'] = {'error': str(e)}

        # Core Web Vitals (mobile + desktop)
        try:
            health['core_web_vitals'] = self.gsc.get_core_web_vitals_report(
                urls=urls_to_inspect,
                max_urls=cwv_max_urls,
                include_mobile=True,
                include_desktop=True
            )
        except Exception as e:
            health['core_web_vitals'] = {'error': str(e)}

        return health


    def get_priority_queue(
        self,
        limit: int = 10
    ) -> List[Dict[str, Any]]:
        """
        Get prioritized list of content tasks

        Args:
            limit: Number of tasks to return

        Returns:
            Prioritized task list for Performance Agent
        """
        opportunities = self.identify_content_opportunities()
        recommendations = self._generate_recommendations(opportunities)

        # Sort by priority
        priority_order = {'high': 0, 'medium': 1, 'low': 2}
        recommendations.sort(key=lambda x: priority_order.get(x['priority'], 3))

        return recommendations[:limit]


# Example usage
if __name__ == "__main__":
    aggregator = DataAggregator()

    print("=" * 80)
    print("CONTENT PERFORMANCE REPORT")
    print("=" * 80)

    # Generate full report
    report = aggregator.generate_performance_report(days=30)

    print(f"\nReport Period: Last {report['period_days']} days")
    print(f"Generated: {report['generated_at']}")

    # Summary
    if report['summary']:
        print("\n📊 SUMMARY")
        print("-" * 80)
        if 'total_pageviews' in report['summary']:
            print(f"Total Pageviews: {report['summary']['total_pageviews']:,}")
            print(f"Total Sessions: {report['summary']['total_sessions']:,}")
            print(f"Avg Engagement Rate: {report['summary']['avg_engagement_rate']:.1%}")
        if 'total_clicks' in report['summary']:
            print(f"Total Clicks (GSC): {report['summary']['total_clicks']:,}")
            print(f"Total Impressions: {report['summary']['total_impressions']:,}")
            print(f"Avg CTR: {report['summary']['avg_ctr']:.2%}")

    # Top performers
    if report.get('top_performers'):
        print("\n🏆 TOP 10 PERFORMERS")
        print("-" * 80)
        for i, page in enumerate(report['top_performers'][:10], 1):
            print(f"{i}. {page['title']}")
            print(f"   {page['pageviews']:,} views | {page['engagement_rate']:.1%} engagement")

    # Recommendations
    if report.get('recommendations'):
        print("\n✅ TOP RECOMMENDATIONS")
        print("-" * 80)
        for i, rec in enumerate(report['recommendations'][:5], 1):
            print(f"\n{i}. [{rec['priority'].upper()}] {rec['action']}")
            print(f"   {rec['reason']}")

    print("\n" + "=" * 80)
