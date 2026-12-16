from datetime import date
from decimal import Decimal
from tempfile import TemporaryDirectory
import unittest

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
