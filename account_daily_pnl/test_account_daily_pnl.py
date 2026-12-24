import argparse
from collections import Counter
from contextlib import redirect_stdout
from datetime import date, datetime
from decimal import Decimal
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import load_workbook
import requests

from account_daily_pnl import __main__ as app
from account_daily_pnl.baseline import ACCOUNTS, BASE_DAY
from account_daily_pnl.index_enhancement import CHART_NAME as INDEX_CHART, REPORT_NAME as INDEX_REPORT
from account_daily_pnl.ledger import Ledger, report
from account_daily_pnl.prices import CACHE_COLUMNS, resolve
from account_daily_pnl.position_reconciliation import account_close, exchange_trade_cash
from account_daily_pnl.seed import INPUTS, install_seed, make_seed
from account_daily_pnl.series import SERIES_FILENAME, load_series
from account_daily_pnl.setup_daily import configure_credentials, register_with_tasks, task_definition
from account_daily_pnl.sources import archive_missing, bct_credential_path, login_values, read_source, write_book, write_source
from shared_data.io import atomic_json, sha256


def record(day, identifier, side, amount, price, *, code="600000.SH", account="2602", flag="OPEN", fee=1):
    balance = amount * price * (200 if code.endswith(".CFE") else 1)
    return {
        "id": identifier, "tradeId": identifier, "tradingDate": day, "dealDate": day, "dealTime": "10:00:00",
        "tradeAccount": ACCOUNTS[account], "instrumentId": code, "direction": side, "openClose": flag,
        "type": "TRADE", "dealAmount": amount, "dealPrice": price, "dealBalance": balance, "fee": fee,
        "dealBalanceWithFee": balance + fee * (1 if side == "BUYER" else -1), "currencyCode": "CNY",
    }


class FakeBct:
    marks = {"2025-12-30": (110, 12), "2025-12-31": (108, 12), "2026-01-05": (111, 9)}
    events = [record("2025-12-30", "buy", "BUYER", 2, 105),
              record("2026-01-05", "sell", "SELLER", 3, 112, flag="CLOSE")]
    downloads = Counter()

    def __init__(self, credentials):
        pass

    def connect(self):
        pass

    def flows(self, days):
        self.downloads.update(("flow", day) for day in days)
        return [item for item in self.events if item["tradingDate"] in days]

    def snapshot(self, day):
        self.downloads["snapshot", day] += 1
        mark, position = self.marks[day]
        return [{"tradingDate": day, "instrumentId": "600000.SH", "instrumentQuote": mark,
                 "currencyCode": "CNY", "netPosition": position}]


