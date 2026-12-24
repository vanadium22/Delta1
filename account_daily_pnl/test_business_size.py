from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from .business_size import desk_scales, futures_gross, option_scales, scale
from .desk_pnl import DESKS
from .position_reconciliation import AccountPosition
from .reporting import profit_views
from .strategy_pnl import DESK, summarize
from .supplemental import annual_desk_rows
from .test_strategy_pnl import make_report


class BusinessSizeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.day = "2026-12-18"

    def options(self, rows):
        folder = self.root / self.day
        folder.mkdir(exist_ok=True)
        path = folder / f"场外期权业务日报({self.day})_D1_linear_real.xlsx"
        book = Workbook()
        book.active.title = "风险监控"
        book.create_sheet("盈亏统计")
        sheet = book.create_sheet("场外期权合约信息")
        sheet.append(["合约明细"])
        sheet.append(["交易簿", "合约存续状态", "协议编号", "标的", "方向", "名义金额", "实际名义金额"])
        for row in rows:
            sheet.append([*row, 999999])
        book.save(path)
        book.close()
        return path

    def test_option_books_expired_duplicates_and_conflict(self):
        a, b = DESKS
        live = (b, "存续", "1", "ABC", "买", -101)
        rows = [(a, "到期", "0", "XYZ", "卖", 100000), live, live, (b, "存续", "2", "ABC", "卖", 100)]
        day = date.fromisoformat(self.day)
        self.assertEqual(option_scales(self.options(rows), day, DESKS), {a: 0, b: Decimal("100.5")})
        rows.extend([(a, "存续", "A", "XYZ", "买", 50), (*live[:-1], 500)])
        self.assertEqual(option_scales(self.options(rows), day, DESKS), {a: 25, b: None})

    def test_exact_report_date_and_missing_not_flat(self):
        self.options([(DESKS[1], "存续", "1", "A", "卖", 16)])
        with patch("account_daily_pnl.business_size.archive_path", return_value=self.root / "empty"), \
                patch("account_daily_pnl.business_size.source_path", return_value=self.root), \
                patch("account_daily_pnl.business_size.Settings"):
            self.assertEqual(desk_scales(self.root, self.day, local_only=False), dict(zip(DESKS, [None, 8])))
            self.assertEqual(desk_scales(self.root, "2026-12-17", local_only=False), dict.fromkeys(DESKS))
            self.assertEqual(desk_scales(self.root, self.day, local_only=True), dict.fromkeys(DESKS))

    def test_strategy_replaces_mirror_and_keeps_both_futures_directions(self):
        stock = (DESK, self.day, "600000.SH", "股票", "CNY", 1, 2, 0, 0)
        future = (DESK, self.day, "IC2612.CFE", "期货", "CNY", 1, 2, 0, 0)
        path = make_report(self.root, self.day, [stock, stock, future, stock],
                           confirmations=["DOB1", "DOB1", "DOB2", "CLB1"])
        book = load_workbook(path)
        sheet = book["合约信息"]
        col = sheet.max_column + 1
        for i, value in enumerate(["标的名义本金额", -100, -100, 200, 500], 2):
            sheet.cell(i, col, value)
        book.save(path)
        book.close()
        otc = Decimal(summarize(path, include_positions=True)["otc_gross"])
        futures = {"IC2612.CFE": AccountPosition(1, 2, 25, 50, 200, 0, 0)}
        self.assertEqual(scale(otc, futures_gross(futures)), Decimal("87.5"))
        self.assertIsNone(scale(otc, futures_gross(None)))

    def test_new_report_year_starts_even_when_valuation_is_prior_year(self):
        dates = {"2026-12-31": {"swap": "2026-12-30"}, "2027-01-04": {"swap": "2026-12-31"}}
        views = profit_views([], "2026-12-14", {"2026-12-30": 999, "2026-12-31": 7}, actual_dates=dates)
        self.assertEqual(views["annual"][0], "2027-01-04")
        self.assertEqual(views["annual"][1][-1]["cumulative"], 7)
        self.assertEqual(views["history"][1][-1]["cumulative"], 1006)
        rows = annual_desk_rows([dict(day="2026-12-31", cumulative=18, interest=3),
                                 dict(day="2027-01-04", cumulative=25, interest=4)])
        self.assertEqual(rows, [dict(day="2027-01-04", cumulative=7, interest=1)])
