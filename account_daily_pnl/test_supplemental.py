from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from .baseline import ACCOUNTS, BASE_DAY
from .daily_cache import resume, save
from .desk_pnl import DESKS, desk_tables
from .ledger import Ledger, report
from .sources import read_source, write_source
from .supplemental import BOOK_NAME, classifications, index_etf, publish_supplemental, strategy_account_table
from .test_account_daily_pnl import record


class SupplementalTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_cash_rows_go_to_2602_immediately_and_futures_keep_account_mapping(self):
        first, second = "2026-05-11", "2026-10-20"
        buy = {**record(first, "buy", "BUYER", 100, 10, fee=0), "tradeAccount": None}
        etf = record(first, "etf", "BUYER", 200, 2, code="510500.SH", account="5524")
        future = record(first, "future", "BUYER", 2, 5000, code="IM2612.CFE", account="5526")
        no_account = {**future, "id": "unassigned-future", "tradeAccount": None}
        bonus = {**record(second, "bonus", "BUYER", 40, 0, fee=0), "tradeAccount": None, "type": "BONUS"}
        baseline = {"day": BASE_DAY, "positions": []}
        archive = self.root / "flows" / f"{first}.xlsx"
        write_source(archive, "flow", first, [buy, etf, future, no_account])
        ledger, cached = resume(self.root, [first], baseline)
        self.assertEqual(ledger.positions, {("2602", "600000.SH"): (100, 0), ("2602", "510500.SH"): (200, 0),
                                            ("5526", "IM2612.CFE"): (2, 0)})
        self.assertEqual(len(cached["days"][first]["frame"]["book_issues"]), 3)
        save(self.root, cached)
        write_source(self.root / "flows" / f"{second}.xlsx", "flow", second, [bonus])
        ledger, _ = resume(self.root, [first, second], baseline)
        self.assertEqual(ledger.positions["2602", "600000.SH"], (140, 0))
        original = read_source(archive, "flow", first)
        self.assertIsNone(original[0]["tradeAccount"])
        self.assertEqual(original[1]["tradeAccount"], ACCOUNTS["5524"])

    def test_close_without_holdings_is_flagged_but_a_short_open_is_booked(self):
        day = "2026-12-01"
        baseline = {"day": BASE_DAY, "positions": []}
        short = record(day, "sale", "SELLER", 10, 8)
        short_open = Ledger(baseline).advance(day, "2026-11-30", [short])
        bad_close = Ledger(baseline).advance(day, "2026-11-30", [{**short, "openClose": "CLOSE"}])
        self.assertEqual(short_open.after["2602", "600000.SH"], (0, 10))
        self.assertFalse(short_open.current_issues)
        self.assertIn("平仓卖出量超过可用持仓", bad_close.current_issues["2602"][0])
        self.assertIn("2602", bad_close.persistent_issues)

    def test_2602_excludes_opening_lots_until_sold_and_indices_entirely(self):
        prev = "2025-12-31"
        first, second = "2026-12-01", "2026-12-02"
        stock, fund = "600000.SH", "510500.SH"
        baseline = {"day": BASE_DAY, "equity_candidates": {}, "positions": [
            {"account": "2602", "code": stock, "side": "long", "quantity": 100, "price": 10}]}
        ledger = Ledger(baseline)
        ledger.advance(prev, BASE_DAY, [record(prev, "prior", "BUYER", 20, 10)])
        initial = ledger.advance(first, prev, [
            record(first, "stock", "BUYER", 30, 11, fee=3), record(first, "fund", "BUYER", 100, 1, code=fund, fee=0)])
        end = ledger.advance(second, first, [record(second, "sale", "SELLER", 125, 13, flag="CLOSE", fee=5)])
        prices = {(day, code): (Decimal(value), "sample") for day, code, value in (
            (prev, stock, 10), (first, stock, 12), (second, stock, 14), (first, fund, 2), (second, fund, 3))}
        funding = {name: {} for name in ("opening", "equity", "movements", "confirmed_through", "weighted")}
        facts = {frame.date: {"rows": report(frame, ledger, baseline, prices, funding)[0]} for frame in (initial, end)}
        config = {"index_etf_classification": {fund: True}}
        _, _, results = strategy_account_table(self.root, facts, [first, second], first, config, True)
        self.assertEqual(results[0][1:4], (Decimal("27.00"), Decimal("27.00"), fund))
        self.assertEqual(results[1][1:3], (Decimal("54.80"), Decimal("81.80")))
        self.assertEqual(initial.legacy_before[stock], (120, 0))
        self.assertNotIn(stock, end.legacy_after)
        _, _, unknown = strategy_account_table(self.root, facts, [first, second], first, {}, True)
        self.assertIsNone(unknown[0][1])
        self.assertIn(fund, unknown[0][-1])
        self.assertTrue(index_etf("股票ETF", "000905.SH"))
        self.assertFalse(index_etf("策略LOF", "000905.SH"))
        self.assertFalse(index_etf("主动ETF", None))
        self.assertIsNone(index_etf("股票ETF", None))

    def test_wind_classification_reuses_only_confirmed_results(self):
        names = {"510500.SH": {"sec_name": "股票ETF", "fund_trackindexcode": "000905.SH"},
                 "159999.SZ": {"sec_name": "ETF", "fund_trackindexcode": None}}
        with patch("account_daily_pnl.supplemental.shutil.which", return_value="python"), patch(
            "account_daily_pnl.supplemental.WindProvider"
        ) as wind:
            wind.return_value.request.return_value = names
            self.assertEqual(classifications(self.root, set(names), {}, False), {"510500.SH": True})
            self.assertEqual(classifications(self.root, set(names), {}, True), {"510500.SH": True})
            wind.return_value.request.assert_called_once_with(
                "security_fields", codes=sorted(names), fields=["sec_name", "fund_trackindexcode"])

    def test_desk_dates_use_verified_amounts_across_weekend_and_reject_conflict(self):
        anchor, friday, monday = "2026-12-10", "2026-12-11", "2026-12-14"
        archive = self.root / "dated"
        for i, stamp in enumerate((anchor, friday, monday)):
            folder = archive / stamp
            folder.mkdir(parents=True)
            book = Workbook()
            sheet = book.active
            sheet.title = "累积盈亏统计"
            sheet["B3"] = date.fromisoformat(stamp)
            sheet.append(())
            sheet.append(("交易台", "当日收入", "利息总成本", "净利润"))
            sheet.append((DESKS[0], 100 + i, 10 + i, 90 + i))
            sheet.append((DESKS[1], 200 + i, 11 + i, 80 + i))
            daily = book.create_sheet("每日盈亏统计")
            daily.append(("日期", *DESKS))
            if i:
                daily.append((date.fromisoformat((anchor, friday)[i - 1]), 99 + i, 200 + i))
            daily.append((date.fromisoformat(stamp), 100 + i, 300 + i))
            path = folder / f"盈亏统计_{stamp}_linear_real.xlsx"
            book.save(path)
        with patch("account_daily_pnl.desk_pnl.Settings"), patch("account_daily_pnl.desk_pnl.archive_path", return_value=archive):
            def read():
                return [rows[0] for _, _, rows in desk_tables(self.root, [anchor, friday], friday, following=monday)]
            a, b = read()
            self.assertEqual((a[0], a[1], a[9]), (date.fromisoformat(friday), 101, friday))
            self.assertEqual((b[0], b[1], b[4], b[9]), (a[0], 202, 1, monday))
            daily["C2"] = 401
            book.save(path)
            self.assertIsNone(read()[1][1])
            self.assertIn("收益日待核", read()[1][8])
            daily["C2"] = daily["C3"] = 202
            book.save(path)
            self.assertIsNone(read()[1][1])
            book.close()

    def test_scheduled_desk_source_and_supplemental_workbook_keep_gaps_visible(self):
        anchor, first, missing, last = "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"
        archive = self.root / "archive"
        for day, values in ((anchor, (30, 20, 90)), (first, (12, 23, 99)), (last, (21, 36, 120))):
            folder = archive / day
            folder.mkdir(parents=True)
            book = Workbook()
            sheet = book.active
            sheet.title = "累积盈亏统计"
            sheet["B3"] = date.fromisoformat(day)
            sheet.append(())
            sheet.append(("交易台", "当日收入", "利息总成本", "净利润", "当日利息成本", "利息成本"))
            for desk in DESKS:
                sheet.append((desk, *values, 1000, 2000))
            daily_sheet = book.create_sheet("每日盈亏统计")
            daily_sheet.append(("日期", *DESKS))
            daily_sheet.append((date.fromisoformat(day), values[0], values[0]))
            book.save(folder / f"盈亏统计_{day}_linear_real.xlsx")
            book.close()
        calendar = [anchor, first, missing, last]
        with patch("account_daily_pnl.desk_pnl.Settings"), patch("account_daily_pnl.desk_pnl.archive_path", return_value=archive):
            tables = desk_tables(self.root, calendar, first)
            self.assertEqual([t[0] for t in tables], list(DESKS))
            rows = tables[0][2]
            self.assertEqual(rows[0][1:7], (12, 3, 3, 9, 9, 6))
            self.assertEqual(rows[1][1:6], (None,) * 5)
            self.assertEqual(rows[2][1:6], (21, None, 16, None, 30))
            state = {}
            charts = publish_supplemental(self.root, self.root, self.root, calendar, {}, {}, True, state)
            first_bytes = (self.root / BOOK_NAME).read_bytes()
            self.assertEqual(set(charts), {f"{desk}收益.png" for desk in DESKS})
            for chart in charts:
                self.assertEqual((self.root / chart).read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
            with patch("account_daily_pnl.desk_pnl.summary_rows", side_effect=AssertionError("cached")):
                self.assertEqual(publish_supplemental(self.root, self.root, self.root, calendar, {}, {}, True, state), charts)
            self.assertEqual((self.root / BOOK_NAME).read_bytes(), first_bytes)
            book = load_workbook(self.root / BOOK_NAME, read_only=True, data_only=True)
            try:
                self.assertEqual(book.sheetnames, ["2602每日收益", *DESKS])
                self.assertEqual(book[DESKS[1]]["F4"].value, 30)
            finally:
                book.close()
