from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "reddit_monitor.py"
SPEC = importlib.util.spec_from_file_location("reddit_monitor", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
reddit_monitor = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = reddit_monitor
SPEC.loader.exec_module(reddit_monitor)


class RedditMonitorPreflightTests(unittest.TestCase):
    def test_detect_account_age_requirement_parses_months(self) -> None:
        days, note = reddit_monitor.detect_account_age_requirement(
            "Accounts must be at least 1 month old before posting."
        )

        self.assertEqual(days, 30)
        self.assertIn("1 month", note.lower())

    def test_build_subreddit_preflight_marks_unknown_eligibility_high_risk(self) -> None:
        account = reddit_monitor.PostingAccount(username="tester")
        source = {
            "rule_texts": [
                "Accounts must be at least 30 days old before posting.",
                "Need 5 prior comments in the community.",
            ],
            "combined_text": (
                "Accounts must be at least 30 days old before posting. "
                "Need 5 prior comments in the community."
            ),
        }

        preflight = reddit_monitor.build_subreddit_preflight("example", account, source)

        self.assertEqual(preflight["posting_risk"], "high")
        self.assertEqual(preflight["eligibility"]["account_age_days_required"], 30)
        self.assertEqual(preflight["eligibility"]["prior_comments_required"], 5)
        self.assertTrue(any("unknown" in assumption.lower() for assumption in preflight["assumptions"]))
        self.assertTrue(any("comment-first warmup" in step.lower() for step in preflight["fallback_plan"]))

    def test_apply_preflight_gate_downgrades_post_recommendation_on_high_risk(self) -> None:
        decision, reason, warning = reddit_monitor.apply_preflight_gate(
            "reply_disclosed_mention",
            "High fit and promo allowed with disclosure.",
            {
                "posting_risk": "high",
                "posting_risk_reason": "Posting account appears younger than the subreddit requirement.",
            },
        )

        self.assertEqual(decision, "save_manual_review")
        self.assertIn("high-risk", reason.lower())
        self.assertIn("do not recommend posting", warning.lower())

    def test_apply_preflight_gate_blocks_disclosed_mention_when_live_rules_disallow_promo(self) -> None:
        decision, reason, warning = reddit_monitor.apply_preflight_gate(
            "reply_disclosed_mention",
            "High fit and promo allowed with disclosure.",
            {
                "posting_risk": "medium",
                "posting_risk_reason": "Posting may be allowed only as advice-first or with moderator approval.",
                "eligibility": {
                    "promo_restricted": True,
                    "disclosure_requirement": "",
                },
            },
        )

        self.assertEqual(decision, "save_manual_outreach")
        self.assertIn("promotion", reason.lower())
        self.assertIn("advice-only", warning.lower())

    def test_build_subreddit_preflight_uses_per_subreddit_participation_for_warmup(self) -> None:
        account = reddit_monitor.PostingAccount(
            username="tester",
            prior_subreddit_comments_map={"inventoryhelp": 0},
            prior_subreddit_posts_map={"inventoryhelp": 0},
        )

        preflight = reddit_monitor.build_subreddit_preflight(
            "inventoryhelp",
            account,
            {
                "rule_texts": ["No advertising"],
                "combined_text": "No advertising",
            },
        )

        self.assertEqual(preflight["eligibility"]["known_prior_comments"], 0)
        self.assertTrue(
            any("pre-warm the account" in step.lower() for step in preflight["fallback_plan"])
        )

    def test_score_discovery_candidate_rewards_audience_and_solution_fit(self) -> None:
        preflight = {
            "posting_risk": "low",
            "rule_notes": [],
        }
        scores = reddit_monitor.score_discovery_candidate(
            candidate={
                "subreddit": "inventoryhelp",
                "title": "Inventory learners helping each other",
                "public_description": "A community for pronunciation practice and speaking confidence.",
                "description": "",
                "subscribers": 100000,
            },
            audience_keywords=["inventory learners", "speaking confidence"],
            pain_points=["nervous", "embarrassed"],
            solution_keywords=["pronunciation practice", "shadowing"],
            preflight=preflight,
        )

        self.assertGreater(scores["audience_score"], 0)
        self.assertGreater(scores["solution_score"], 0)
        self.assertGreater(scores["overall_score"], 0.45)

    def test_calc_scores_uses_partial_signal_overlap_and_blocked_intent(self) -> None:
        scores = reddit_monitor.calc_scores(
            item={
                "text": (
                    "I get nervous speaking Inventory and need better pronunciation practice, "
                    "but I do not want an app recommendation."
                ),
                "subreddit": "languagelearning",
            },
            keywords=["speaking confidence", "pronunciation"],
            pain_points=["nervous", "embarrassed"],
            relevance_keywords=["pronunciation feedback", "speaking practice"],
            allow_promo_subs={"languagelearning"},
            disallow_promo_subs=set(),
        )

        self.assertTrue(scores["blocked_intent"])
        self.assertGreater(scores["keyword_signal"], 0)
        self.assertGreater(scores["pain_signal"], 0)
        self.assertLess(scores["fit_score"], 0.8)

    def test_generate_template_draft_is_less_campaign_like(self) -> None:
        draft = reddit_monitor.generate_template_draft(
            item={
                "title": "How do I stop freezing when I speak Inventory?",
                "text": "I get nervous in conversation and freeze.",
                "kind": "post",
            },
            decision="reply_pure_advice",
            product_name="Example Brand",
            product_description="AI feedback",
            disclosure_line="Disclosure: I work on Example Brand.",
            workflow=reddit_monitor.WorkflowSettings(),
        )

        self.assertIn('On "How do I stop freezing when I speak Inventory?"', draft)
        self.assertNotIn("You shared a clear issue around", draft)
        self.assertNotIn("7-day practice plan", draft)

    def test_warmup_template_draft_uses_short_reddit_native_structure(self) -> None:
        draft = reddit_monitor.generate_template_draft(
            item={
                "id": "abc",
                "title": "How do I stop freezing when I speak Inventory?",
                "text": "I get nervous in conversation and freeze.",
                "kind": "post",
                "subreddit": "inventoryhelp",
            },
            decision="reply_pure_advice",
            product_name="Example Brand",
            product_description="AI feedback",
            disclosure_line="Disclosure: I work on Example Brand.",
            workflow=reddit_monitor.WorkflowSettings(draft_batch_mode="warmup"),
        )

        self.assertNotIn("\n-", draft)
        self.assertIn("freez", draft.lower())

    def test_apply_warmup_humanizer_flags_repeated_batch_scaffolding(self) -> None:
        candidates = [
            {
                "id": "1",
                "subreddit": "inventoryhelp",
                "title": "How do I stop freezing when I speak Inventory?",
                "text": "I freeze when I speak Inventory live.",
                "decision": "reply_pure_advice",
                "draft": "I'm curious if smaller reps would help. Record one line. Keep the loop short.",
            },
            {
                "id": "2",
                "subreddit": "inventoryhelp",
                "title": "How do I handle Inventory R?",
                "text": "Inventory R is rough for me.",
                "decision": "reply_pure_advice",
                "draft": "I'm curious if you can isolate the Inventory R first. Record one line. Keep the loop short.",
            },
        ]

        summary = reddit_monitor.apply_warmup_humanizer(
            candidates,
            workflow=reddit_monitor.WorkflowSettings(draft_batch_mode="warmup", humanizer_max_retries=0),
            product_name="Example Brand",
            product_description="AI feedback",
            disclosure_line="Disclosure: I work on Example Brand.",
        )

        self.assertIn("i'm curious if", summary["repeated_starters"])
        self.assertIn("im_curious", summary["repeated_phrase_families"])
        self.assertEqual(candidates[0]["humanizer_audit"]["risk"], "high")
        self.assertTrue(
            any("batch repetition" in note.lower() for note in candidates[0]["humanizer_audit"]["detector_notes"])
        )

    def test_apply_warmup_humanizer_revises_medium_risk_batch_once(self) -> None:
        candidates = [
            {
                "id": "1",
                "subreddit": "inventoryhelp",
                "title": "How do I stop freezing when I speak Inventory?",
                "text": "I freeze when I speak Inventory live.",
                "decision": "reply_pure_advice",
                "draft": "I'm curious if smaller reps would help. Record one line. Keep the loop short.",
            },
            {
                "id": "2",
                "subreddit": "inventoryhelp",
                "title": "How do I handle Inventory R?",
                "text": "Inventory R is rough for me.",
                "decision": "reply_pure_advice",
                "draft": "I'm curious if you can isolate the Inventory R first. Record one line. Keep the loop short.",
            },
        ]

        summary = reddit_monitor.apply_warmup_humanizer(
            candidates,
            workflow=reddit_monitor.WorkflowSettings(draft_batch_mode="warmup", humanizer_max_retries=1),
            product_name="Example Brand",
            product_description="AI feedback",
            disclosure_line="Disclosure: I work on Example Brand.",
        )

        self.assertGreaterEqual(summary["revised"], 1)
        self.assertNotIn("I'm curious", candidates[0]["draft"])
        self.assertIn(candidates[0]["humanizer_audit"]["risk"], {"low", "medium"})

    def test_analyze_reddit_humanizer_flags_oddly_specific_coached_phrasing(self) -> None:
        audit = reddit_monitor.analyze_reddit_humanizer(
            "Pick one short clip, say it out loud a few times, then compare where the vowels or rhythm drift.",
            {
                "title": "How do I improve Inventory pronunciation?",
                "text": "I want to sound better in Inventory.",
                "subreddit": "inventoryhelp",
            },
        )

        self.assertIn("vowels_or_rhythm", audit["oddly_specific_phrase_families"])
        self.assertTrue(
            any("oddly specific" in note.lower() for note in audit["detector_notes"])
        )
        self.assertIn(audit["risk"], {"medium", "high"})

    def test_build_personas_falls_back_to_single_default(self) -> None:
        personas = reddit_monitor.build_personas(
            {},
            reddit_monitor.PostingAccount(username="tester"),
        )

        self.assertEqual(len(personas), 1)
        self.assertEqual(personas[0].key, "default")

    def test_route_persona_prefers_community_voice_for_advice_only_in_strict_subreddit(self) -> None:
        personas = [
            reddit_monitor.PersonaProfile(
                key="pratim_founder",
                display_name="Pratim Founder",
                voice="founder",
                affiliation="affiliated",
                founder_context=True,
                preferred_subreddits=["languagelearning"],
                topical_keywords=["pronunciation feedback"],
                posting_account=reddit_monitor.PostingAccount(username="founder", combined_karma=300),
            ),
            reddit_monitor.PersonaProfile(
                key="community_helper",
                display_name="Community Helper",
                voice="community",
                affiliation="community",
                founder_context=False,
                preferred_subreddits=["inventoryhelp"],
                topical_keywords=["pronunciation"],
                posting_account=reddit_monitor.PostingAccount(username="helper", combined_karma=300),
            ),
        ]

        routed = reddit_monitor.route_persona_for_candidate(
            item={
                "subreddit": "inventoryhelp",
                "title": "How to learn pronunciation",
                "text": "I need help with pronunciation.",
            },
            decision="reply_pure_advice",
            product_name="Example Brand",
            preflight_source_map={
                "inventoryhelp": {
                    "rule_texts": ["No advertising"],
                    "combined_text": "No advertising",
                }
            },
            personas=personas,
        )

        self.assertEqual(routed["selected"]["persona"], "community_helper")

    def test_fetch_json_cached_uses_cache_when_budget_is_exhausted(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_dir = Path(tmpdir)
            cache_path = cache_dir / "search" / "sample.json"
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps(
                    {
                        "cached_at": reddit_monitor.now_iso(),
                        "url": "https://example.test",
                        "data": {"data": {"children": []}},
                    }
                ),
                encoding="utf-8",
            )
            budget = reddit_monitor.RequestBudget(1)
            budget.consume()
            warnings: list[str] = []

            payload = reddit_monitor.fetch_json_cached(
                url="https://example.test",
                cache_dir=cache_dir,
                namespace="search",
                cache_key="sample",
                ttl_sec=3600,
                budget=budget,
                network_warnings=warnings,
            )

            self.assertEqual(payload, {"data": {"children": []}})
            self.assertEqual(warnings, [])

    @mock.patch.object(reddit_monitor, "fetch_json")
    def test_fetch_json_cached_writes_cache_after_network_fetch(self, mock_fetch_json: mock.Mock) -> None:
        mock_fetch_json.return_value = {"data": {"children": [1]}}
        with tempfile.TemporaryDirectory() as tmpdir:
            warnings: list[str] = []
            payload = reddit_monitor.fetch_json_cached(
                url="https://example.test",
                cache_dir=Path(tmpdir),
                namespace="search",
                cache_key="sample",
                ttl_sec=3600,
                budget=reddit_monitor.RequestBudget(3),
                network_warnings=warnings,
            )

            self.assertEqual(payload["data"]["children"], [1])
            written = json.loads((Path(tmpdir) / "search" / "sample.json").read_text(encoding="utf-8"))
            self.assertIn("cached_at", written)

    @mock.patch.object(reddit_monitor, "collect_search_items")
    @mock.patch.object(reddit_monitor, "collect_subreddit_items")
    @mock.patch.object(reddit_monitor, "fetch_preflight_map")
    @mock.patch.object(reddit_monitor, "load_runtime_state")
    @mock.patch.object(reddit_monitor, "save_runtime_state")
    def test_run_monitor_returns_output_contract_and_network_warnings(
        self,
        mock_save_runtime_state: mock.Mock,
        mock_load_runtime_state: mock.Mock,
        mock_fetch_preflight_map: mock.Mock,
        mock_collect_subreddit_items: mock.Mock,
        mock_collect_search_items: mock.Mock,
    ) -> None:
        mock_load_runtime_state.return_value = {"seen_permalinks": []}
        mock_fetch_preflight_map.return_value = (
            {
                "languagelearning": {
                    "rule_texts": ["No advertising"],
                    "combined_text": "No advertising",
                }
            },
            ["preflight:languagelearning: temporary fetch issue"],
        )
        mock_collect_subreddit_items.return_value = [
            {
                "source": "subreddit_new",
                "kind": "post",
                "subreddit": "languagelearning",
                "id": "abc",
                "author": "user1",
                "title": "Need help with Inventory pronunciation",
                "text": (
                    "I need pronunciation feedback for Inventory R. "
                    "My speaking practice keeps breaking down and I keep freezing during Inventory conversations."
                ),
                "permalink": "https://reddit.test/r/languagelearning/abc",
                "created_utc": None,
                "created_at": "2026-03-11T00:00:00+00:00",
            }
        ]
        mock_collect_search_items.return_value = []

        output = reddit_monitor.run_monitor(
            subreddits=["languagelearning"],
            keywords=["pronunciation", "Inventory R", "speaking practice"],
            pain_points=["freezing", "need help"],
            relevance_keywords=["pronunciation feedback", "Inventory conversations", "speaking practice"],
            product_name="Example Brand",
            product_description="AI Inventory speaking feedback",
            disclosure_line="Disclosure: I work on Example Brand.",
            allow_promo_subs={"languagelearning"},
            disallow_promo_subs=set(),
            thresholds=reddit_monitor.Thresholds(mention_threshold=0.2),
            llm=reddit_monitor.LLMSettings(enabled=False),
            posting_account=reddit_monitor.PostingAccount(username="tester"),
            exclude_authors=set(),
            exclude_terms=[],
            posts_limit=10,
            comments_limit=10,
            search_limit=10,
            max_item_age_hours=72,
            runtime=reddit_monitor.RunStateSettings(
                state_path="/tmp/reddit-monitor-test-state.json",
                cache_dir="/tmp/reddit-monitor-test-cache",
                http_budget=10,
                shortlist_limit=4,
            ),
            personas=[
                reddit_monitor.PersonaProfile(
                    key="community_helper",
                    display_name="Community Helper",
                    voice="community",
                    affiliation="community",
                    posting_account=reddit_monitor.PostingAccount(username="tester"),
                )
            ],
            workflow=reddit_monitor.WorkflowSettings(),
        )

        self.assertIn("network_warnings", output)
        self.assertIn("summary", output)
        self.assertIn("candidates", output)
        self.assertEqual(len(output["candidates"]), 1)
        self.assertTrue(output["network_warnings"])
        self.assertIn("save_manual_outreach", output["summary"])
        self.assertEqual(output["candidates"][0]["subreddit_preflight"]["posting_risk"], "medium")
        self.assertEqual(output["candidates"][0]["persona_router"]["selected"]["persona"], "community_helper")
        self.assertEqual(output["candidates"][0]["reply_target"]["target_type"], "post_reply")
        self.assertEqual(
            output["candidates"][0]["reply_target"]["permalink"],
            "https://reddit.test/r/languagelearning/abc",
        )
        mock_save_runtime_state.assert_called_once()

    @mock.patch.object(reddit_monitor, "save_runtime_state")
    @mock.patch.object(reddit_monitor, "load_runtime_state")
    @mock.patch.object(reddit_monitor, "collect_search_items")
    @mock.patch.object(reddit_monitor, "collect_subreddit_items")
    @mock.patch.object(reddit_monitor, "fetch_preflight_map")
    def test_run_monitor_skips_seen_items_and_defers_preflight_outside_shortlist(
        self,
        mock_fetch_preflight_map: mock.Mock,
        mock_collect_subreddit_items: mock.Mock,
        mock_collect_search_items: mock.Mock,
        mock_load_runtime_state: mock.Mock,
        mock_save_runtime_state: mock.Mock,
    ) -> None:
        mock_load_runtime_state.return_value = {
            "seen_permalinks": ["https://reddit.test/r/inventoryhelp/old"]
        }
        mock_fetch_preflight_map.return_value = ({}, [])
        mock_collect_subreddit_items.return_value = [
            {
                "source": "subreddit_new",
                "kind": "post",
                "subreddit": "inventoryhelp",
                "id": "old",
                "author": "user1",
                "title": "Old one",
                "text": "Need help with pronunciation",
                "permalink": "https://reddit.test/r/inventoryhelp/old",
                "created_utc": None,
                "created_at": "2026-03-11T00:00:00+00:00",
            },
            {
                "source": "subreddit_new",
                "kind": "post",
                "subreddit": "inventoryhelp",
                "id": "new",
                "author": "user2",
                "title": "New one",
                "text": "Need help with Inventory pronunciation and speaking practice",
                "permalink": "https://reddit.test/r/inventoryhelp/new",
                "created_utc": None,
                "created_at": "2026-03-11T00:00:00+00:00",
            },
        ]
        mock_collect_search_items.return_value = []

        output = reddit_monitor.run_monitor(
            subreddits=["inventoryhelp"],
            keywords=["pronunciation"],
            pain_points=["need help"],
            relevance_keywords=["speaking practice"],
            product_name="Example Brand",
            product_description="AI Inventory speaking feedback",
            disclosure_line="Disclosure: I work on Example Brand.",
            allow_promo_subs=set(),
            disallow_promo_subs={"inventoryhelp"},
            thresholds=reddit_monitor.Thresholds(mention_threshold=0.3),
            llm=reddit_monitor.LLMSettings(enabled=False),
            posting_account=reddit_monitor.PostingAccount(username="tester"),
            exclude_authors=set(),
            exclude_terms=[],
            posts_limit=10,
            comments_limit=10,
            search_limit=10,
            max_item_age_hours=72,
            runtime=reddit_monitor.RunStateSettings(
                state_path="/tmp/reddit-monitor-test-state.json",
                cache_dir="/tmp/reddit-monitor-test-cache",
                http_budget=8,
                shortlist_limit=1,
            ),
            personas=[
                reddit_monitor.PersonaProfile(
                    key="community_helper",
                    display_name="Community Helper",
                    voice="community",
                    affiliation="community",
                    posting_account=reddit_monitor.PostingAccount(username="tester"),
                )
            ],
            workflow=reddit_monitor.WorkflowSettings(),
        )

        self.assertEqual(len(output["candidates"]), 1)
        self.assertEqual(output["candidates"][0]["permalink"], "https://reddit.test/r/inventoryhelp/new")
        self.assertEqual(mock_fetch_preflight_map.call_count, 1)
        mock_save_runtime_state.assert_called_once()


if __name__ == "__main__":
    unittest.main()
