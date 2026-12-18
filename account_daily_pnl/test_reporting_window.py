from datetime import date
from decimal import Decimal
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dashboard.marketdata.trading_calendar import trading_days
from .reporting import REPORTING_START, account_chart_rows, incomplete_reports, report_target
from .resend import resend_request


class ReportingWindowTests(unittest.TestCase):
    def test_trading_days_exclude_today_weekends_and_holidays(self):
        with TemporaryDirectory() as cache:
            for today, expected in (("2026-12-16", "2026-12-14"), ("2026-12-14", "2026-12-10"),
                                    ("2026-12-13", "2026-12-10"), ("2026-01-06", "2025-12-31")):
                days, latest = trading_days("2025-12-30", date.fromisoformat(today), cache)
                self.assertEqual(report_target(days), expected)
                with self.assertRaises(ValueError):
                    report_target(days, latest)

    def test_income_only_supports_a_strong_same_day_match(self):
        from .business_check import prefer_current
        value = Decimal("100000")
        self.assertFalse(prefer_current(value, value + 9, value + 1))
        self.assertFalse(prefer_current(value, value + 5000, value + 101))
        self.assertTrue(prefer_current(value, value + 5000, value + 100))
        self.assertFalse(prefer_current(value, None, value + 1))
        self.assertFalse(prefer_current(None, value, value))

    def test_linear_dates_default_to_prior_without_reusing_a_close(self):
        from .business_check import SWAP, STRATEGY, resolve_dates
        from .reporting import aligned_accounts
        fri, mon, tue = calendar = ["2026-12-11", "2026-12-14", "2026-12-15"]
        expected = {mon: {"swap": fri, "strategy": mon}, tue: {"swap": mon, "strategy": tue}}
        values = {fri: Decimal("13"), mon: Decimal("20"), tue: Decimal("51")}
        controls = {d: {SWAP: {"income_daily": values[pair["swap"]] + Decimal("0.01")},
                        STRATEGY: {"income_daily": values[pair["strategy"]]}}
                    for d, pair in expected.items()}
        with patch("account_daily_pnl.business_check.linear_control", side_effect=lambda _, d: controls[d]), \
             patch("account_daily_pnl.business_check.overview", side_effect=lambda _, d, s: values[d]):
            dates, issues = resolve_dates(calendar, mon, {}, values, values)
            self.assertEqual((dates, issues), (expected, []))
            controls[mon][SWAP]["income_daily"] = values[mon]
            audit = {}
            dates, issues = resolve_dates(calendar, mon, {}, values, values, evidence=audit)
            self.assertFalse(issues)
            self.assertEqual(dates, expected)
            self.assertIn("避免重复", audit[mon]["swap"]["reason"])
            values[tue] = values[mon]
            controls[mon][STRATEGY] = {}
            dates, issues = resolve_dates(calendar, mon, {}, values, values)
            self.assertFalse(issues)
            self.assertEqual(dates[tue]["strategy"], mon)
            self.assertEqual(dates[mon]["strategy"], fri)
        ledger = [{"day": d, "account": a, "pnl": v} for d, v in ((fri, 1), (mon, 10), (tue, 100))
                  for a in ("2602", "5524", "5526")]
        self.assertEqual([r["pnl"] for r in aligned_accounts(ledger, expected)], [1, 1, 10, 12, 10, 10, 100, 120])

    def test_chart_restarts_but_original_history_remains(self):
        data = [{"day": day, "pnl": Decimal(value), "account": "2602", "history_pnl": 300}
                for day, value in [("2026-12-07", 100), ("2026-12-08", 20), ("2026-12-09", -7)]]
        visible = account_chart_rows(data, REPORTING_START)
        self.assertEqual([r["interval_pnl"] for r in visible], [20, 13])
        self.assertNotIn("interval_pnl", data[1])

    def test_stale_desk_or_exposure_blocks_delivery(self):
        target = "2026-12-14"
        current = {"annual": {"latest": target}}
        report = {"reporting": {"profit": current, "exposure": {"latest": "2026-12-11"}},
                  "desk_days": {"境内指数互换台": None},
                  "swap_business": {"groups": {"lending": current, "client_position": current}}}
        self.assertEqual(incomplete_reports(target, target, report),
                         ["指数敞口（2026-12-11）", "境内指数互换台（无数据）"])

    def test_manual_resend_preserves_overrides_and_never_uses_automatic_key(self):
        mail = {"subject": "sample"}
        task = {"result_mail": "queue", "mail_overrides": {"to": ["sample@example.invalid"]}}
        a, b = resend_request(mail, task), resend_request(mail, task)
        self.assertNotEqual(a["idempotency_key"], b["idempotency_key"])
        self.assertEqual(a["mail_overrides"], task["mail_overrides"])
        self.assertEqual(a["mail"], mail)
        with self.assertRaises(ValueError):
            resend_request(mail, {"result_mail": "preview"})
