import unittest
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from sellputer import ai, dream, due

NY = ZoneInfo("America/New_York")


class DueQuickTest(unittest.TestCase):
    def test_quick_skips_weekend(self):
        # 2026-12-06 is Sunday
        reason = due.quick_skip_reason(datetime(2026, 12, 6, 11, 0, tzinfo=NY))
        self.assertIsNotNone(reason)
        self.assertIn("not a trading day", reason)

    def test_quick_allows_trading_day(self):
        # 2026-12-07 is Monday (regular trading day)
        reason = due.quick_skip_reason(datetime(2026, 12, 7, 11, 0, tzinfo=NY))
        self.assertIsNone(reason)


class DreamReflectionRetryTest(unittest.TestCase):
    def test_reflect_with_retry_falls_back_to_medium_on_truncated_first_try(self):
        good_summary = (
            "这是一份完整的复盘总结，详细分析了最近到期合约的表现、波动率偏差以及风险评级的校准情况，"
            "涵盖多个样本与具体数字对比，确认没有遗漏任何已知的财报或大盘系统性冲击，整体结论清晰可复用，"
            "同时对后续行权价缓冲选择与尾部风险披露提出了明确改进方向。"
        )
        good = {"review_summary": good_summary, "lessons": [{"id": "a"}, {"id": "b"}], "suggestions": []}
        truncated = {"review_summary": "写到一半…", "lessons": [], "suggestions": []}
        calls = []

        def fake_ask(client, model, budget, system, schema, prompt, effort, tools):
            calls.append(effort)
            return (truncated if len(calls) == 1 else good), set()

        budget = ai.Budget(1.0)
        with patch("sellputer.dream.ai.ask", side_effect=fake_ask):
            answer, bad = dream._reflect_with_retry(
                None, "claude-sonnet-5-5", budget, {"lessons": [{"id": "a"}, {"id": "b"}]}, "high", [{"id": "a"}, {"id": "b"}]
            )

        self.assertEqual(calls, ["high", "medium"])
        self.assertIsNone(bad)
        self.assertEqual(answer, good)


if __name__ == "__main__":
    unittest.main()