class DailyReportTests(unittest.TestCase):
    def setUp(self):
        scratch = os.environ.get("ACCOUNT_PNL_TEST_DIR")
        self.sandbox = TemporaryDirectory(dir=scratch)
        self.addCleanup(self.sandbox.cleanup)
        self.root = Path(self.sandbox.name) / "data"
        self.outputs = Path(self.sandbox.name) / "outputs"
        self.baseline = {"day": BASE_DAY, "positions": [
            {"account": "2602", "code": "600000.SH", "side": "long", "quantity": 10, "price": 100}],
            "equity_candidates": {}, "snapshot": {}}
        atomic_json(self.root / INPUTS[0], self.baseline)
        config = {"accounts": {"2602": {"opening_equity": 1000, "cash_flows_confirmed_through": "2026-01-05"}},
                  "cash_movements": [{"date": "2025-12-31", "account": "2602", "net_deposit": 10}]}
        atomic_json(self.root / "inputs/config.local.json", config)
        self.args = argparse.Namespace(seed=None, import_archive=None, date=None, config=None, bct_script=None,
                                       no_download=False, make_seed=None, prepare=False, only_day=False, no_wind=True,
                                       skip_strategy=True, strategy_source_dir=None)
        mock_swap = patch("account_daily_pnl.swap_report.check_swap",
                          return_value={"date": None, "path": None, "notes": []})
        mock_swap.start()
        self.addCleanup(mock_swap.stop)
        FakeBct.downloads.clear()

    def summary(self, day):
        path = self.outputs / f"场内账户_{day}.xlsx"
        data = load_workbook(path, read_only=True, data_only=True)
        try:
            header, *rows = data["账户统计"].values
            return {r[1]: dict(zip(header, r)) for r in rows}
        finally:
            data.close()

    def test_full_run_generates_strategy_workbook_and_chart_after_account_series(self):
        from account_daily_pnl.business_charts import write_strategy_chart
        from account_daily_pnl.index_enhancement import HISTORY_CHART_NAME as INDEX_HISTORY
        from account_daily_pnl.strategy_pnl import DESK, ETF, FUTURES, INDEX_ETF, STOCK
        from account_daily_pnl.strategy_reconciliation import BOOK_NAME, CHART_NAME, HISTORY_CHART_NAME
        from account_daily_pnl.test_strategy_pnl import make_report

        self.args.skip_strategy = False
        self.args.chart_start = "2025-12-30"
        self.args.strategy_source_dir = self.root / "strategy-source"
        for stamp, futures, stock, etf in ((BASE_DAY, 40, 100, 200), ("2025-12-30", 15, 165, 234)):
            make_report(self.args.strategy_source_dir, stamp, [
                (DESK, BASE_DAY, "IF2512.CFE", "股指期货", "CNY", futures, 0, 5, 0),
                (DESK, BASE_DAY, "600000.SH", "个股", "CNY", stock, 0, 0, 0),
                (DESK, BASE_DAY, "510300.SH", "沪深300ETF", "CNY", etf, 0, 0, 0),
            ])
        with (patch("account_daily_pnl.sources.BctClient", FakeBct),
              patch("account_daily_pnl.business_charts.write_strategy_chart", wraps=write_strategy_chart) as render):
            self.assertEqual(app.run(self.args, self.root, self.outputs, datetime(2026, 1, 1)), 0)
        self.assertEqual(render.call_count, 2)
        for call, scope, filename in zip(render.call_args_list, ("annual", "history"), (CHART_NAME, HISTORY_CHART_NAME)):
            self.assertEqual(call.args, (self.outputs / filename, [
                {"day": "2025-12-30", "daily": 99, "cumulative": 99, "difference": 25, "cumulative_difference": 25, "size": None},
            ]))
            self.assertEqual(call.kwargs["scope"], scope)
        self.assertTrue((self.outputs / SERIES_FILENAME).is_file())
        self.assertEqual((self.outputs / CHART_NAME).read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        book = load_workbook(self.outputs / BOOK_NAME, read_only=True, data_only=True)
        try:
            metrics = {row[0]: row[1:] for row in book["收益汇总"].iter_rows(min_row=2, max_col=3, values_only=True)}
            self.assertEqual(metrics["Excel股指期货"], (-25, -25))
            self.assertEqual(metrics["5526实盘净盈亏"], (0, 0))
            self.assertEqual(metrics["股指差额（5526 − Excel）"], (25, 25))
            self.assertEqual(metrics["替换后合计"], (99, 99))
            categories = [row[1] for row in list(book["合约起始日"].values)[1:]]
            self.assertCountEqual(categories, (FUTURES, STOCK, ETF, INDEX_ETF))
        finally:
            book.close()

        result = self.root / "workbench-result.json"
        args = ["--data", str(self.root), "--output", str(self.outputs), "--scheduled", "--no-wind",
                "--chart-start", "2025-12-30", "--strategy-source-dir", str(self.args.strategy_source_dir),
                "--wa-output", str(result)]
        days = ["2025-12-30", "2025-12-31", "2026-01-05"]
        log = StringIO()
        with (patch.object(app, "trading_days", return_value=(days, days[-1])),
              patch("account_daily_pnl.setup_daily.configure_credentials", return_value=FakeBct(None)),
              redirect_stdout(log)):
            self.assertEqual(app.main(args), 0)
        manifest = app.read_json(result)
        mail = manifest["mail"]
        self.assertEqual(mail["subject"], "业务收益分拆 汇总-2025-12-30")
        self.assertEqual(len(mail["attachments"]), 3)
        image = manifest["mail"]["attachments"][1]
        self.assertEqual(image["content_id"], "strategy-pnl@daily")
        self.assertTrue(image["also_attach"])
        self.assertEqual(image["sha256"], sha256(self.outputs / CHART_NAME))
        index_image = mail["attachments"][2]
        self.assertEqual(index_image["content_id"], "index-enhancement@daily")
        self.assertEqual(index_image["sha256"], sha256(self.outputs / INDEX_CHART))
        for name in (HISTORY_CHART_NAME, INDEX_HISTORY):
            self.assertTrue((self.outputs / name).is_file())
        self.assertIn("5524 敞口", mail["html_body"])
        self.assertLess(mail["html_body"].index("cid:strategy-pnl"), mail["html_body"].index("cid:index-enhancement"))
        self.assertIn("账户收益截至 2025-12-31，策略台对账截至 2025-12-30", log.getvalue())
        self.assertEqual(load_series(self.outputs / SERIES_FILENAME)["through"], "2025-12-31")
        book = load_workbook(self.outputs / BOOK_NAME, read_only=True, data_only=True)
        try:
            self.assertEqual(book["收益汇总"]["A1"].value, "项目 · 2025-12-30")
            dates = [row[0].date().isoformat() for row in list(book["每日PnL"].values)[1:]]
            self.assertEqual(dates, ["2025-12-30"])
            notes = [row[1] for row in list(book["数据检查"].values)[1:]]
            self.assertTrue(any("账户截止 2025-12-31，对账使用 2025-12-30" in note for note in notes))
        finally:
            book.close()

        (self.args.strategy_source_dir / f"D1策略台日报_{BASE_DAY}.xlsx").unlink()
        with patch("account_daily_pnl.sources.BctClient", FakeBct):
            self.assertEqual(app.run(self.args, self.root, self.outputs, datetime(2026, 1, 6)), 0)
        book = load_workbook(self.outputs / BOOK_NAME, read_only=True, data_only=True)
        try:
            metrics = {row[0]: row[1:] for row in book["收益汇总"].iter_rows(min_row=2, max_col=3, values_only=True)}
            self.assertEqual(metrics["Excel股指期货"], (None, None))
            self.assertEqual(metrics["5526实盘净盈亏"], (0, 0))
        finally:
            book.close()

        (self.args.strategy_source_dir / "D1策略台日报_2025-12-30.xlsx").unlink()
        previous = [sha256(self.outputs / name) for name in (BOOK_NAME, CHART_NAME)]
        with patch("account_daily_pnl.sources.BctClient", FakeBct):
            self.assertEqual(app.run(self.args, self.root, self.outputs, datetime(2026, 1, 6)), 2)
        self.assertEqual([sha256(self.outputs / name) for name in (BOOK_NAME, CHART_NAME)], previous)

    def write_index_mail_fixture(self):
        atomic_json(self.outputs / INDEX_REPORT, {"valuation_date": "2026-11-19"})
        (self.outputs / INDEX_CHART).write_bytes(b"index image bytes")

    def test_mail_manifest_freezes_all_attachments_and_deduplicates(self):
        from account_daily_pnl.daily_mail import create_manifest
        from account_daily_pnl.strategy_reconciliation import BOOK_NAME, CHART_NAME

        write_book(self.outputs / BOOK_NAME, [("收益汇总", ("项目 · 2026-11-18", "当日", "年内"),
                                                [("合计", 12, 20)])])
        (self.outputs / CHART_NAME).write_bytes(b"test image bytes")
        self.write_index_mail_fixture()
        first = create_manifest(self.outputs)
        self.assertEqual(first["mail"]["to"], ["meiyifan@swhysc.com"])
        self.assertEqual(first["mail"]["subject"], "业务收益分拆 汇总-2026-11-19")
        self.assertEqual(len(first["mail"]["attachments"]), 3)
        self.assertEqual(first["mail"]["attachments"][1]["also_attach"], True)
        self.assertEqual(first, create_manifest(self.outputs))
        first_index = first["mail"]["attachments"][2]
        (self.outputs / INDEX_CHART).write_bytes(b"revised index image bytes")
        revised = create_manifest(self.outputs)
        self.assertNotEqual(first["delivery_key"], revised["delivery_key"])
        self.assertEqual(sha256(first_index["path"]), first_index["sha256"])
        frozen = Path(first["mail"]["attachments"][0]["path"])
        write_book(self.outputs / BOOK_NAME, [("收益汇总", ("项目 · 2026-11-18", "当日", "年内"),
                                                [("合计", 15, 20)])])
        second = create_manifest(self.outputs)
        self.assertNotEqual(first["delivery_key"], second["delivery_key"])
        self.assertEqual(sha256(frozen), first["mail"]["attachments"][0]["sha256"])

    def test_mail_includes_supplement_for_december_report(self):
        from account_daily_pnl.daily_mail import create_manifest
        from account_daily_pnl.strategy_reconciliation import BOOK_NAME, CHART_NAME
        from account_daily_pnl.supplemental import BOOK_NAME as SUPPLEMENTAL_BOOK
        from account_daily_pnl.swap_business import CHARTS

        write_book(self.outputs / BOOK_NAME, [("收益汇总", ("项目 · 2026-11-30", "当日"), [("合计", 12)])])
        (self.outputs / CHART_NAME).write_bytes(b"test image bytes")
        self.write_index_mail_fixture()
        write_book(self.outputs / SUPPLEMENTAL_BOOK, [("2602每日收益", ("交易日", "日净收益"), [])])
        old = create_manifest(self.outputs)
        self.assertEqual(len(old["mail"]["attachments"]), 3)
        atomic_json(self.outputs / INDEX_REPORT, {"valuation_date": "2026-11-30", "requested_date": "2026-12-14"})
        new = create_manifest(self.outputs)
        self.assertEqual(len(new["mail"]["attachments"]), 4)
        supplemental = new["mail"]["attachments"][-1]
        self.assertEqual(Path(supplemental["path"]).name, SUPPLEMENTAL_BOOK)
        self.assertEqual(supplemental["sha256"], sha256(self.outputs / SUPPLEMENTAL_BOOK))
        self.assertEqual(create_manifest(self.outputs), new)
        names = [*(name for views in CHARTS.values() for name in views.values()),
                 "境内指数互换台收益.png", "境内期权对冲台收益.png"]
        for name in names:
            (self.outputs / name).write_bytes(name.encode())
        atomic_json(self.outputs / INDEX_REPORT, {"valuation_date": "2026-11-30", "requested_date": "2026-12-14",
                                                  "additional_charts": {name: sha256(self.outputs / name) for name in names}})
        report = create_manifest(self.outputs)
        self.assertEqual(len(report["mail"]["attachments"]), 8)
        history_names = {views["history"] for views in CHARTS.values()}
        self.assertCountEqual([Path(x["path"]).name for x in report["mail"]["attachments"][4:]],
                              set(names) - history_names)
        self.assertEqual(create_manifest(self.outputs), report)
        (self.outputs / next(iter(history_names))).write_bytes(b"modified local-only image")
        self.assertEqual(create_manifest(self.outputs), report)
        (self.outputs / next(name for name in names if name not in history_names)).write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "报表发生变化"):
            create_manifest(self.outputs)

    def test_full_workbench_uses_t_minus_two_and_freezes_one_complete_report(self):
        from openpyxl import Workbook
        from account_daily_pnl.desk_pnl import DESKS
        from account_daily_pnl.index_positions import INDEX_QUOTE_FIELDS, MARKET, POSITION_FIELDS
        from account_daily_pnl.strategy_pnl import DESK
        from account_daily_pnl.swap_business import CHARTS
        from account_daily_pnl.test_index_enhancement import row
        from account_daily_pnl.test_strategy_pnl import make_report
        from account_daily_pnl.test_swap_report import make_swap
        from account_daily_pnl.swap_report import VALUATION_COLUMNS

        prior, earlier, day, target = "2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16"
        strategy = self.root / "strategy-source"
        pnl_archive = self.root / "desk-source"
        atomic_json(self.root / "inputs/config.local.json", {"chart_start": "2026-12-01"})
        swaps = {}
        swap_columns = (*VALUATION_COLUMNS, *POSITION_FIELDS, *INDEX_QUOTE_FIELDS, "源合同备注", "源日期")
        for stamp, value in ((prior, 6), (earlier, 10), (day, 28)):
            hedge = [record(day, "hedge", "SELLER", 3, 100, code="600001.SH")] if stamp == day else []
            write_source(self.root / "flows" / f"{stamp}.xlsx", "flow", stamp, hedge)
            write_source(self.root / "snapshots" / f"{stamp}.xlsx", "snapshot", stamp, [
                {"tradingDate": stamp, "instrumentId": "600000.SH", "currencyCode": "CNY",
                 "instrumentQuote": 100 + value, "netPosition": 10},
                {"tradingDate": stamp, "instrumentId": "600001.SH", "currencyCode": "CNY",
                 "instrumentQuote": 98, "netPosition": -3 if stamp == day else 0},
            ])
            quote = {"行情获取日期": stamp, "标的乘数": 1}
            swaps[stamp] = make_swap(self.root / "swap-source", stamp, columns=swap_columns, rows=[
                {**row("A", "510300.SH", "多头", "收取", name="指数ETF", values=(value, 2, -1, 5)),
                 **quote, "源合同备注": "源明细001", "源日期": datetime(2026, 12, 10, 9, 30)},
                {**row("B", "600001.SH", "多头", "支付", values=(0, 0, value, -2)), **quote},
                {**row("C", "000852.SH", "空头", "支付", values=(value, 1, 2, 3)),
                 **quote, "标的估值价格": 6000, MARKET: 61500},
                {**row("D", "000905.SH", "多头", "收取", desk="量化策略交易台1", values=(0, 0, value / 2, 0)),
                 **quote, "标的估值价格": 1200, MARKET: 12500},
                {**row("F", "IH2612.CFE", "多头", "收取", desk="量化策略交易台1", values=(0, 0, value * 100, 0)),
                 **quote, "标的乘数": 300, MARKET: 2000000}])
            source = load_workbook(swaps[stamp])
            source.active["B31"], source.active["C31"] = "当日累计总盈亏：", value
            if stamp == earlier:
                risk = source.create_sheet("风险盈亏统计")
                risk["A5"] = "test"
                risk.append(["标的代码", "当日盈亏", "当日场内盈亏", "当日资产收益", "当日利率收益",
                             "当日预付金返息", "当日借贷合约利息", "合约Delta敞口", "场内Delta敞口"])
                risk.append(["600003.SH", 7, 0, 0, 0, 0, 7, 0, 0])
            source.save(swaps[stamp])
            source.close()
            folder = pnl_archive / stamp
            folder.mkdir(parents=True)
            book = Workbook()
            book.active.title = "累积盈亏统计"
            book.active["B3"] = date.fromisoformat(stamp)
            book.active.append(())
            book.active.append(("交易台", "当日收入", "利息总成本", "净利润"))
            for desk in DESKS:
                book.active.append((desk, value, 2, value - 2))
            book.active.append(("境内权益互换台", value * 5, 4, value * 3))
            book.active.append(("互换日报", value))
            book.active.append(("策略合约", value * 2))
            daily_sheet = book.create_sheet("每日盈亏统计")
            daily_sheet.append(("日期", *DESKS))
            daily_sheet.append((date.fromisoformat(stamp), value, value))
            book.save(folder / f"盈亏统计_{stamp}_linear_real.xlsx")
            book.close()
        for stamp in (BASE_DAY, prior, earlier, day):
            path = make_report(strategy, stamp, [(DESK, BASE_DAY, "600001.SH", "股票", "CNY", 1, 2, 3, 4)])
            source = load_workbook(path)
            source.active["C12"], source.active["D12"] = "总计", {BASE_DAY: 0, prior: 12, earlier: 20, day: 56}[stamp]
            source.save(path)
            source.close()
        result = self.root / "wa-result.json"
        args = ["--data", str(self.root), "--output", str(self.outputs), "--scheduled", "--no-download",
                "--no-wind", "--strategy-source-dir", str(strategy), "--wa-output", str(result)]
        swap = {"requested_date": day, "date": day, "path": str(swaps[day]), "sha256": sha256(swaps[day]), "notes": []}
        with (patch.object(app, "trading_days", return_value=([prior, earlier, day, target], target)),
              patch("account_daily_pnl.swap_report.check_swap", return_value=swap),
              patch("account_daily_pnl.index_enhancement.check_swap_history", return_value=(swaps, [])),
              patch("account_daily_pnl.desk_pnl.Settings"),
              patch("account_daily_pnl.desk_pnl.archive_path", return_value=pnl_archive)):
            self.assertEqual(app.main(args), 0)
            first_checksum = sha256(self.outputs / "补充业务收益.xlsx")
            first_mail = app.read_json(result)
            from account_daily_pnl.resend import latest_report
            pointer, frozen = latest_report(self.outputs)
            current, visible = latest_report(self.outputs, current=True)
            self.assertEqual(visible, frozen)
            self.assertEqual(len(current["local"]), 10)
            figure = self.outputs / "指数增强收益.png"
            original = figure.read_bytes()
            figure.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "不一致"):
                latest_report(self.outputs, current=True)
            figure.write_bytes(original)
            self.assertEqual(pointer["day"], day)
            self.assertEqual(frozen, first_mail["mail"])
            with patch("account_daily_pnl.contract_audit.load_workbook", side_effect=AssertionError("应复用原表缓存")):
                self.assertEqual(app.main(args), 0)
            self.assertEqual(first_checksum, sha256(self.outputs / "补充业务收益.xlsx"))
            self.assertEqual(first_mail, app.read_json(result))
            self.assertEqual(latest_report(self.outputs)[0], pointer)
            # A local OTC gap must not replace the last complete archive or suppress healthy results.
            original_swap = swaps[earlier].read_bytes()
            damaged = load_workbook(swaps[earlier])
            sheet = damaged["存续合约估值"]
            from account_daily_pnl.swap_report import EARNINGS_COLUMNS
            column = [cell.value for cell in sheet[2]].index(EARNINGS_COLUMNS[0]) + 1
            sheet.cell(3, column).value = None
            damaged.save(swaps[earlier])
            damaged.close()
            self.assertEqual(app.main(args), 0)
            partial = app.read_json(result)
            self.assertIn("部分数据待核", partial["mail"]["subject"])
            self.assertIn("A / 510300.SH", partial["mail"]["html_body"])
            self.assertEqual(len(partial["mail"]["attachments"]), 9)
            audit = load_workbook(self.outputs / "补充业务收益.xlsx", read_only=True, data_only=True)
            try:
                latest = {r[1]: r for r in audit["业务归属日汇总"].values
                          if hasattr(r[0], "date") and r[0].date().isoformat() == day}
                self.assertIsNone(latest["融券收益"][4])
                self.assertIn("A / 510300.SH", latest["融券收益"][7])
                self.assertIsNotNone(latest["多头业务收益"][4])
            finally:
                audit.close()
            self.assertEqual(latest_report(self.outputs)[0], pointer)
            self.assertEqual(latest_report(self.outputs, current=True)[1], partial["mail"])
            swaps[earlier].write_bytes(original_swap)
            self.assertEqual(app.main(args), 0)
            self.assertEqual(app.read_json(result), first_mail)
            # A manual rebuild of the same date must supersede the frozen workbench report.
            manual = [*args[:-2], "--date", day]
            desk_path = pnl_archive / day / f"盈亏统计_{day}_linear_real.xlsx"
            original_desk = desk_path.read_bytes()
            revised = load_workbook(desk_path)
            revised["累积盈亏统计"]["B6"] = 75
            revised["每日盈亏统计"]["B2"] = 75
            revised.save(desk_path)
            revised.close()
            self.assertEqual(app.main(manual), 0)
            updated, mail = latest_report(self.outputs, current=True)
            self.assertNotEqual(current["key"], updated["key"])
            sheet = next(a for a in mail["attachments"] if a["path"].endswith("补充业务收益.xlsx"))
            self.assertEqual(sheet["sha256"], sha256(self.outputs / "补充业务收益.xlsx"))
            self.assertNotEqual(sheet["sha256"], first_checksum)
            revised = load_workbook(desk_path)
            revised["累积盈亏统计"]["B9"] = -75
            revised.save(desk_path)
            revised.close()
            self.assertEqual(app.main(manual), 0)
            pointer, different = latest_report(self.outputs, current=True)
            self.assertEqual(pointer["day"], day)
            self.assertIn("cid:income-gap@daily", different["html_body"])
            self.assertNotIn("<table", different["html_body"])
            check_book = load_workbook(self.outputs / "策略台PnL对账.xlsx", read_only=True, data_only=True)
            daily_rows = list(check_book["每日PnL"].values)[1:]
            self.assertEqual(list(check_book["历史累计"].values)[-1][9], sum(r[9] for r in daily_rows))
            checks = list(check_book["逐日收益核对"].values)
            check_book.close()
            self.assertEqual(checks[-1][1:4], (earlier, day, 85))
            self.assertEqual(checks[-2][1], prior)
            self.assertEqual(checks[-1][15], 7)
            audit = load_workbook(self.outputs / "补充业务收益.xlsx", read_only=True, data_only=True)
            try:
                self.assertIn("合约纳入核查", audit.sheetnames)
                self.assertIn("场内外配对核查", audit.sheetnames)
                self.assertEqual([r[9] for r in audit["融券合约计算"].values if r[2] == "借贷合约利息"], [7])
            finally:
                audit.close()
            self.assertNotIn("暂缓发送", different["subject"])
            for swap_day, strategy_day, swap_pnl, strategy_pnl in (
                    (earlier, day, 10, 56), (day, earlier, 28, 20), (earlier, earlier, 10, 20)):
                desk_path.write_bytes(original_desk)
                revised = load_workbook(desk_path)
                revised["累积盈亏统计"]["B9"] = swap_pnl
                revised["累积盈亏统计"]["B10"] = strategy_pnl
                revised.save(desk_path)
                revised.close()
                self.assertEqual(app.main([*manual, "--chart-start", day]), 0)
                mapped = app.read_json(self.outputs / INDEX_REPORT)
                self.assertEqual(mapped["actual_dates"][day], {"swap": swap_day, "strategy": strategy_day})
                self.assertEqual(mapped["reporting"]["exposure"]["latest"], day)
                self.assertEqual(mapped["reporting"]["exposure"]["rows"][-1]["actual_day"], swap_day)
                self.assertEqual(mapped["account"]["through"], max(swap_day, strategy_day))
                pointer, sent = latest_report(self.outputs, current=True)
                self.assertEqual(pointer["day"], day)
                self.assertIn(f"5526 实际日 {strategy_day}", sent["html_body"])
                self.assertIn(f"5524 实际日 {swap_day}", sent["html_body"])
                check = load_workbook(self.outputs / "策略台PnL对账.xlsx", read_only=True, data_only=True)
                try:
                    row = list(check["每日PnL"].values)[-1]
                    self.assertEqual((row[0].date().isoformat(), row[-1]), (day, strategy_day))
                    amounts = {r[1]: r[2] for r in check["四业务核对"].values}
                    self.assertEqual(amounts["对应两报合计"], swap_pnl + strategy_pnl)
                    self.assertEqual(amounts["四业务减对应两报"], amounts["四业务减组内互换及策略"])
                finally:
                    check.close()
                check = load_workbook(self.outputs / "补充业务收益.xlsx", read_only=True, data_only=True)
                try:
                    last = list(check["指增收益日汇总"].values)[-1]
                    self.assertEqual((last[0].date().isoformat(), last[-1]), (day, swap_day))
                    self.assertEqual(last[4], 406 if swap_day == earlier else 1827)
                finally:
                    check.close()
            desk_path.write_bytes(original_desk)
            self.assertEqual(app.main(manual), 0)
            pointer, _ = latest_report(self.outputs)
            with patch("account_daily_pnl.swap_report.check_swap", return_value={"date": None, "notes": []}), \
                    patch("account_daily_pnl.index_enhancement.check_swap_history", return_value=({earlier: swaps[earlier]}, [])):
                self.assertEqual(app.main([*args[:-1], str(self.root / "missing.json")]), 0)
                notice = app.read_json(self.root / "missing.json")["mail"]
                self.assertIn(f"收益互换日报({prior})-D1.xlsx", notice["body"])
                self.assertEqual(notice["attachments"], [])
                with self.assertRaisesRegex(ValueError, "阻止重发旧邮件"):
                    latest_report(self.outputs, current=True)
                self.assertEqual(figure.read_bytes(), original)
                self.assertEqual(latest_report(self.outputs)[0], pointer)
        info = app.read_json(self.outputs / INDEX_REPORT)
        check = load_workbook(self.outputs / "策略台PnL对账.xlsx", read_only=True, data_only=True)
        try:
            values = {r[1]: r[2] for r in check["四业务核对"].values}
            self.assertEqual(values["指增"], 1827)
            self.assertEqual(values["四业务合计"], 1827 + 18 + 23 + values["策略台"])
            self.assertEqual(values["四业务减对应两报"], values["四业务合计"] - 84)
            self.assertEqual(values["组内扣两台后收入"], 84)
            self.assertEqual(values["pnl1 组内净利润变动"], 54)
        finally:
            check.close()
        series = info["swap_business"]["groups"]["lending"]["history"]
        self.assertEqual(series["latest"], day)
        self.assertEqual([x["daily"] for x in series["rows"]], ["11", "18"])
        client = info["swap_business"]["groups"]["client_position"]["history"]["rows"]
        self.assertEqual([Decimal(x["daily"]) if x["daily"] else None for x in client], [4, 23])
        from account_daily_pnl.supplemental import BOOK_NAME as SUPPLEMENTAL
        with (self.outputs / SUPPLEMENTAL).open("rb") as stream:
            book = load_workbook(stream, read_only=True, data_only=True)
            try:
                check = next(r for r in book["业务归属日汇总"].values
                             if r[1] == "多头业务收益" and r[0].date().isoformat() == day)
                self.assertEqual((check[1], check[2], check[3], check[4], check[10]), ("多头业务收益", 18, 5, 23, 23))
                self.assertEqual(list(book["2602逐笔归属"].values)[1][2:9],
                                 ("hedge", "10:00:00", "TRADE", "多头业务收益", -3, 100, 299))
                for business, expected in (("指增", 1827), ("融券", 18), ("多头业务", 23)):
                    raw = book[f"{business}合约原表"]
                    calc = book[f"{business}合约计算"]
                    head, *rows = list(calc.values)
                    self.assertEqual(len(head), 22)
                    self.assertEqual(sum(r[9] for r in rows if r[0].date().isoformat() == day and r[9] is not None), expected)
                    self.assertEqual({r[0].date().isoformat() for r in rows}, {day})
                    self.assertEqual(head[3:10], ("合约编号", "标的代码", "标的名称", "我方资产方向", "我方利率方向",
                                                 "标的名义数量", "当日收益（元）"))
                    raw_header, *original_rows = list(raw.values)
                    self.assertEqual(raw_header[7:-1], swap_columns)
                    self.assertEqual({(r[0].date().isoformat(), r[6]) for r in original_rows}, {(day, "当日估值")})
                row_a = list(book["融券合约原表"].values)[1]
                self.assertEqual(row_a[5], 3)
                self.assertEqual(row_a[-3:-1], ("源明细001", datetime(2026, 12, 10, 9, 30)))
                _, index_client, index_hedge, *_ = list(book["指增合约计算"].values)
                self.assertEqual((index_client[3], index_client[9], index_client[16:18]), ("C", 18, (5, 5)))
                self.assertEqual((index_hedge[3], index_hedge[9]), ("D", 9))
                raw_header, *raw_rows = list(book["指增合约原表"].values)
                self.assertEqual({r[raw_header.index("合约编号")] for r in raw_rows}, {"C", "D", "F"})
                _, *profit = list(book["指增收益日汇总"].values)
                self.assertEqual([(r[0].date().isoformat(), r[4]) for r in profit],
                                 [(earlier, 406), (day, 1827)])
                self.assertEqual({r[0].date().isoformat() for r in list(book["业务敞口明细"].values)[1:]}, {day})
                exposure = list(book["指数敞口日汇总"].values)[1:]
                self.assertEqual({r[0].date().isoformat() for r in exposure}, {earlier, day})
                self.assertEqual({r[1] for r in exposure}, {"000016.SH", "000852.SH", "000905.SH"})
                self.assertEqual({r[3] for r in exposure}, {"指数本身", "场外股指期货", "场内5524", "合计"})
                net_rows = [r for r in exposure if r[0].date().isoformat() == day and r[3:5] == ("合计", "净额")]
                self.assertEqual([r[9:12] for r in net_rows], [(None, 2000000, 1800), (-60000, -61500, 18), (12000, 12500, 9)])
                chart = next(r for r in info["reporting"]["exposure"]["rows"] if r["day"] == day)
                self.assertIsNone(chart["index_mark"])
                self.assertEqual(Decimal(chart["net"]), sum(r[10] for r in net_rows))
            finally:
                book.close()
        expected = {name for views in CHARTS.values() for name in views.values()} | {f"{desk}收益.png" for desk in DESKS}
        expected.add("四业务收益差额.png")
        self.assertEqual(set(info["additional_charts"]), expected)
        manifest = app.read_json(result)["mail"]
        images = [a for a in manifest["attachments"] if a["path"].endswith(".png")]
        self.assertEqual(len(images), 7)
        self.assertEqual(len({a["content_id"] for a in images}), 7)
        for a in images:
            self.assertEqual(manifest["html_body"].count(f'cid:{a["content_id"]}"'), 1)
            self.assertTrue(a["also_attach"])
        sent = {Path(a["path"]).name for a in images}
        self.assertTrue({views["annual"] for views in CHARTS.values()} <= sent)
        self.assertTrue({f"{desk}收益.png" for desk in DESKS} <= sent)
        local_only = {views["history"] for views in CHARTS.values()} | info["account_charts"].keys()
        self.assertFalse(sent & local_only)
        for name in expected | local_only:
            self.assertEqual((self.outputs / name).read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

    def test_workbench_output_is_published_only_after_successful_full_run(self):
        from account_daily_pnl.strategy_reconciliation import BOOK_NAME, CHART_NAME

        write_book(self.outputs / BOOK_NAME, [("收益汇总", ("项目 · 2026-11-18", "当日"), [("合计", 12)])])
        (self.outputs / CHART_NAME).write_bytes(b"test image bytes")
        self.write_index_mail_fixture()
        output = self.root / "workbench-result.json"
        args = ["--data", str(self.root), "--output", str(self.outputs), "--scheduled", "--wa-output", str(output)]
        with patch.object(app, "run", return_value=2):
            self.assertEqual(app.main(args), 2)
        self.assertFalse(output.exists())
        with patch.object(app, "run", return_value=0):
            self.assertEqual(app.main(args), 0)
        manifest = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(manifest["mail"]["to"], ["meiyifan@swhysc.com"])
        log = StringIO()
        with patch.object(app, "run", return_value=0), redirect_stdout(log):
            self.assertEqual(app.main(args[:-2]), 0)
        self.assertIn("工作台未请求邮件结果", log.getvalue())
        self.assertIn("setup-daily.cmd --register-only", log.getvalue())

    def test_restart_backfills_skipped_trading_days(self):
        with (patch("account_daily_pnl.sources.BctClient", FakeBct),
              patch("account_daily_pnl.daily_cache.read_source", wraps=read_source) as load_flow):
            app.run(self.args, self.root, self.outputs, datetime(2026, 1, 1))
            app.run(self.args, self.root, self.outputs, datetime(2026, 1, 7))
            digest = sha256(self.outputs / "场内账户_2026-01-05.xlsx")
            app.run(self.args, self.root, self.outputs, datetime(2026, 1, 7))
        days = ["2025-12-30", "2025-12-31", "2026-01-05"]
        self.assertEqual([call.args[2] for call in load_flow.call_args_list], days)
        for day, count in zip(days, (3, 2, 2)):
            self.assertEqual(FakeBct.downloads["flow", day], count)
            self.assertEqual(FakeBct.downloads["snapshot", day], 1)
        self.assertEqual(len(FakeBct.downloads), 6)
        self.assertEqual(read_source(self.root / "flows/2025-12-31.xlsx", "flow", "2025-12-31"), [])
        self.assertEqual([self.summary(day)["2602"]["单日盈亏"] for day in days], [109, -24, 38])
        self.assertEqual(self.summary(days[-1])["2602"]["总权益"], 1133)
        latest = self.summary(days[-1])["2602"]
        self.assertEqual(latest["基准以来累计净盈亏"], 123)
        self.assertEqual(latest["今年累计净盈亏"], 38)
        self.assertEqual(latest["当日手续费"], 1)
        self.assertEqual(latest["成交估值费前盈亏"], 39)
        self.assertAlmostEqual(latest["今年累计收益率"], 38 / 1095)
        self.assertIsNone(latest["基准以来累计收益率"])
        self.assertIsNone(self.summary(days[-1])["5524"]["总权益"])
        self.assertEqual(sha256(self.outputs / "场内账户_2026-01-05.xlsx"), digest)
        for name in ("历史至今_账户收益.png", "2026年_账户收益.png"):
            self.assertEqual((self.outputs / name).read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        series = load_series(self.outputs / SERIES_FILENAME, required_through=days[-1])
        self.assertEqual(len(series["rows"]), 12)
        row = next(item for item in series["rows"] if
                   (item["trading_date"], item["account_id"]) == (days[-1], "2602"))
        self.assertEqual((row["net_pnl"], row["fee"], row["closing_equity"]), ("38.00", "1.00", "1133.00"))
        self.assertIsNone(row["since_baseline_return"])
        self.assertEqual(series["rows"][-1]["account_id"], "total")
        with self.assertRaises(ValueError):
            load_series(self.outputs / SERIES_FILENAME, required_through="2026-01-06")

    def test_5524_side_pnl_keeps_open_close_fees_when_net_position_is_zero(self):
        first, second, code = "2025-12-30", "2025-12-31", "IC2601.CFE"
        ledger = Ledger(self.baseline)
        funding = app.funding_config({}, self.root / "inputs" / "账户总权益.xlsx")
        prices = {(first, code): (105, "测试结算价"), (second, code): (105, "测试结算价")}
        previous = BASE_DAY
        close_by_code = None
        for day, flag, trades, expected in (
            (first, "OPEN", (("BUYER", 100, 1), ("SELLER", 110, 2)), (999, 998)),
            (second, "CLOSE", (("SELLER", 106, 1), ("BUYER", 104, 2)), (199, 198)),
        ):
            rows = [record(day, f"{day}-{side}", side, 1, price, code=code, account="5524", flag=flag, fee=fee)
                    for side, price, fee in trades]
            frame = ledger.advance(day, previous, rows)
            summary, details, _ = report(frame, ledger, self.baseline, prices, funding)
            if day == second:
                prices.pop((first, code))
                summary, details, _ = report(frame, ledger, self.baseline, prices, funding)
            close_by_code = account_close(details, vars(frame), exchange_trade_cash(rows), close_by_code)["5524"]
            close = close_by_code[code]
            self.assertEqual((close.long_pnl, close.short_pnl), expected)
            self.assertEqual(sum(expected), next(row["pnl"] for row in summary if row["account"] == "5524"))
            previous = day

    def test_historical_flow_edit_replays_only_from_its_trading_day(self):
        with patch("account_daily_pnl.sources.BctClient", FakeBct):
            app.run(self.args, self.root, self.outputs, datetime(2026, 1, 7))
        first = sha256(self.outputs / "场内账户_2025-12-30.xlsx")
        day = "2025-12-31"
        write_source(self.root / "flows" / f"{day}.xlsx", "flow", day, [
            record(day, "historical-edit", "BUYER", 1, 107),
        ])
        with (patch("account_daily_pnl.sources.BctClient", FakeBct),
              patch("account_daily_pnl.daily_cache.read_source", wraps=read_source) as load_flow):
            app.run(self.args, self.root, self.outputs, datetime(2026, 1, 7))
        self.assertEqual([call.args[2] for call in load_flow.call_args_list], [day, "2026-01-05"])
        self.assertEqual(self.summary("2026-01-05")["2602"]["单日盈亏"], 41)
        self.assertEqual(sha256(self.outputs / "场内账户_2025-12-30.xlsx"), first)

    def test_flow_review_plan_defaults_to_ten_and_supports_config_and_explicit_dates(self):
        days = ["2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30",
                "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"]
        self.assertEqual(app.flow_review_plan(self.args, {}, days), (set(), set(days[-10:])))
        self.args.refresh_flow_range = [(days[0], days[2])]
        self.args.refresh_flow_date = [days[1], days[3]]
        self.assertEqual(app.flow_review_plan(self.args, {"flow_review_days": 2}, days),
                         (set(days[:4]), set(days[:4] + days[-2:])))
        self.args.flow_review_days = 0
        self.assertEqual(app.flow_review_plan(self.args, {"flow_review_days": 2}, days),
                         (set(days[:4]), set(days[:4])))
        self.args.no_download = True
        with self.assertRaisesRegex(ValueError, "联网"):
            app.flow_review_plan(self.args, {}, days)

    def test_manual_range_replays_bct_correction_and_refreshes_strategy_reports(self):
        from account_daily_pnl.strategy_pnl import DESK, SETTLED_FIELDS
        from account_daily_pnl.strategy_reconciliation import BOOK_NAME, CHART_NAME
        from account_daily_pnl.test_strategy_pnl import make_report

        first, revised, latest = "2025-12-30", "2025-12-31", "2026-01-05"
        code = "IC2601.CFE"
        self.args.skip_strategy = False
        self.args.chart_start = latest
        self.args.flow_review_days = 0
        self.args.strategy_source_dir = self.root / "strategy-source"
        for day in (BASE_DAY, first, revised, latest):
            path = make_report(self.args.strategy_source_dir, day, [(DESK, BASE_DAY, code, "股指期货", "CNY", 0, 0, 0, 0)])
            with path.open("rb") as stream:
                report_book = load_workbook(stream)
            try:
                sheet = report_book["合约信息"]
                headers = {cell.value for cell in sheet[2]}
                for column, field in enumerate((name for name in SETTLED_FIELDS if name not in headers), sheet.max_column + 1):
                    sheet.cell(2, column, field)
                    sheet.cell(3, column, 0)
                report_book.save(path)
            finally:
                report_book.close()

        class OriginalBct(FakeBct):
            events = [*FakeBct.events, record(revised, "old", "BUYER", 1, 10, code=code, account="5526")]

            def snapshot(self, day):
                return [*super().snapshot(day), {"tradingDate": day, "instrumentId": code, "currencyCode": "CNY",
                                                 "instrumentQuote": 14 if day == latest else 12, "netPosition": 1}]

        class CorrectedBct(OriginalBct):
            events = [*FakeBct.events, record(revised, "old", "BUYER", 2, 10, code=code, account="5526")]

        with patch("account_daily_pnl.sources.BctClient", OriginalBct):
            self.assertEqual(app.run(self.args, self.root, self.outputs, datetime(2026, 1, 7)), 0)
        archive = self.root / "flows" / f"{revised}.xlsx"
        old_sha = sha256(archive)
        prior = sha256(self.outputs / f"场内账户_{first}.xlsx")
        chart_sha = sha256(self.outputs / CHART_NAME)
        self.assertEqual(self.summary(latest)["5526"]["单日盈亏"], 400)
        self.args.refresh_flow_range = [(revised, "2026-01-03")]
        with (patch("account_daily_pnl.sources.BctClient", CorrectedBct),
              patch("account_daily_pnl.daily_cache.read_source", wraps=read_source) as replay):
            self.assertEqual(app.run(self.args, self.root, self.outputs, datetime(2026, 1, 7)), 0)
        self.assertEqual([call.args[2] for call in replay.call_args_list], [revised, latest])
        self.assertEqual(sha256(self.root / "flows" / "_revisions" / revised / f"{old_sha}.xlsx"), old_sha)
        self.assertEqual(sha256(self.outputs / f"场内账户_{first}.xlsx"), prior)
        self.assertEqual(self.summary(latest)["5526"]["单日盈亏"], 800)
        self.assertNotEqual(sha256(self.outputs / CHART_NAME), chart_sha)
        book = load_workbook(self.outputs / BOOK_NAME, read_only=True)
        try:
            rows = dict((row[0], row[1]) for row in book["收益汇总"].values)
            self.assertEqual(rows["5526实盘净盈亏"], 800)
        finally:
            book.close()

    def test_bct_history_review_ignores_order_then_preserves_old_copy_on_cancellation(self):
        day = "2025-12-30"
        archive = self.root / "flows" / f"{day}.xlsx"
        first = record(day, "first", "BUYER", 1, 105)
        second = record(day, "second", "BUYER", 1, 110)
        write_source(archive, "flow", day, [first, second])
        old = sha256(archive)
        client = FakeBct(None)
        client.events = [second, {**first, "dealAmount": "1.00", "customize": {"display": True}}]
        self.assertEqual(archive_missing(self.root, [day], [], None, review_days={day}, client_factory=lambda: client), set())
        self.assertEqual(sha256(archive), old)
        self.assertFalse((archive.parent / "_revisions").exists())
        client.events = [second]
        self.assertEqual(archive_missing(self.root, [day], [], None, review_days={day}, client_factory=lambda: client), set())
        self.assertEqual([row["id"] for row in read_source(archive, "flow", day)], ["second"])
        self.assertEqual(sha256(archive.parent / "_revisions" / day / f"{old}.xlsx"), old)

    def test_bct_history_review_keeps_archive_for_failed_or_abnormal_results(self):
        day = "2025-12-30"
        archive = self.root / "flows" / f"{day}.xlsx"
        original = record(day, "original", "BUYER", 1, 5000, code="IM2601.CFE", account="5526")
        write_source(archive, "flow", day, [original])
        old = sha256(archive)
        client = FakeBct(None)
        for incoming in ([], [original, original], [{**original, "dealBalance": 999999}],
                         [{**original, "tradeAccount": None}], requests.Timeout("模拟 BCT 超时")):
            with self.subTest(incoming=incoming):
                with (patch.object(client, "flows", side_effect=incoming if isinstance(incoming, Exception) else None,
                                   return_value=incoming),
                      redirect_stdout(StringIO()) as log):
                    pending = archive_missing(self.root, [day], [], None, review_days={day}, client_factory=lambda: client)
                self.assertEqual(pending, {day})
                self.assertIn("保留原归档", log.getvalue())
                self.assertEqual(sha256(archive), old)
        self.assertFalse((archive.parent / "_revisions").exists())

    def test_bct_history_review_accepts_spot_correction_with_empty_account(self):
        day = "2025-12-30"
        path = self.root / "flows" / f"{day}.xlsx"
        initial = record(day, "buy", "BUYER", 1, 105)
        corrected = {**record(day, "buy", "BUYER", 2, 105), "tradeAccount": None}
        write_source(path, "flow", day, [initial])
        old = sha256(path)
        client = FakeBct(None)
        client.events = [corrected]
        self.assertEqual(archive_missing(self.root, [day], [], None, review_days={day}, client_factory=lambda: client), set())
        saved, = read_source(path, "flow", day)
        self.assertEqual((saved["dealAmount"], saved["tradeAccount"]), (2, None))
        self.assertEqual(sha256(path.parent / "_revisions" / day / f"{old}.xlsx"), old)

    def test_explicit_review_reports_pending_when_bct_returns_anomalous_empty_day(self):
        with patch("account_daily_pnl.sources.BctClient", FakeBct):
            self.assertEqual(app.run(self.args, self.root, self.outputs, datetime(2026, 1, 1)), 0)
        day = "2025-12-30"
        old = sha256(self.root / "flows" / f"{day}.xlsx")
        self.args.refresh_flow_date = [day]
        self.args.flow_review_days = 0

        class EmptyBct(FakeBct):
            events = []

        with patch("account_daily_pnl.sources.BctClient", EmptyBct), redirect_stdout(StringIO()) as log:
            self.assertEqual(app.run(self.args, self.root, self.outputs, datetime(2026, 1, 1)), 2)
        self.assertIn(f"指定回查仍待核：{day}", log.getvalue())
        self.assertEqual(sha256(self.root / "flows" / f"{day}.xlsx"), old)

    def test_historical_mark_edit_revalues_two_days_without_reopening_flows(self):
        with patch("account_daily_pnl.sources.BctClient", FakeBct):
            app.run(self.args, self.root, self.outputs, datetime(2026, 1, 1))
            app.run(self.args, self.root, self.outputs, datetime(2026, 1, 7))
        day = "2025-12-31"
        write_source(self.root / "snapshots" / f"{day}.xlsx", "snapshot", day, [{
            "tradingDate": day, "instrumentId": "600000.SH", "instrumentQuote": 109,
            "currencyCode": "CNY", "netPosition": 12,
        }])
        with (patch("account_daily_pnl.sources.BctClient", FakeBct),
              patch("account_daily_pnl.daily_cache.read_source", wraps=read_source) as load_flow):
            app.run(self.args, self.root, self.outputs, datetime(2026, 1, 7))
        load_flow.assert_not_called()
        self.assertEqual(self.summary(day)["2602"]["单日盈亏"], -12)
        self.assertEqual(self.summary("2026-01-05")["2602"]["单日盈亏"], 26)

    def test_statement_equity_prefers_cash_adjusted_change_and_does_not_charge_fee_again(self):
        config = {
            "accounts": {"2602": {"cash_flows_confirmed_through": "2025-12-30"}},
            "cash_movements": [{"date": "2025-12-30", "account": "2602", "net_deposit": 10, "weight": 1}],
        }
        atomic_json(self.root / "inputs/config.local.json", config)
        write_book(self.root / "inputs/账户总权益.xlsx", [("结算单", ("交易日", "账户", "总权益"), [
            (date(2025, 12, 29), "2602", 1000), (date(2025, 12, 30), "2602", 1120),
        ])])
        self.args.only_day = True
        with patch("account_daily_pnl.sources.BctClient", FakeBct):
            app.run(self.args, self.root, self.outputs, datetime(2026, 1, 1))
        row = self.summary("2025-12-30")["2602"]
        self.assertEqual(row["期初总权益"], 1000)
        self.assertEqual(row["总权益"], 1120)
        self.assertEqual(row["当日手续费"], 1)
        self.assertEqual(row["成交估值净盈亏"], 109)
        self.assertEqual(row["单日盈亏"], 110)
        self.assertEqual(row["权益法减成交估值"], 1)
        self.assertEqual(row["基准以来累计净盈亏"], 110)
        self.assertAlmostEqual(row["日收益率"], 110 / 1010)
        self.assertEqual(row["盈亏来源"], "结算权益差")
        self.assertFalse((self.outputs / "逐交易日统计.xlsx").exists())
        self.assertFalse((self.outputs / SERIES_FILENAME).exists())

    def test_futures_legs_and_no_cash_bonus(self):
        self.baseline["positions"].append(
            {"account": "5526", "code": "IM2601.CFE", "side": "short", "quantity": 2, "price": 5000})
        ledger = Ledger(self.baseline)
        day = "2025-12-30"
        bonus = record(day, "bonus", "BUYER", 4, 0, fee=0)
        bonus["type"] = "BONUS"
        dividend = record(day, "dividend", "SELLER", 0, 0, fee=0, flag="CLOSE")
        dividend.update(type="DIVIDEND", dealBalance=5, dealBalanceWithFee=5)
        closing_short = record(day, "cover", "BUYER", 1, 5003, code="IM2601.CFE", account="5526", flag="CLOSE")
        new_long = record(day, "new", "BUYER", 3, 5003, code="IM2601.CFE", account="5526")
        result = ledger.advance(day, BASE_DAY, [bonus, dividend, closing_short, new_long])
        self.assertEqual(result.after["2602", "600000.SH"], (14, 0))
        self.assertEqual(result.after["5526", "IM2601.CFE"], (3, 1))
        self.assertEqual(result.movements["2602", "600000.SH"].cash, 5)
        self.assertFalse(result.current_issues)

    def test_same_day_long_and_short_round_trips_net_both_fees_without_marks(self):
        ledger = Ledger(self.baseline)
        day = "2025-12-30"
        common = {"code": "IM2601.CFE", "account": "5526"}
        frame = ledger.advance(day, BASE_DAY, [
            record(day, "long-open", "BUYER", 2, 5000, **common),
            record(day, "long-close", "SELLER", 2, 5003, flag="CLOSE", **common),
            record(day, "short-open", "SELLER", 1, 5010, **common),
            record(day, "short-close", "BUYER", 1, 5008, flag="CLOSE", **common),
        ])
        funding = app.funding_config({}, self.root / "inputs/账户总权益.xlsx")
        overview, _, _ = report(frame, ledger, self.baseline, {}, funding)
        result = next(row for row in overview if row["account"] == "5526")
        self.assertEqual(result["gross_pnl"], 1600)
        self.assertEqual(result["fees"], 4)
        self.assertEqual(result["pnl"], 1596)
        self.assertNotIn(("5526", "IM2601.CFE"), frame.after)

    def test_seed_is_verified_and_repeatable(self):
        for name in INPUTS[1:]:
            (self.root / name).write_bytes(b"sample-fixture")
        destination = Path(self.sandbox.name) / "seed.zip"
        with patch("account_daily_pnl.sources.BctClient", FakeBct):
            app.run(self.args, self.root, self.outputs, datetime(2026, 1, 1))
        make_seed(self.root, destination, ["2025-12-30"], {"2025-12-30"}, "2025-12-30")
        company = Path(self.sandbox.name) / "company"
        install_seed(company, destination)
        install_seed(company, destination)
        self.assertEqual(json.loads((company / "download_state.json").read_text(encoding="utf-8"))["latest_live_snapshot"],
                         "2025-12-30")
        self.assertEqual(sha256(company / "flows/2025-12-30.xlsx"), sha256(self.root / "flows/2025-12-30.xlsx"))

    def test_workbench_registration_updates_existing_task(self):
        class Workbench:
            def __init__(self):
                self.items = []

            def tasks(self):
                return self.items

            def save(self, value):
                value = dict(value)
                self.items = [item for item in self.items if item["id"] != value["id"]]
                self.items.append(value)
                return value

        work = Workbench()
        repo = Path(self.sandbox.name).resolve()
        definition = task_definition(repo, self.root, self.outputs, None, "09:25")
        saved, created = register_with_tasks(work, definition)
        self.assertTrue(created)
        self.assertTrue(saved["auto_catch_up"])
        self.assertEqual(saved["schedule"], {"type": "daily", "time": "09:25"})
        self.assertEqual(saved["result_mail"], "queue")
        self.assertEqual(saved["arguments"][:2], ["--no-pause", "--scheduled"])
        self.assertNotIn("--bct-script", saved["arguments"])
        saved["schedule"] = {"type": "weekdays", "time": "10:05"}
        saved["enabled"] = False
        saved["program"] = str(repo / "account_daily_pnl" / "start.cmd")
        existing, created = register_with_tasks(work, definition)
        self.assertFalse(created)
        self.assertTrue(existing["enabled"])
        self.assertEqual(existing["schedule"], {"type": "daily", "time": "09:25"})
        self.assertEqual(existing["result_mail"], "queue")
        self.assertEqual(existing["program"], definition["program"])
        self.assertEqual(len(work.items), 1)

        existing["program"] = str(repo / "收益统计.cmd")
        existing["arguments"] = ["--data", str(self.root / "company-data"), "--no-pause"]
        updated, created = register_with_tasks(work, definition)
        self.assertFalse(created)
        self.assertEqual(updated["id"], saved["id"])
        self.assertEqual(updated["arguments"], existing["arguments"] + ["--scheduled"])
        self.assertEqual(updated["result_mail"], "queue")
        self.assertEqual(updated["program"], definition["program"])

    def test_register_only_updates_the_workbench_without_fetching_or_exporting(self):
        data = self.root / "unprepared"
        work_root = self.root / "workbench"
        args = ["--setup-daily", "--register-only", "--data", str(data), "--output", str(self.outputs),
                "--work-root", str(work_root)]
        with (patch("account_daily_pnl.setup_daily.register_task", side_effect=lambda _, spec: (spec, False)) as register,
              patch("account_daily_pnl.setup_daily.configure_credentials") as credentials,
              patch.object(app, "export_reports") as export):
            self.assertEqual(app.main(args), 0)
        credentials.assert_not_called()
        export.assert_not_called()
        registration_root, definition = register.call_args.args
        self.assertEqual(registration_root, work_root)
        self.assertEqual(definition["result_mail"], "queue")
        self.assertIn(str(data), definition["arguments"])

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_bct_credentials_are_encrypted_and_reusable_without_original_script(self):
        source = self.root / "inputs" / "fake.py"
        source.write_text("bct_username, bct_password = 'mock_user', 'mock_secret'\n", encoding="utf8")
        with patch("account_daily_pnl.setup_daily.BctClient") as client:
            configure_credentials(self.root, {}, source)
            client.assert_called_once_with(source)
        protected = bct_credential_path(self.root, {})
        raw = protected.read_text(encoding="utf8")
        self.assertIn("windows-dpapi-current-user-v1", raw)
        self.assertNotIn("mock_secret", raw)
        source.unlink()
        self.assertEqual(login_values(protected), ("mock_user", "mock_secret"))

    def test_scheduled_partial_report_has_distinct_exit_status(self):
        self.args.scheduled = True
        self.args.no_download = True
        self.args.date = "2025-12-30"
        with patch("account_daily_pnl.__main__.export_reports", return_value=(None, {}, {})):
            self.assertEqual(app.run(self.args, self.root, self.outputs, datetime(2026, 1, 1)), 2)
        with patch("account_daily_pnl.__main__.export_reports", return_value=(self.args.date, {}, {})):
            self.assertEqual(app.run(self.args, self.root, self.outputs, datetime(2026, 1, 1)), 0)

    def test_daily_falls_back_and_retries_when_bct_has_not_published_the_target(self):
        class DelayedBct(FakeBct):
            def snapshot(self, day):
                return []

        prior, target = "2025-12-30", "2025-12-31"
        state = self.root / "download_state.json"
        with patch("account_daily_pnl.sources.BctClient", FakeBct):
            self.assertEqual(app.run(self.args, self.root, self.outputs, datetime(2026, 1, 1)), 0)
        log = StringIO()
        with patch("account_daily_pnl.sources.BctClient", DelayedBct), redirect_stdout(log):
            self.assertEqual(app.run(self.args, self.root, self.outputs, datetime(2026, 1, 6)), 0)
        self.assertEqual(load_series(self.outputs / SERIES_FILENAME)["through"], prior)
        self.assertEqual(app.read_json(state)["latest_live_snapshot"], prior)
        self.assertFalse((self.root / "flows" / f"{target}.xlsx").exists())
        self.assertIn(f"账户收益截至 {prior}", log.getvalue())

        with patch("account_daily_pnl.sources.BctClient", FakeBct):
            self.assertEqual(app.run(self.args, self.root, self.outputs, datetime(2026, 1, 6)), 0)
        self.assertEqual(load_series(self.outputs / SERIES_FILENAME)["through"], target)
        self.assertEqual(app.read_json(state)["latest_live_snapshot"], target)
        self.assertEqual(read_source(self.root / "flows" / f"{target}.xlsx", "flow", target), [])

    def test_daily_falls_back_if_latest_flow_is_present_but_market_price_is_missing(self):
        prior, target = "2025-12-30", "2025-12-31"
        with patch("account_daily_pnl.sources.BctClient", FakeBct):
            self.assertEqual(app.run(self.args, self.root, self.outputs, datetime(2026, 1, 1)), 0)
        write_source(self.root / "flows" / f"{target}.xlsx", "flow", target, [])
        self.args.no_download = True
        self.assertEqual(app.run(self.args, self.root, self.outputs, datetime(2026, 1, 6)), 0)
        self.assertEqual(load_series(self.outputs / SERIES_FILENAME)["through"], prior)
        self.assertFalse((self.outputs / f"场内账户_{target}.xlsx").exists())

        self.args.no_download = False
        with patch("account_daily_pnl.sources.BctClient", FakeBct):
            self.assertEqual(app.run(self.args, self.root, self.outputs, datetime(2026, 1, 6)), 0)
        self.assertEqual(load_series(self.outputs / SERIES_FILENAME)["through"], target)
        self.assertEqual(self.summary(target)["2602"]["单日盈亏"], -24)

    def test_company_entry_only_configures_credentials_if_downloads_are_needed(self):
        self.args.company_run = True
        self.args.only_day = True
        client = FakeBct(None)
        with patch("account_daily_pnl.setup_daily.configure_credentials", return_value=client) as configure:
            self.assertEqual(app.run(self.args, self.root, self.outputs, datetime(2026, 1, 1)), 0)
            self.assertEqual(app.run(self.args, self.root, self.outputs, datetime(2026, 1, 1)), 0)
        self.assertEqual(configure.call_count, 1)
        self.assertTrue(configure.call_args.kwargs["allow_picker"])

    def test_wind_never_uses_a_different_date(self):
        class FakeWind:
            def __init__(self, config):
                pass

            def series(self, code, fields, start, end):
                return {"2025-12-30": {"close": 15}, "2025-12-31": {"close": 16}}

            def close(self):
                pass

        keys = {("2025-12-30", "600000.SH"), ("2026-01-05", "600000.SH")}
        prices, notes = resolve(keys, self.root, {}, provider_class=FakeWind)
        self.assertEqual(prices, {("2025-12-30", "600000.SH"): (15, "Wind:close")})
        self.assertFalse(notes)
        cached, notes = resolve(keys, self.root, {}, no_wind=True)
        self.assertEqual(cached, prices)
        self.assertTrue(notes)

    def test_wind_does_not_requery_cached_marks_or_span_across_them(self):
        calls = []
        class FakeWind:
            def __init__(self, config):
                pass

            def series(self, code, fields, start, end):
                calls.append((code, fields, start, end))
                return {start: {"close": 15}}

            def close(self):
                pass

        dates = ["2025-12-30", "2025-12-31", "2026-01-05"]
        code = "600000.SH"
        write_book(self.root / "wind/2025-12-31.xlsx", [("Wind日线", CACHE_COLUMNS, [
            ("2025-12-31", code, 22, "close", "Wind")
        ])])
        keys = {(day, code) for day in dates}
        prices, _ = resolve(keys, self.root, {}, provider_class=FakeWind, session_days=dates)
        self.assertEqual(len(prices), 3)
        self.assertEqual(calls, [(code, ["close"], dates[0], dates[0]), (code, ["close"], dates[2], dates[2])])
        self.assertEqual(resolve(keys, self.root, {}, provider_class=FakeWind, session_days=dates)[0], prices)
        self.assertEqual(len(calls), 2)

    def test_wind_keeps_both_fields_for_same_futures_contract_and_date(self):
        calls = []

        class FakeWind:
            def __init__(self, config):
                pass

            def series(self, code, fields, start, end):
                calls.extend(fields)
                return {start: {fields[0]: 5050}}

            def close(self):
                pass

        day, code = "2025-12-30", "IM2601.CFE"
        keys = {(day, code)}
        write_book(self.root / f"wind/{day}.xlsx", [("Wind日线", CACHE_COLUMNS, [
            (day, code, 5000, "settle", "Wind")
        ])])
        prices, _ = resolve(keys, self.root, {"wind_futures_field": "close"}, provider_class=FakeWind)
        self.assertEqual(prices[day, code], (5050, "Wind:close"))
        prices, _ = resolve(keys, self.root, {}, provider_class=FakeWind)
        self.assertEqual(prices[day, code], (5000, "Wind:settle"))
        self.assertEqual(calls, ["close"])

    def test_wind_log_distinguishes_legacy_cache_new_download_and_pending(self):
        class FakeWind:
            def __init__(self, config):
                pass

            def series(self, code, fields, start, end):
                return {start: {"close": 33}} if code == "600001.SH" else {}

            def close(self):
                pass

        day = "2025-12-30"
        write_book(self.root / f"wind/{day}.xlsx", [("Wind日线", CACHE_COLUMNS, [
            (day, "600000.SH", 20, "close", "Wind")
        ])])
        keys = {(day, code) for code in ("600000.SH", "600001.SH", "600002.SH")}
        log = StringIO()
        with redirect_stdout(log):
            prices, _ = resolve(keys, self.root, {}, provider_class=FakeWind, log_detail=True)
        self.assertEqual(set(prices), {(day, "600000.SH"), (day, "600001.SH")})
        for label, code in (("本地复用", "600000.SH"), ("新下载并保存", "600001.SH"), ("仍待补", "600002.SH")):
            self.assertIn(f"Wind {label}：1 项", log.getvalue())
            self.assertIn(f"{label} {day} close：{code}", log.getvalue())
        repeat = StringIO()
        with redirect_stdout(repeat):
            resolve(keys, self.root, {}, no_wind=True)
        self.assertIn("Wind 本地复用：2 项", repeat.getvalue())
        self.assertIn("Wind 新下载并保存：0 项", repeat.getvalue())


if __name__ == "__main__":
    unittest.main()
