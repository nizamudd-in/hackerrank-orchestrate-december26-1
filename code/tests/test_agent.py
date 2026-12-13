"""Automated unit and integration tests for retrieval tools, decision engine, and evaluator."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import SAMPLE_REQUESTS_CSV
from decision_engine import process_request
from llm_client import OpenRouterClient, TokenUsageTracker
from tools.brief_retriever import get_campaign_brief, load_marketing_requests
from tools.db import DatabasePool
from tools.performance_retriever import check_secondary_limit, get_effective_ad_limits


class TestMarketingAgent(unittest.TestCase):
    def setUp(self) -> None:
        self.pool = DatabasePool()

    def tearDown(self) -> None:
        self.pool.close_all()

    def test_campaign_brief_retrieval(self) -> None:
        brief = get_campaign_brief("campaign_03")
        self.assertIsNotNone(brief)
        self.assertEqual(brief.campaign_id, "campaign_03")
        self.assertIn("Starbucks", brief.title)

    def test_secondary_limit_operators(self) -> None:
        self.assertTrue(check_secondary_limit(1, 25, "<=", 10.0))
        self.assertFalse(check_secondary_limit(3, 25, "<=", 10.0))
        self.assertTrue(check_secondary_limit(94, 100, ">=", 94.0))
        self.assertIsNone(check_secondary_limit(None, 25, "<=", 10.0))

    def test_ad_limits_respects_effective_on_cutoff(self) -> None:
        # scope_1017 / ad_50 has a 2026-12-16 limit of 0.0 and a 2026-12-21 limit of 125.0
        limits_17 = get_effective_ad_limits(self.pool, ["scope_1017"], "2026-12-17")
        self.assertIn(("scope_1017", "ad_50"), limits_17)
        self.assertEqual(limits_17[("scope_1017", "ad_50")].max_spend_usd, 0.0)

    def test_sample_case_01_end_to_end(self) -> None:
        reqs = load_marketing_requests(SAMPLE_REQUESTS_CSV)
        case_01 = next(r for r in reqs if r.case_id == "case_01")
        tracker = TokenUsageTracker()
        client = OpenRouterClient(tracker)
        plan = process_request(case_01, self.pool, client)

        alloc_sum = sum(a["allocation_usd"] for a in plan.allocations)
        self.assertAlmostEqual(alloc_sum + plan.unallocated_budget_usd, case_01.budget_usd)
        self.assertEqual(len(plan.allocations), 2)
        self.assertTrue(any(c.get("comparison_id") == "ab-test_01" for c in plan.comparisons))
        self.assertTrue(any(cr.get("reference") == "00:03–00:04" for cr in plan.creative_recommendations))


if __name__ == "__main__":
    unittest.main()
