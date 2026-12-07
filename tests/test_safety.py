import math
import unittest
from datetime import date, datetime, timedelta, timezone

from sellputer import options, quality


class SafetyMetricsTest(unittest.TestCase):
    def test_enrich_contract_safety_computes_hv_buffer_and_tail_loss(self):
        cand = {
            "price_now": 100.0,
            "hv20": 0.80,
            "ret_3d": 0.02,
            "vs_sma50": 0.05,
            "forward_pe": 18.0,
            "not_equity": False,
            "earnings_conflict": False,
        }
        contract = {
            "strike": 90.0,
            "dte": 30,
            "iv": 0.60,
            "premium": 2.0,
            "buffer_sd": 0.58,
            "crosses_earnings": False,
            "earnings_unknown": False,
        }
        out = options.enrich_contract_safety(cand, dict(contract), ai_risk="中")
        t = 30 / 365
        expected_hv_buf = round((100.0 - 90.0) / (100.0 * 0.80 * math.sqrt(t)), 2)
        expected_tail = round(max(0.0, 90.0 - 100.0 * math.exp(-0.80 * math.sqrt(t))) / 2.0, 1)
        self.assertEqual(out["buffer_hv_sd"], expected_hv_buf)
        self.assertEqual(out["tail_loss_ratio"], expected_tail)
        self.assertIn("缓冲薄", out["safety_flags"])
        self.assertIn("HV>IV", out["safety_flags"])
        self.assertNotIn("急涨", out["safety_flags"])
        self.assertNotIn("高PE", out["safety_flags"])
        self.assertNotIn("财报存疑", out["safety_flags"])
        self.assertIsInstance(out["safety_score"], int)
        self.assertGreaterEqual(out["safety_score"], 0)
        self.assertLessEqual(out["safety_score"], 100)

    def test_all_safety_flags_triggered_and_score_lower_than_safe(self):
        risky_cand = {
            "price_now": 200.0,
            "hv20": 0.90,
            "ret_3d": 0.11,
            "vs_sma50": 0.35,
            "forward_pe": 120.0,
            "not_equity": False,
            "earnings_conflict": True,
        }
        risky_contract = {
            "strike": 190.0,
            "dte": 14,
            "iv": 0.65,
            "premium": 2.5,
            "buffer_sd": 0.39,
            "crosses_earnings": False,
            "earnings_unknown": False,
        }
        safe_cand = {
            "price_now": 200.0,
            "hv20": 0.30,
            "ret_3d": -0.01,
            "vs_sma50": 0.02,
            "forward_pe": 16.0,
            "not_equity": False,
            "earnings_conflict": False,
        }
        safe_contract = {
            "strike": 170.0,
            "dte": 21,
            "iv": 0.48,
            "premium": 2.5,
            "buffer_sd": 1.30,
            "crosses_earnings": False,
            "earnings_unknown": False,
        }
        r = options.enrich_contract_safety(risky_cand, dict(risky_contract), ai_risk="高")
        s = options.enrich_contract_safety(safe_cand, dict(safe_contract), ai_risk="低")
        self.assertEqual(set(r["safety_flags"]), {"缓冲薄", "HV>IV", "急涨", "高PE", "财报存疑"})
        self.assertEqual(s["safety_flags"], [])
        self.assertGreater(s["safety_score"], r["safety_score"])

    def test_zero_and_missing_values_and_etf_do_not_crash(self):
        etf_cand = {
            "price_now": 50.0,
            "hv20": 0.0,
            "ret_3d": None,
            "vs_sma50": None,
            "forward_pe": None,
            "not_equity": True,
            "earnings_conflict": False,
        }
        contract = {
            "strike": 45.0,
            "dte": 14,
            "iv": 0.60,
            "premium": 0.0,
            "buffer_sd": 0.85,
            "crosses_earnings": False,
            "earnings_unknown": True,
        }
        out = options.enrich_contract_safety(etf_cand, dict(contract))
        self.assertIsNone(out["buffer_hv_sd"])
        self.assertIsNone(out["tail_loss_ratio"])
        self.assertNotIn("财报存疑", out["safety_flags"])
        self.assertNotIn("高PE", out["safety_flags"])
        self.assertIsInstance(out["safety_score"], int)


class EarningsCrossCheckTest(unittest.TestCase):
    def test_merge_earnings_dates_detects_conflict_and_picks_earlier(self):
        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        d1 = date(2026, 12, 20)
        d2 = date(2026, 12, 12)
        info = {"earningsTimestamp": datetime(d1.year, d1.month, d1.day, tzinfo=timezone.utc).timestamp()}
        calendar = {"Earnings Date": [d2]}
        nxt, est, conflict = quality._merge_earnings_dates(info, calendar, now=now)
        self.assertEqual(nxt, "2026-12-12")
        self.assertFalse(est)
        self.assertTrue(conflict)

    def test_merge_earnings_dates_no_conflict_within_two_days(self):
        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        d1 = date(2026, 12, 20)
        d2 = date(2026, 12, 21)
        info = {"earningsTimestamp": datetime(d1.year, d1.month, d1.day, tzinfo=timezone.utc).timestamp()}
        calendar = {"Earnings Date": [d2]}
        nxt, est, conflict = quality._merge_earnings_dates(info, calendar, now=now)
        self.assertEqual(nxt, "2026-12-20")
        self.assertFalse(est)
        self.assertFalse(conflict)

    def test_merge_earnings_dates_fallback_to_estimate(self):
        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        past = now - timedelta(days=30)
        info = {"earningsTimestamp": past.timestamp()}
        nxt, est, conflict = quality._merge_earnings_dates(info, None, now=now)
        self.assertEqual(nxt, (past.date() + timedelta(days=quality.EARNINGS_GAP_DAYS)).isoformat())
        self.assertTrue(est)
        self.assertFalse(conflict)

    def test_merge_earnings_dates_accepts_dataframe_and_empty_calendars(self):
        import pandas as pd

        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        info = {}
        frame = pd.DataFrame({0: [pd.Timestamp("2026-12-15")]}, index=["Earnings Date"])
        self.assertEqual(quality._merge_earnings_dates(info, frame, now=now), ("2026-12-15", False, False))
        self.assertEqual(quality._merge_earnings_dates(info, pd.DataFrame(), now=now), (None, False, False))
        self.assertEqual(quality._merge_earnings_dates(info, {}, now=now), (None, False, False))


if __name__ == "__main__":
    unittest.main()
