from datetime import date
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook

from .business_check import daily_table
from .business_charts import write_income_gap
from .income_audit import audit_day, checked_risk, excluded_fof, risk_rows
from .ledger import POSITIONS


DAY = "2026-12-14"
CODE = "600001.SH"
ETF = "510300.SH"


class IncomeAuditTests(unittest.TestCase):
    def test_interest_independent_field_cache_and_duplicate_protection(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "risk.xlsx"
            book = Workbook()
            book.active.title = "收益总览"
            book.active["K5"] = date.fromisoformat(DAY)
            sheet = book.create_sheet("风险盈亏统计")
            sheet["A5"] = "test"
            sheet.append(["标的代码", "当日盈亏", "当日场内盈亏", "当日资产收益", "当日利率收益",
                          "当日预付金返息", "当日借贷合约利息", "合约Delta敞口", "场内Delta敞口"])
            sheet.append([CODE, 7, 0, 0, 0, 0, 7, 0, 0])
            book.save(path)
            args = ({"path": path, "sha256": "abc"}, DAY, Path(folder) / "cache.json")
            self.assertEqual(checked_risk(*args, {}, {})[0][CODE][1], 7)
            current = {("loan", CODE): ("lending", False, (D(7), D(0), D(0), D(0)))}
            risk, issue = checked_risk(*args, current, {})
            self.assertEqual(risk[CODE][1], 0)
            self.assertIn("未另加", issue)
            sheet.append([CODE, 7, 0, 0, 0, 0, 7, 0, 0])
            book.save(path)
            book.close()
            self.assertNotIn(CODE, risk_rows(path, DAY)[0])
            self.assertFalse(risk_rows(path, "2026-12-15")[0])

    def test_mirror_cancels_only_same_underlying_and_restored_leg_not_excluded(self):
        def record(value, owner=None):
            return owner, False, (D(value), D(0), D(0), D(0))
        legs = [("f", ETF, DAY, "-50", True), ("g", CODE, DAY, "10", True)]
        today = {("f", ETF): record(-150), ("mirror", ETF): record(120),
                 ("g", CODE): record(10, "lending"), ("other", CODE): record(40)}
        omitted, notes = excluded_fof(legs, today, {}, DAY)
        self.assertEqual(omitted, {ETF: -30})
        self.assertIn("已纳入", notes[CODE])

    def test_active_legacy_and_excluded_etf_are_counted_once(self):
        def position(code, qty, pnl):
            row = {"账户": "2602", "标的": code, "期末多仓": D(qty), "期末空仓": D(0),
                   "乘数": D(1), "单日盈亏": D(pnl), "费用": D(1)}
            return tuple(row.get(k) for k in POSITIONS)
        fact = {"detail": [position(ETF, 50, 4), position(CODE, 100, 9)]}
        result = {"audit": {CODE: {"lending": [100, 100, 40, 60, 60, 0, 0, 6]}},
                  "symbols": [[DAY, CODE, "融券收益", *([0] * 9), D(6)]],
                  "cash": {"lending": D(6), "client_position": D(0)}}
        risk = {ETF: (5, 0, -51, 50, -5), CODE: (10, 0, -60, 100, 0)}
        trace = {}
        rows = audit_day(DAY, fact, {CODE: {"legacy_close": D(100)}}, trace, result, risk, "", {ETF: -5}, {})
        self.assertEqual(list(map(D, trace["bridge"])), [-2, 0, -3, -4, 5])
        self.assertEqual(next(r for r in rows if r[1] == ETF)[4], -1)
        self.assertEqual(next(r for r in rows if r[1] == CODE)[6:9], (60, 60, 6))

    def test_gap_history_and_missing_control(self):
        days = [DAY, "2026-12-15", "2026-12-16"]
        evidence = dict(actual="1", income="1", reason="test")
        report = {"actual_dates": {d: dict(swap=d, strategy=d) for d in days},
                  "date_evidence": {d: dict(swap=evidence.copy(), strategy=evidence.copy()) for d in days},
                  "business_daily": {d: {"pnl": {"business_total": "3"}} for d in days},
                  "swap_business": {"groups": {k: {"history": {"rows": [dict(day=d, daily="1") for d in days]}}
                                               for k in ("lending", "client_position")}}}
        timeline = [dict(day=d, daily={"replacement": D(1)}) for d in days]
        rows = daily_table(report, timeline)[2]
        self.assertEqual([r[8] for r in rows], [4, 8, 12])
        report["date_evidence"][days[1]]["swap"]["income"] = None
        rows = daily_table(report, timeline)[2]
        self.assertEqual([r[8] for r in rows], [4, None, None])
        self.assertEqual(rows[-1][7], 4)
        for name in ("actual_dates", "date_evidence"):
            report[name]["2027-01-04"] = report[name].pop(days[-1])
        for group in report["swap_business"]["groups"].values():
            group["history"]["rows"][-1]["day"] = "2027-01-04"
        self.assertEqual(daily_table(report, timeline)[2][-1][8], 4)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "gap.png"
            write_income_gap(path, rows)
            self.assertTrue(path.read_bytes().startswith(b"\x89PNG"))
