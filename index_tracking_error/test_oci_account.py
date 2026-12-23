"""Synthetic end-of-day exports, no company network or mail service."""
from datetime import datetime
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import Workbook

from . import oci_account as account, oci_daily as daily


class AccountTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.book = dict(day="2026-12-23", cost=1000, positions={"600000.SH": 100})
        self.days = ["2026-12-23", "2026-12-24", "2026-12-25"]
        self.collect = partial(account.collect, root=self.root, cache=self.root/"snapshots",
                               intervals=(), settle=0)

    def export(self, day, quantity=100, price=11, pnl=100, *, cost=1000, stamped=None, total=None):
        folder = self.root/day
        folder.mkdir(exist_ok=True)
        wb = Workbook()
        sheet = wb.active
        sheet.title = "总表"
        sheet["I5"] = stamped or day
        sheet["E10"] = "当日盈亏"
        for i, (name, value) in enumerate(zip(("持仓盈亏", "红利", "出借分成", "净资金成本", "总计"),
                                              (pnl, 2, 3, 10, pnl-5 if total is None else total)), 11):
            sheet.cell(i, 4, name)
            sheet.cell(i, 5, value)
        sheet = wb.create_sheet("盈亏统计")
        for i, label in enumerate(("标的代码", "持仓", "持仓成本", "持仓市值", "当日盈亏", "当日费用", "收盘价"), 1):
            sheet.cell(6, i, label)
        sheet.append(["600000.SH", quantity, cost, quantity*price, pnl, 8, price])
        path = folder/f"OCI账户日报_{day}.xlsx"
        wb.save(path)
        return path

    def test_rebalance_and_gap(self):
        self.export(self.days[0])
        self.export(self.days[1], 200, 11, 0, cost=2100)
        self.export(self.days[2], 200, 11.11, 22, cost=2100)
        snapshots, warnings = self.collect(self.book, self.days)
        self.assertFalse(warnings)
        self.assertEqual(snapshots[self.days[0]]["total"], 95)
        rows = account.returns(self.days, snapshots, {}, daily.INDEX, 1000)
        self.assertEqual(rows[1]["portfolio"], 0)
        self.assertAlmostEqual(rows[-1]["equity"], 1111)
        self.assertIn("增仓 1", account.describe(snapshots[self.days[1]], snapshots[self.days[0]])[-1])
        del snapshots[self.days[1]]
        rows = account.returns(self.days, snapshots, {}, daily.INDEX, 1000)
        self.assertIsNone(rows[-1]["equity"])
        self.assertIsNone(rows[-1]["portfolio"])

    def test_reject_bad_date_quantity_summary_and_preserve_cache(self):
        day = self.days[0]
        path = self.export(day)
        original, _ = self.collect(self.book, [day])
        for kw in (dict(stamped=self.days[1]), dict(quantity=99), dict(total=100)):
            self.export(day, **kw)
            with self.assertRaises(ValueError):
                account.read_day(day, self.book, self.root, settle=0)
        path.write_bytes(b"incomplete")
        cached, warnings = self.collect(self.book, [day])
        self.assertEqual(original, cached)
        self.assertIn("同日已核验缓存", warnings[0])

    def test_late_and_missing(self):
        day = self.days[0]
        source = self.export(day)
        ready = account.parse(source.read_bytes(), day, self.book)
        with patch.object(account, "read_day", side_effect=[FileNotFoundError(), ready]) as reader:
            snapshots, warnings = self.collect(self.book, [day], intervals=(0,))
        self.assertEqual(reader.call_count, 2)
        self.assertFalse(warnings)
        self.assertIn(day, snapshots)
        snapshots, warnings = self.collect(self.book, self.days[:2])
        self.assertEqual(max(snapshots), day)
        self.assertIn("待补", warnings[-1])

    def test_monday_and_unavailable_ddb(self):
        for i, day in enumerate(self.days):
            self.export(day, 100 if not i else 200, 11, 100 if not i else 0)
        now = datetime(2026, 12, 28, 9, 10)
        config = daily.app.create_app(self.root/"test.sqlite3").config
        with patch.object(daily.app, "sync_ddb", side_effect=ValueError("offline")):
            book, dates, quotes = daily.download(self.book, now, config, collect=self.collect)
        self.assertEqual(dates[-1], self.days[-1])
        self.assertEqual(book["positions"]["600000.SH"], 200)
        mail = daily.report(book, dates, quotes, now, "me@example.com", self.root)["mail"]
        self.assertIn("账户经营", mail["html_body"])
        self.assertIn("+10.000%", mail["body"])
        self.assertIn("指数收盘待补", mail["body"])
        self.assertIn("历史年化跟踪误差 缺数据", mail["body"])
        self.assertEqual(mail["attachments"], [])
        quotes = [dict(asset="index", symbol=daily.INDEX, close=100, source="DDB test", day=d) for d in dates]
        quotes += [dict(asset="stock", symbol="600000.SH", close=11, source="DDB test", day=d) for d in dates]
        mail = daily.report(book, dates, quotes, now, "me@example.com", self.root)["mail"]
        self.assertEqual(len(mail["attachments"]), 2)
        self.assertIn("建仓收盘以来组合 +0.000%", mail["body"])
