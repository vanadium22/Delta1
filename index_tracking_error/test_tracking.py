from datetime import date, timedelta
from io import BytesIO
import json
from math import sqrt
from pathlib import Path
import subprocess
import sys
from statistics import stdev
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from openpyxl import Workbook

from . import analytics, connection_settings, market, store
from .app import create_app
from .app import window_days
from .browser_lifecycle import BrowserLifecycle

AUTH = {"X-Tracking-Request": "1"}


def excel(*sheets):
    book = Workbook()
    book.remove(book.active)
    for name, contents in sheets:
        sheet = book.create_sheet(name)
        for row in contents:
            sheet.append(row)
    buffer = BytesIO()
    book.save(buffer)
    book.close()
    return buffer.getvalue()


def quote(asset, code, day, close, *, opened=None, source="DDB test"):
    return {"asset": asset, "symbol": code, "day": day, "close": close, "open": opened, "source": source}


class ExcelImportTest(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.calls = []
        path = Path(self.tmp.name) / "portfolio.sqlite3"
        self.app = create_app(path, runner=self.runner)
        self.client = self.app.test_client()

    def runner(self, python, mode, arguments, *, on_batch=None):
        self.calls.append((mode, arguments))
        day = arguments["days"][-1]
        return [quote("index", arguments["benchmark"], day, 4000, opened=3990),
                *[quote("stock", symbol, day, 51, opened=50) for symbol in arguments["stocks"]]]

    def preview(self, kind, contents):
        result = self.client.post("/api/import/preview", data={
            "kind": kind, "file": (BytesIO(contents), "input.xlsx")}, headers=AUTH)
        self.assertEqual(result.status_code, 200, result.json)
        return result.json

    def commit(self, kind, preview, *, day="2026-11-17", cash=""):
        return self.client.post("/api/import/confirm",
                                json={"kind": kind, "token": preview["token"], "date": day,
                                      "index": "000300.SH", "cash": cash}, headers=AUTH)

    def test_bilingual_weights_and_realistic_import_workflow(self):
        weights = excel(("摘要", [["报告"]]), ("收市权重", [
            ["日期Date", "指数代码Index Code", "成分券代码Constituent Code", "权重(%)Weight"],
            [20261117, 300, 1, 35.0],
            [20261117, 300, "688256", 65.0],
        ]))
        staged = self.preview("weights", weights)
        self.assertEqual(staged["index"], "000300.SH")
        self.assertEqual(staged["sheet"], "收市权重")
        self.assertEqual(staged["rows"][0]["symbol"], "000001.SZ")
        self.assertAlmostEqual(staged["weight_total"], 1)
        self.assertIsNone(self.client.get("/api/dashboard?day=2026-11-20").json["weights"])
        self.assertEqual(self.commit("weights", staged).status_code, 200)
        self.assertFalse(self.commit("weights", self.preview("weights", weights)).json["saved"])

        block = excel(("风控", [["证券代码", "风控说明"], [1, "限买"], ["000001", "重复"]]))
        staged = self.preview("blacklist", block)
        self.assertEqual(staged["count"], 1)
        self.assertIn("重复", staged["warnings"][0])
        self.assertEqual(self.commit("blacklist", staged).status_code, 200)

        hold = excel(("持仓", [["证券代码", "建仓股数（股）"], [1, 100], ["688256.SH", 200]]))
        self.assertEqual(self.commit("holdings", self.preview("holdings", hold), cash=1000).status_code, 200)
        self.assertFalse(self.calls)
        result = self.client.post("/api/quotes/ddb", json={"day": "2026-11-20"}, headers=AUTH)
        self.assertEqual(result.status_code, 200, result.json)
        self.assertEqual([call[0] for call in self.calls], ["ddb"])
        report = self.client.get("/api/dashboard?day=2026-11-20&notional=22000&rounded=1").json
        blocked, eligible = sorted(report["basket"]["rows"], key=lambda row: not row["blocked"])
        self.assertEqual((blocked["held"], blocked["target"], blocked["buy"]), (100, 100, 0))
        self.assertEqual(report["basket"]["reserved"], 5100)
        self.assertEqual(eligible["buy"], 0)
        self.assertEqual(report["metrics"]["20"]["samples"], 0)

    def test_validation_prevents_partial_or_conflicting_updates(self):
        book = excel(("权重", [["证券代码", "权重"], ["600519.SH", 3.912]]))
        malformed = self.preview("weights", book)
        self.assertIsNone(malformed["token"])
        self.assertIn("完整", malformed["errors"][0])
        book = excel(("数据", [["证券代码", "持仓股数"], ["600519.SH", "=1+1"]]))
        formula = self.preview("holdings", book)
        self.assertIn("公式", formula["errors"][0])
        self.assertIsNone(formula["token"])
        book = excel(("流水", [
            ["证券代码", "股数", "成交日期", "成交编号", "方向", "成交价格"],
            ["600519.SH", 100, 20261118, "X", "买入", 20],
        ]))
        self.assertEqual(self.commit("trades", self.preview("trades", book)).status_code, 200)
        self.assertFalse(self.commit("trades", self.preview("trades", book)).json["saved"])
        workbook = [["证券代码", "股数", "成交日期", "成交编号", "方向", "成交价格"],
                    ["600519.SH", 100, 20261118, "X", "买入", 21]]
        result = self.commit("trades", self.preview("trades", excel(("流水", workbook))))
        self.assertEqual(result.status_code, 400)
        self.assertIn("冲突", result.json["error"])

    def test_coverage_persists_and_post_requires_local_header(self):
        self.assertEqual(self.client.post("/api/coverage", json={"date": "2026-11-30"}).status_code, 403)
        self.assertEqual(self.client.post("/api/coverage", json={"date": "2026-11-30"}, headers=AUTH).status_code, 200)
        self.assertEqual(self.client.get("/api/dashboard").json["coverage"], "2026-11-30")
        self.assertFalse(self.calls)

    def test_native_stock_and_etf_exports_ignore_totals_and_non_trades(self):
        extras = [f"辅助列{i}" for i in range(240)]
        holdings = excel(("组合证券", [
            ["日期", "组合编号", "证券代码", "交易市场", "持仓", *extras],
            ["2026-10-22", "单一组合", "512000", "上交所A", 100],
            [None, None, None, None, 100],
        ]))
        staged = self.preview("holdings", holdings)
        self.assertFalse(staged["errors"])
        self.assertEqual(staged["date"], "2026-10-22")
        self.assertEqual(staged["rows"][0]["symbol"], "512000.SH")
        trades = excel(("流水查询", [
            ["发生日期", "交易日期", "组合编号", "证券代码", "交易市场", "发生数量", "发生业务", "委托方向",
             "成交金额", "发生金额", "真实交易费用", "流水号", "成交编号", "流水状态", "重复清算标志"],
            ["2026-12-10", "2026-12-09", "单一组合", "512000", "上交所A", -100, "证券卖出", "卖出",
             220, 219.84, 0, 8101, "D-001", "正常", "是"],
            ["2026-12-10", None, "单一组合", None, None, 0, "计提银行存款利息", None,
             0, 0, 0, 8102, None, "正常", "否"],
            [None, None, None, None, None, 100],
        ]))
        staged = self.preview("trades", trades)
        self.assertFalse(staged["errors"])
        self.assertEqual(staged["count"], 1)
        self.assertIn("非证券成交", staged["warnings"][0])
        record = staged["rows"][0]
        self.assertEqual((record["date"], record["trade_id"], record["side"], record["quantity"]),
                         ("2026-12-09", "D-001", "sell", 100))
        self.assertAlmostEqual(record["price"], 2.2)
        self.assertAlmostEqual(record["fee"], 0.16)

    def test_empty_replacement_reverses_the_original_trade_batch(self):
        fields = ["发生日期", "证券代码", "发生数量", "发生业务", "成交金额", "流水号"]
        document = excel(("流水查询", [fields, [20261210, "512000", -100, "证券卖出", 220, "001"]]))
        self.assertEqual(self.commit("trades", self.preview("trades", document)).status_code, 200)
        report = self.client.get("/api/dashboard?day=2026-12-10").json
        self.assertEqual(report["trades_count"], 1)
        original = report["imports"][0]["id"]
        empty = excel(("流水查询", [fields, [20261210, None, 0, "计提银行存款利息", 0, "002"]]))
        self.assertIsNone(self.preview("trades", empty)["token"])
        staged = self.client.post("/api/import/preview", data={
            "kind": "trades", "replace_id": original, "file": (BytesIO(empty), "empty.xlsx")}, headers=AUTH).json
        self.assertEqual(staged["count"], 0)
        result = self.commit("trades", staged)
        self.assertEqual(result.status_code, 200, result.json)
        report = self.client.get("/api/dashboard?day=2026-12-10").json
        self.assertEqual(report["trades_count"], 0)
        self.assertEqual(report["imports"][1]["superseded_by"], report["imports"][0]["id"])

    def test_header_after_row_30_and_actionable_wrong_importer_error(self):
        shifted = excel(("持仓", [["说明"], *([[]] * 39),
                                  ["证券代码", "持仓股数"], ["600000.SH", 100]]))
        self.assertEqual(self.preview("holdings", shifted)["header_line"], 41)
        flow = excel(("流水", [["证券代码", "成交日期", "成交编号", "方向", "成交股数"],
                                  ["600000.SH", 20261117, "1", "买入", 100]]))
        result = self.client.post("/api/import/preview", data={
            "kind": "holdings", "file": (BytesIO(flow), "input.xlsx")}, headers=AUTH)
        self.assertEqual(result.status_code, 400)
        self.assertIn("导入流水", result.json["error"])

    def test_archiving_releases_the_name_and_preserves_the_ledger(self):
        database = self.app.config["DATABASE"]
        result = self.client.post("/api/baskets", json={"name": "测试篮子"}, headers=AUTH)
        identifier = result.json["id"]
        old_db = store.basket_database(database, identifier)
        store.set_preference(old_db, "lookback", "90")
        self.assertEqual(self.client.post("/api/baskets/archive", json={"basket": identifier}).status_code, 403)
        archived = self.client.post("/api/baskets/archive", json={"basket": identifier}, headers=AUTH)
        self.assertEqual(archived.json["basket_id"], "default")
        self.assertEqual(store.get_preference(old_db, "lookback"), "90")
        self.assertEqual(self.client.get("/api/dashboard?basket=" + identifier).status_code, 400)
        self.assertEqual(self.client.post("/api/baskets", json={"name": "测试篮子"}, headers=AUTH).status_code, 201)

    def test_deleting_the_last_basket_starts_a_fresh_ledger(self):
        initial = self.app.config["DATABASE"]
        store.set_preference(initial, "lookback", "90")
        archived = self.client.post("/api/baskets/archive", json={"basket": "default"}, headers=AUTH)
        self.assertEqual(archived.status_code, 200, archived.json)
        store.initialize(initial)
        report = self.client.get("/api/dashboard").json
        self.assertEqual(report["basket_id"], archived.json["basket_id"])
        self.assertNotEqual(report["basket_id"], "default")
        self.assertEqual(report["lookback"], 365)
        self.assertEqual(store.get_preference(initial, "lookback"), "90")

    def test_opening_filters_current_blacklist_and_validates_formula_and_date(self):
        black = self.preview("blacklist", excel(("黑名单", [["证券代码"], ["000001.SZ"]])))
        self.assertEqual(self.commit("blacklist", black).status_code, 200)
        sheet = [["证券代码", "1亿市值对应股数", "3亿市值对应股数"],
                 ["000001.SZ", 100, "=B2*3"], ["600519.SH", 200, "=B3*3"]]
        def opening(document):
            return self.client.post("/api/import/preview", data={"kind": "holdings", "opening": "2026-11-17",
                "file": (BytesIO(excel(("计划", document))), "plan.xlsx")}, headers=AUTH)
        bad = [*sheet[:2], ["600519.SH", 200, "=B2*3"]]
        self.assertTrue(opening(bad).json["errors"])
        staged = opening(sheet).json
        self.assertEqual(staged["excluded"], ["000001.SZ"])
        self.assertEqual(staged["rows"][0]["quantity"], 600)
        self.assertEqual(self.commit("holdings", staged, day="2026-11-18").status_code, 400)
        self.assertEqual(self.commit("holdings", staged).status_code, 200)
        self.assertEqual(opening(sheet).status_code, 400)

    def test_page_shows_existing_baskets_and_opening_entry_independently_of_report(self):
        database = self.app.config["DATABASE"]
        saved = store.create_basket(database, "历史测试篮子", "000300.SH")
        with patch("index_tracking_error.app.tracking_report", side_effect=ValueError("模拟估值不可用")):
            self.assertEqual(self.client.get("/api/dashboard").status_code, 400)
            page = self.client.get("/")
        html = page.get_data(as_text=True)
        self.assertIn(saved["id"], html)
        self.assertIn("历史测试篮子", html)
        self.assertIn("当前账簿和篮子（2 个）", html)
        self.assertIn(str(database), html)
        self.assertIn("导入首仓计划并剔除黑名单", html)

    def test_dashboard_reuses_result_and_refreshes_after_quote_write(self):
        from .app import tracking_report
        with patch("index_tracking_error.app.tracking_report", wraps=tracking_report) as calculate:
            url = "/api/dashboard?day=2026-11-20"
            self.assertEqual(self.client.get(url).status_code, 200)
            self.assertEqual(self.client.get(url).status_code, 200)
            self.assertEqual(self.client.get(url + "&notional=5000&rounded=1").status_code, 200)
            self.assertEqual(calculate.call_count, 1)
            store.store_quotes(self.app.config["DDB_CACHE"], [quote("index", "000300.SH", "2026-11-20", 4000)])
            self.assertEqual(self.client.get(url).status_code, 200)
            self.assertEqual(calculate.call_count, 2)

    def test_legacy_holdings_filter_only_simulations_and_invalidate_caches(self):
        from .app import calendar_days
        from .app import cached_closes
        a, b = "000001.SZ", "600519.SH"
        days = calendar_days("2026-10-12", "2026-11-20")
        url = "/api/dashboard?day=2026-11-20&lookback=35"
        payload = {"day": days[-1], "start": days[0], "end": days[-1], "threshold": 100, "months": [1]}

        def study():
            return self.client.post("/api/drawdown", json=payload, headers=AUTH).json

        store.store_quotes(self.app.config["DDB_CACHE"], [
            row for i, day in enumerate(days) for row in (
                quote("index", "000300.SH", day, 90), quote("stock", a, day, 10 + i),
                quote("stock", b, day, 20))])
        self.assertIsNone(self.client.get(url).json["opening"])
        held = self.preview("holdings", excel(("仓", [["证券代码", "股数"], [a, 100], [b, 200]])))
        self.commit("holdings", held)
        self.assertNotIn("positions", study())
        self.assertEqual(len(self.client.get(url).json["history"]["weights"]), 2)
        self.commit("blacklist", self.preview("blacklist", excel(("限买", [["证券代码"], [a]]))))
        report = self.client.get(url).json
        self.assertEqual(report["opening"]["excluded"][0]["value"], 100 * (10 + days.index("2026-11-17")))
        self.assertEqual(report["history"]["weights"], [[b, 1]])
        self.assertEqual(report["holdings"]["count"], 2)
        self.assertGreater(report["actual"]["portfolio_return"], 0)
        self.assertEqual(report["history"]["te"], 0)
        with patch("index_tracking_error.app.cached_closes", wraps=cached_closes) as paths:
            self.assertEqual(study()["windows"][0]["samples"][0]["index"]["return"], 0)
            payload["threshold"] = 110
            self.assertNotIn("positions", study())
            self.assertEqual(paths.call_count, 1)
            store.store_quotes(self.app.config["DDB_CACHE"], [quote("index", "000300.SH", days[0], 45)])
            self.assertEqual(study()["windows"][0]["samples"][0]["index"]["return"], 1)
            self.assertEqual(paths.call_count, 2)
        trade = excel(("流水", [["证券代码", "股数", "成交日期", "成交编号", "方向", "成交价格"],
                             [a, 50, 20261118, "X", "买入", 20]]))
        self.commit("trades", self.preview("trades", trade))
        changed = self.client.get(url).json
        self.assertEqual(changed["trades_count"], 1)
        self.assertEqual(next(row["held"] for row in changed["basket"]["rows"] if row["symbol"] == a), 150)
        self.assertNotIn("basket", study()["windows"][0])

    def test_plan_original_survives_blacklist_correction_and_later_list(self):
        a, b = "000001.SZ", "600519.SH"
        def block(code, day):
            self.commit("blacklist", self.preview("blacklist", excel(("限", [["证券代码"], [code]]))), day=day)
        block(a, "2026-11-17")
        sheet = excel(("计划", [["证券代码", "股数"], [a, 100], [b, 200]]))
        staged = self.client.post("/api/import/preview", data={"kind": "holdings", "opening": "2026-11-17",
            "file": (BytesIO(sheet), "plan.xlsx")}, headers=AUTH).json
        self.commit("holdings", staged)
        block(b, "2026-11-18")
        url = "/api/dashboard?day=2026-11-20"
        audit = self.client.get(url).json["opening"]
        self.assertEqual((audit["original"], audit["remaining"], audit["excluded"][0]["symbol"]), (2, 1, a))
        self.assertIsNone(audit["excluded"][0]["value"])
        block(b, "2026-11-17")
        state = store.state(self.app.config["DATABASE"], "000300.SH", "2026-11-20")
        self.assertEqual(analytics.current_positions(state), {a: 100})
        self.assertEqual(self.client.get(url).json["opening"]["excluded"][0]["quantity"], 200)

    def test_plan_revision_keeps_original_and_refilters(self):
        block = self.preview("blacklist", excel(("名单", [["证券代码"], ["000001.SZ"]])))
        self.commit("blacklist", block)
        for quantity in (100, 200):
            sheet = excel(("首仓", [["证券代码", "股数"], ["000001.SZ", 50], ["600519.SH", quantity]]))
            form = {"kind": "holdings", "opening": "2026-11-17", "file": (BytesIO(sheet), "plan.xlsx")}
            if quantity == 200:
                form["replace_id"] = str(state["opening"]["id"])
            preview = self.client.post("/api/import/preview", data=form, headers=AUTH).json
            self.assertTrue(self.commit("holdings", preview).json["saved"])
            state = store.state(self.app.config["DATABASE"], "000300.SH", "2026-11-20")
            self.assertEqual(analytics.current_positions(state), {"600519.SH": quantity})
            self.assertEqual(state["opening"]["original"], 2)
        self.assertEqual(len(state["snapshots"]), 1)
        self.assertEqual(len(state["recent"]), 3)

    def test_scenario_errors_and_missing_path_dates(self):
        from .app import calendar_days
        days = calendar_days("2026-10-12", "2026-11-20")
        payload = {"day": days[-1], "start": days[0], "end": days[-1], "threshold": 100, "months": [1]}
        self.assertEqual(self.client.post("/api/drawdown", json=[], headers=AUTH).status_code, 400)
        with patch("index_tracking_error.app.cached_closes", side_effect=RuntimeError("private")), patch.object(self.app, "log_exception"):
            response = self.client.post("/api/drawdown", json=payload, headers=AUTH)
            self.assertEqual(response.status_code, 500)
            self.assertIn("RuntimeError", response.json["error"])
            self.assertNotIn("private", response.json["error"])
        store.store_quotes(self.app.config["DDB_CACHE"], [quote("index", "000300.SH", days[0], 99)])
        result = self.client.post("/api/drawdown", json=payload, headers=AUTH).json
        self.assertIn(days[1], result["missing"])
        self.assertEqual(result["windows"], [])

    def test_replay_counts_only_adjacent_returns_after_large_gap(self):
        days = window_days("2026-12-11", 365)[1]
        index, stock = "000300.SH", "600519.SH"
        data = {"snapshots": [{"day": days[-1], "cash": 0, "rows": [{"symbol": stock, "quantity": 1}]}],
                "trades": [], "quotes": [quote("index", index, day, 100) for day in days] +
                [quote("stock", stock, day, 10) for day in days[-111:]]}
        result = analytics.history_replay(data, index, days, days[1], days[-1])
        self.assertEqual((result["samples"], result["days"], len(result["fund_gaps"])), (110, 242, 132))
        data["quotes"].append(quote("stock", stock, days[0], 10))
        result = analytics.history_replay(data, index, days, days[1], days[-1])
        self.assertEqual(result["samples"], 110)
        self.assertIn("前一交易日", result["daily"][-111]["issues"][-1])

    def test_two_small_positions_before_first_quote_preserve_all_pairs(self):
        days = window_days("2026-12-11", 365)[1]
        index, a, b, c = "000300.SH", "600519.SH", "000001.SZ", "000002.SZ"
        data = {"snapshots": [{"day": days[-1], "cash": 0,
                "rows": [{"symbol": k, "quantity": size} for k, size in [(a, 98), (b, 1), (c, 1)]]}],
                "trades": [], "quotes": [quote("index", index, day, 100) for day in days] +
                [quote("stock", a, day, 10 if i != 1 else 11) for i, day in enumerate(days)] +
                [quote("stock", code, day, 10) for day in days[-111:] for code in (b, c)]}
        result = analytics.history_replay(data, index, days, days[1], days[-1])
        self.assertEqual((result["samples"], result["days"], result["zero_days"]), (242, 242, 132))
        self.assertAlmostEqual(result["daily"][0]["portfolio"], .098)
        self.assertEqual(set(result["daily"][0]["zero_return"]), {b, c})
        self.assertEqual(result["daily"][132]["zero_return"], [])
        data["snapshots"][0]["rows"][0]["quantity"] = 97
        data["snapshots"][0]["rows"][1]["quantity"] = 2
        self.assertEqual(analytics.history_replay(data, index, days, days[1], days[-1])["samples"], 110)

    def test_dashboard_300_positions_two_small_unpriced_and_version(self):
        from .app import API_VERSION
        days = window_days("2026-12-11", 365)[1]
        codes = [f"{600000 + i}.SH" for i in range(300)]
        holdings = excel(("持仓", [["证券代码", "股数"], *[[code, 100] for code in codes]]))
        self.assertTrue(self.commit("holdings", self.preview("holdings", holdings), day=days[-1]).json["saved"])
        store.store_quotes(self.app.config["DDB_CACHE"], [
            quote("index", "000300.SH", d, 4000) for d in days] +
            [quote("stock", code, d, 10) for i, code in enumerate(codes)
             for d in (days if i >= 2 else days[-111:])])
        result = self.client.get("/api/dashboard?day=2026-12-11").json
        self.assertEqual(result["api_version"], API_VERSION)
        self.assertIn("app.js?v=" + API_VERSION, self.client.get("/").get_data(as_text=True))
        replay = result["history"]
        self.assertEqual((replay["samples"], replay["days"], replay["zero_days"]), (242, 242, 132))
        self.assertAlmostEqual(replay["daily"][0]["missing_weight"], 2 / 300)
        self.assertFalse(replay["fund_gaps"])
        self.assertEqual(set(replay["daily"][0]["zero_return"]), set(codes[:2]))

    def test_custom_percentiles_validate_deduplicate_and_interpolate(self):
        from .drawdown import distribution
        result = distribution([-0.2, 0.1, 0.4], [0, 2.5, 50, 75, 100])
        for value, expected in zip(result["quantiles"], [-.2, -.185, .1, .25, .4], strict=True):
            self.assertAlmostEqual(value, expected)
        self.assertAlmostEqual(result["mean"], .1)
        payload = dict(day="2026-11-20", start="2026-10-12", end="2026-11-20", threshold=100, months=[1])
        for points in ([], [-1], [101], [True], [None], "5,95"):
            response = self.client.post("/api/drawdown", json=dict(payload, percentiles=points), headers=AUTH)
            self.assertEqual(response.status_code, 400)
            self.assertIn("分位点", response.json["error"])

    def test_drawdown_without_index_closes_explains_what_to_sync(self):
        result = self.client.post("/api/drawdown", json={"day": "2026-11-20", "start": "2026-10-12",
            "end": "2026-11-20", "threshold": 4000, "months": [1, 3]}, headers=AUTH)
        self.assertEqual(result.status_code, 200)
        from .app import API_VERSION
        self.assertEqual(result.json["api_version"], API_VERSION)
        self.assertIsInstance(result.json["missing"], list)
        self.assertIn("补齐回看日线", result.json["notice"])

    def test_drawdown_api_uses_independent_entries_and_peak_to_trough_loss(self):
        doc = self.preview("holdings", excel(("持仓", [["证券代码", "持仓股数"], ["600519.SH", 100]])))
        self.assertEqual(self.commit("holdings", doc).status_code, 200)
        from .app import calendar_days
        days = calendar_days("2026-10-12", "2026-11-20")
        quotes = []
        for i, day in enumerate(days):
            index = [90, 100, 120, 60][i] if i < 4 else 110
            price = [10, 12, 15, 6][i] if i < 4 else 11
            quotes.extend([quote("index", "000300.SH", day, index), quote("stock", "600519.SH", day, price)])
        store.store_quotes(self.app.config["DDB_CACHE"], quotes)
        payload = {"day": "2026-11-20", "start": days[0], "end": days[-1], "threshold": 100, "months": [1, 3]}
        payload["percentiles"] = [99, 1, 97.5, 1]
        response = self.client.post("/api/drawdown", json=payload, headers=AUTH)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json["percentiles"], [1, 97.5, 99])
        summary = response.json["windows"][0]["index"]
        self.assertEqual(summary["win_rate"], 1)
        for measure in ("drawdown", "return"):
            self.assertEqual(len(summary[measure]["quantiles"]), 3)
        result = response.json
        month, quarter = result["windows"]
        self.assertEqual(result["entries"], 2)
        self.assertEqual(quarter["pending"], 2)
        self.assertEqual([row["entry"] for row in month["samples"]], [days[0], days[3]])
        sample = month["samples"][0]
        self.assertEqual(sample["exit"], "2026-11-12")
        self.assertAlmostEqual(sample["index"]["return"], 110 / 90 - 1)
        self.assertAlmostEqual(sample["index"]["drawdown"], .5)
        self.assertNotIn("basket", sample)
        self.assertEqual(sample["exit_close"], 110)


class BrowserLifecycleTest(TestCase):
    def test_last_tab_shutdown_ignores_old_timers_and_ends_related_worker(self):
        with patch("index_tracking_error.browser_lifecycle.Timer") as timer, \
                patch("index_tracking_error.browser_lifecycle.monotonic", return_value=100):
            lifecycle = BrowserLifecycle(timer.shutdown)
            lifecycle.update("first", "open")
            lifecycle.update("second", "open")
            lifecycle.update("first", "close")
            self.assertEqual(timer.call_args.args[0], 180)
            self.assertEqual(set(lifecycle.pages), {"second"})
            lifecycle.update("second", "close")
            self.assertEqual(timer.call_args.args[0], 5)
            closing = lifecycle.generation
            lifecycle.update("reload", "open")
            lifecycle.stop(closing)
            timer.shutdown.assert_not_called()
            with lifecycle.market_worker(timer.worker):
                lifecycle.update("reload", "close")
                lifecycle.stop(lifecycle.generation)
            timer.worker.kill.assert_called_once_with()
            timer.shutdown.assert_called_once_with()


class SharedDDBTest(TestCase):
    day = "2026-11-20"
    benchmark = "000300.SH"

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database = Path(temporary.name) / "portfolio.sqlite3"
        self.calls = []
        self.app = create_app(self.database, runner=self.runner)
        self.client = self.app.test_client()

    def runner(self, python, mode, arguments, *, on_batch=None):
        self.assertEqual(mode, "ddb")
        self.calls.append(arguments)
        for request in arguments["requests"]:
            on_batch([quote(request["asset"], code, day, 100 + i) for i, day in enumerate(request["days"])
                      for code in request["symbols"]])
        return []

    def basket(self, name, codes):
        basket = self.client.post("/api/baskets", json={"name": name}, headers=AUTH).json["id"]
        contents = excel(("持仓", [["证券代码", "持仓股数"], *[[code, 100] for code in codes]]))
        preview = self.client.post("/api/import/preview", data={"basket": basket, "kind": "holdings",
                                   "file": (BytesIO(contents), "input.xlsx")}, headers=AUTH).json
        saved = self.client.post("/api/import/confirm", json={"basket": basket, "kind": "holdings",
                                  "token": preview["token"], "date": "2026-11-17", "cash": 0}, headers=AUTH)
        self.assertEqual(saved.status_code, 200, saved.json)
        return basket

    def sync(self, basket):
        return self.client.post("/api/quotes/ddb", json={"basket": basket, "day": self.day, "lookback": 4}, headers=AUTH)

    def wait_job(self, response):
        self.assertEqual(response.status_code, 202, response.json)
        deadline = monotonic() + 5
        while monotonic() < deadline:
            job = self.client.get("/api/quotes/ddb/jobs/" + response.json["id"]).json
            if job["stage"] not in ("preparing", "downloading"):
                return job
            sleep(.01)
        self.fail("job did not finish")

    def test_ddb_listing_metadata_and_unknowns(self):
        from unittest.mock import Mock
        session = Mock()
        session.run.return_value = {"S_INFO_WINDCODE": ["a", "b", "b", "c", "d"],
                                    "S_INFO_LISTDATE": ["20260702", "2026-06-26", "2026-06-25", None, "2026-07-02"]}
        self.assertEqual(market.ddb_listings(session, ["a", "b", "c"]), {"a": "2026-07-02"})
        session.run.side_effect = RuntimeError("no permission")
        self.assertEqual(market.ddb_listings(session, ["a"]), {})

    def test_manual_wind_calendar_and_index_only_before_2021(self):
        from .app import historical_sessions
        def runner(python, mode, arguments, **kwargs):
            self.calls.append(mode)
            if mode == "calendar":
                return [str(d) for i in range(365) if (d := date(2019, 1, 1) + timedelta(days=i)).weekday() < 5]
            self.assertEqual(mode, "history")
            self.assertFalse(arguments["stocks"])
            return [quote("index", self.benchmark, d, 100, source="Wind 日终") for d in arguments["days"]]
        self.app.config["MARKET_RUNNER"] = runner
        payload = dict(day="2019-12-31", study_start="2019-12-02")
        job = self.wait_job(self.client.post("/api/quotes/wind-history/jobs", json=payload, headers=AUTH))
        self.assertEqual(job["stage"], "finished", job)
        self.assertEqual(job["remaining"], 0)
        self.assertEqual(self.calls, ["calendar", "history"])
        self.assertEqual(historical_sessions(self.app.config["DDB_CACHE"], "2019-12-02", "2019-12-31")[1], [])

    def test_pre_2021_calendar_download_and_reuse(self):
        from datetime import date
        def runner(python, mode, arguments, *, on_batch=None):
            self.assertEqual(mode, "ddb")
            if arguments.get("calendar_only"):
                self.assertEqual(arguments["days"], ["2020-01-01", "2020-12-31"])
                return [str(d) for i in range(366) if (d := date(2020, 1, 1) + timedelta(days=i)).weekday() < 5]
            return self.runner(python, mode, arguments, on_batch=on_batch)
        self.app.config["MARKET_RUNNER"] = runner
        payload = dict(day="2020-08-21", start="2020-05-01", end="2020-06-01", threshold=5000, months=[1])
        before = self.client.post("/api/drawdown", json=payload, headers=AUTH)
        self.assertTrue(before.json["calendar_needed"])
        job = self.wait_job(self.client.post("/api/quotes/ddb/jobs",
            json=dict(payload, study_start=payload["start"]), headers=AUTH))
        self.assertEqual(job["stage"], "finished", job)
        result = self.client.post("/api/drawdown", json=payload, headers=AUTH).json
        self.assertGreater(result["windows"][0]["index"]["count"], 0)
        self.assertEqual(result["missing"], [])
        self.assertEqual(self.calls[0]["stocks"], [])

    def test_verified_listing_dates_exclude_258_only_before_ipo(self):
        from .app import calendar_days, prepare_download, sync_wind, sync_ddb
        from .ddb_sync import DDBJob
        days = calendar_days("2025-12-12", "2026-12-11")
        codes = ["001248.SZ", "001399.SZ"] + [f"{600000+i}.SH" for i in range(296)]
        cached = [quote("index", self.benchmark, day, 4000) for day in days]
        cached.extend(quote("stock", code, day, 10) for code in codes for day in days
                      if day >= store.PUBLIC_LISTINGS.get(code, ""))
        self.assertEqual((len(days) * 299, len(cached)), (72358, 72100))
        config = self.app.config
        with patch("index_tracking_error.app.cached_closes", return_value=cached), \
             patch.object(store, "market_quotes", return_value=cached):
            wind = DDBJob("test", self.benchmark, "Wind")
            sync_wind(config, self.database, self.benchmark, codes, days, job=wind)
            ddb = sync_ddb(config, self.benchmark, codes, days, force=False, allow_vpn=False, job=None)
        for status in (wind.snapshot(), ddb):
            self.assertEqual((status["excluded"], status["remaining"], status["expected"]), (258, 0, 72100))
            self.assertEqual(sorted(item["count"] for item in status["unlisted"]), [127, 131])
        self.assertFalse(self.calls)
        download, _ = prepare_download(config["DDB_CACHE"], self.benchmark, codes[:2], days, [])
        self.assertEqual(download.pending["stock", codes[0]].intersection({"2026-07-01", "2026-07-02"}), {"2026-07-02"})
        self.assertIn("2026-06-26", download.pending["stock", codes[1]])

    def test_wind_discovers_listing_and_filters_first_request(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from .app import sync_wind
        from .ddb_sync import DDBJob
        code = "600519.SH"
        days = ["2026-11-18", "2026-11-19", "2026-11-20"]
        store.store_quotes(self.app.config["DDB_CACHE"], [quote("index", self.benchmark, d, 100) for d in days])
        wind = Mock()
        wind.start.return_value.ErrorCode = 0
        wind.wss.return_value = SimpleNamespace(ErrorCode=0, Codes=[code], Data=[[date(2026, 11, 19)]])
        wind.wsd.return_value = SimpleNamespace(ErrorCode=0, Fields=["CLOSE"], Data=[[12, 13]], Times=days[1:])
        def runner(python, mode, arguments, *, on_batch, cancel):
            return market.wind_rows(mode, on_batch=on_batch, **arguments)
        self.app.config["MARKET_RUNNER"] = runner
        with patch.dict(sys.modules, {"WindPy": SimpleNamespace(w=wind)}):
            for _ in range(2):
                job = DDBJob("test", self.benchmark, "Wind")
                sync_wind(self.app.config, self.database, self.benchmark, [code], days, job=job)
                self.assertEqual(job.snapshot()["excluded"], 1)
                self.assertEqual(job.snapshot()["remaining"], 0)
        wind.wsd.assert_called_once()
        self.assertEqual(wind.wsd.call_args.args[2], days[1])

    def test_five_year_index_only_download_cache_and_study(self):
        from .app import calendar_days
        start, end = "2021-12-14", "2026-12-11"
        self.assertEqual(len(calendar_days("2022-01-01", "2022-12-31")), 242)
        self.assertEqual(len(calendar_days("2021-01-01", "2021-12-31")), 243)
        days = calendar_days(start, end)
        payload = {"day": end, "study_start": start, "index": "000300.SH"}
        store.store_quotes(self.database, [quote("index", "000300.SH", start, 100, source="Wind 日终")])
        with patch.object(store, "state", side_effect=AssertionError("no holdings")):
            for _ in range(2):
                job = self.wait_job(self.client.post("/api/quotes/ddb/jobs", json=payload, headers=AUTH))
                self.assertEqual(job["stage"], "finished", job)
                self.assertEqual(job["covered"], len(days))
            self.assertEqual(len(self.calls), 1)
            self.assertEqual(self.calls[0]["stocks"], [])
            self.assertEqual(self.calls[0]["requests"][0]["days"], days[1:])
            result = self.client.post("/api/drawdown", json=dict(payload, start=start, end=end,
                threshold=5000, months=[1, 3, 6, 12]), headers=AUTH).json
            self.assertEqual(result["entries"], len(days))
            self.assertEqual(result["missing"], [])
            self.assertTrue(all(w["index"]["count"] + w["pending"] == len(days) for w in result["windows"]))

    def test_wind_exact_gaps_commit_before_cancel_and_resume(self):
        from .app import calendar_days
        days = calendar_days("2026-11-16", "2026-11-20")
        stock = "600519.SH"
        basket = self.basket("补数", [stock])
        store.store_quotes(self.app.config["DDB_CACHE"], [quote("index", "000300.SH", d, 100) for d in days] +
                           [quote("stock", stock, days[2], 20)])
        entered = Event()
        def runner(python, mode, arguments, *, on_batch, cancel):
            self.calls.append(arguments["requests"])
            item = arguments["requests"][0]
            on_batch({"current": stock, "last": item["last"], "rows": [
                quote("stock", stock, d, 10, source="Wind 日终") for d in item["days"]]})
            if not item["last"]:
                entered.set()
                cancel.wait(3)
        self.app.config["MARKET_RUNNER"] = runner
        payload = {"day": days[-1], "since": days[0], "basket": basket}
        path = "/api/quotes/wind-history/jobs"
        job = self.client.post(path, json=payload, headers=AUTH)
        self.assertTrue(entered.wait(2))
        stopped = self.client.post(path + "/" + job.json["id"] + "/stop", headers=AUTH)
        self.assertEqual(stopped.json["downloaded"], 2)
        self.assertEqual(self.wait_job(job)["stage"], "paused")
        resumed = self.wait_job(self.client.post(path, json=payload, headers=AUTH))
        self.assertEqual([item["days"] for item in self.calls[0]], [days[:2], days[3:]])
        self.assertEqual(self.calls[1], self.calls[0][1:])
        self.assertEqual((resumed["completed"], resumed["remaining"]), (1, 0))
        self.wait_job(self.client.post(path, json=payload, headers=AUTH))
        self.assertEqual(len(self.calls), 2)

    def test_overlapping_baskets_reuse_index_and_stock_and_only_query_the_new_stock(self):
        first = self.basket("第一篮子", ["600519.SH", "000333.SZ"])
        second = self.basket("第二篮子", ["600519.SH", "512000.SH"])
        initial = self.sync(first).json
        self.assertEqual(initial["downloaded"], initial["expected"])
        following = self.sync(second).json
        requests = self.calls[-1]["requests"]
        self.assertEqual([(item["asset"], item["symbols"]) for item in requests], [("stock", ["512000.SH"])])
        self.assertEqual(following["downloaded"], len(requests[0]["days"]))
        self.assertEqual(following["reused"], following["downloaded"] * 2)
        self.assertEqual(following["remaining"], 0)
        self.assertEqual(self.sync(second).json["downloaded"], 0)
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(self.app.config["DDB_CACHE"].is_file())
        self.assertEqual(self.client.get(f"/api/dashboard?basket={second}&day={self.day}").json["valued_day"], self.day)
        reopened = create_app(self.database, runner=self.runner).test_client()
        reused = reopened.post("/api/quotes/ddb", json={"basket": second, "day": self.day, "lookback": 4}, headers=AUTH)
        self.assertEqual(reused.json["reused"], following["expected"])
        self.assertEqual(len(self.calls), 2)

    def test_legacy_root_and_archived_basket_ddb_quotes_are_migrated_without_wind(self):
        first = self.basket("旧篮子", ["600519.SH"])
        old = store.basket_database(self.database, first)
        cache = self.app.config["DDB_CACHE"]
        # A first upgrade sees the older ledger files before it has marked them migrated.
        with store.transaction(cache, update=True) as db:
            db.execute("delete from preferences")
        store.store_quotes(self.database, [quote("index", self.benchmark, self.day, 4000)])
        store.store_quotes(old, [quote("stock", "600519.SH", self.day, 100),
                                 quote("stock", "000333.SZ", self.day, 12, source="Wind 日终")])
        store.archive_basket(self.database, first)
        new_app = create_app(self.database, runner=self.runner)
        self.assertEqual({row["symbol"] for row in store.market_quotes(new_app.config["DDB_CACHE"], self.benchmark,
                         ["600519.SH", "000333.SZ"], self.day)}, {self.benchmark, "600519.SH"})
        self.assertTrue(all("Wind" not in row["source"] for row in store.market_quotes(cache, self.benchmark,
                        ["600519.SH", "000333.SZ"], self.day)))
        self.assertEqual(len(store.state(old, self.benchmark, self.day)["quotes"]), 2)

    def test_async_pause_and_retry_keep_committed_quotes(self):
        first_batch = Event()
        finish = Event()

        def interrupted(python, mode, arguments, *, on_batch):
            day = arguments["requests"][0]["days"][0]
            on_batch([quote("index", self.benchmark, day, 4000)])
            first_batch.set()
            if not finish.wait(3):
                raise AssertionError("test did not release worker")
            raise market.DDBSyncPaused("测试期间没有收到新的有效日线")

        basket = self.basket("进度篮子", ["600519.SH"])
        self.app.config["MARKET_RUNNER"] = interrupted
        started = self.client.post("/api/quotes/ddb/jobs", json={"basket": basket, "day": self.day, "lookback": 4},
                                   headers=AUTH)
        self.assertEqual(started.status_code, 202, started.json)
        path = "/api/quotes/ddb/jobs/" + started.json["id"]
        try:
            self.assertTrue(first_batch.wait(3))
            running = self.client.get(path).json
            self.assertEqual((running["stage"], running["downloaded"], running["reused"]), ("downloading", 1, 0))
            self.assertEqual(running["remaining"], running["expected"] - 1)
            self.assertEqual(running["remaining"], sum(row["count"] for row in self.client.get(path + "/missing").json["rows"]))
            self.assertEqual(self.sync(basket).status_code, 400)
        finally:
            finish.set()
        deadline = monotonic() + 3
        while self.client.get(path).json["stage"] == "downloading" and monotonic() < deadline:
            sleep(.01)
        paused = self.client.get(path).json
        self.assertEqual((paused["stage"], paused["downloaded"], paused["error"]),
                         ("paused", 1, "测试期间没有收到新的有效日线"))
        self.app.config["MARKET_RUNNER"] = self.runner
        retried = self.sync(basket).json
        self.assertEqual((retried["reused"], retried["downloaded"], retried["remaining"]), (1, paused["remaining"], 0))
        index_request = next(item for item in self.calls[-1]["requests"] if item["asset"] == "index")
        self.assertEqual(index_request["days"], paused["index_missing"])


class TrackingMathTest(TestCase):
    def test_tracking_uses_sample_std_and_excludes_intraday_quotes_and_gaps(self):
        days = [(date(2026, 10, 13) + timedelta(days=i)).isoformat() for i in range(22)]
        stock, index = "600519.SH", "000300.SH"
        data = {"snapshots": [{"day": days[0], "cash": 0, "rows": [{"symbol": stock, "quantity": 100}]}],
                "trades": [], "quotes": []}
        deviations = []
        close = 100
        for i, day in enumerate(days):
            if i:
                change = (-1) ** i * 0.002 + 0.0002
                close *= 1 + change
                deviations.append(change)
            data["quotes"].extend((quote("stock", stock, day, close), quote("index", index, day, 4000)))
        data["quotes"].append(quote("stock", stock, days[-1], 300, source="Wind 实时"))
        rows = analytics.simulation(data, index, days, days[-1])
        result = analytics.metrics(rows, 20)
        self.assertEqual(result["quality"], "正式")
        self.assertAlmostEqual(result["te"], stdev(deviations[-20:]) * sqrt(252))
        data["quotes"] = [row for row in data["quotes"] if row["day"] != days[-2]]
        rows = analytics.simulation(data, index, days, days[-1])
        self.assertIsNone(rows[-1]["active"])
        self.assertIsNone(analytics.metrics(rows, 20)["te"])

    def test_missing_trade_price_and_later_cash_reconciliation_preserve_returns(self):
        days = ["2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20"]
        stock, index = "600519.SH", "000300.SH"
        data = {
            "snapshots": [
                {"day": days[0], "cash": 2000, "rows": [{"symbol": stock, "quantity": 100}]},
                {"day": days[2], "cash": 950, "rows": [{"symbol": stock, "quantity": 200}]},
            ],
            "trades": [{"date": days[1], "trade_id": "A", "symbol": stock, "quantity": 100, "fee": 0, "side": "buy"}],
            "quotes": [row for day in days for row in (
                quote("stock", stock, day, 10, opened=10), quote("index", index, day, 4000))],
        }
        rows = analytics.simulation(data, index, days, days[-1])
        self.assertEqual(rows[1]["quality"], "估算")
        self.assertIn("缺成交价，采用收盘价计算", rows[1]["issues"])
        self.assertEqual(rows[2]["quality"], "估算")
        self.assertIn("现金差额按收盘资金变动处理", rows[2]["issues"])
        self.assertAlmostEqual(rows[2]["active"], 0)
        self.assertEqual(rows[2]["equity"], 2950)
        self.assertEqual(rows[3]["quality"], "估算")
        self.assertTrue(rows[3]["reconciled"])


class MarketRoutingTest(TestCase):
    def test_worker_stream_reads_each_batch_and_retains_it_on_source_error(self):
        script = ("import json, sys; assert json.load(sys.stdin)['stream_batches']; "
                  "print('SDK banner', flush=True); print('TRACK_BATCH [{\"close\":10}]', flush=True); "
                  "print('TRACK_RESULT {\"error\":\"source\"}', flush=True)")
        batches = []
        with subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True, encoding="utf8") as process:
            payload = market.stream_worker(process, {}, batches.append, timeout=5)
        self.assertEqual(payload, {"error": "source"})
        self.assertEqual(batches, [[{"close": 10}]])

    def test_ddb_empty_batches_do_not_keep_a_stalled_worker_alive(self):
        script = """
import json, sys, time
json.load(sys.stdin)
time.sleep(.25)
print('TRACK_QUERY {}', flush=True)
print('TRACK_BATCH [{"close":10}]', flush=True)
for _ in range(60):
    print('TRACK_BATCH []', flush=True)
    time.sleep(.03)
"""
        saved = []

        def save(rows):
            saved.extend(rows)
            return len(rows)

        with subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True, encoding="utf8") as process:
            with self.assertRaisesRegex(market.DDBSyncPaused, "未收到新的有效日线"):
                market.stream_worker(process, {}, save, timeout=5, query_idle=.2)
        self.assertEqual(saved, [{"close": 10}])
        self.assertIsNotNone(process.returncode)

    def test_wind_stall_or_cancel_terminates_worker(self):
        for stop in (False, True):
            cancel = Event()
            if stop:
                cancel.set()
            with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:
                with self.assertRaisesRegex(market.DDBSyncPaused, "停止" if stop else "Wind 超时"):
                    market.stream_worker(process, {}, len, timeout=3, query_idle=.2, cancel=cancel)
                self.assertIsNotNone(process.poll())

    def test_wind_stream_reports_invalid_close_and_provider_error(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        wind = Mock()
        wind.start.return_value.ErrorCode = 0
        days = ["2026-11-19", "2026-11-20"]
        wind.wsd.side_effect = [SimpleNamespace(ErrorCode=0, Fields=["CLOSE"], Data=[[10, None]], Times=days),
                                SimpleNamespace(ErrorCode=-42)]
        messages = []
        codes = ["600519.SH", "000001.SZ"]
        requests = [{"asset": "stock", "symbol": code, "days": days, "last": True} for code in codes]
        with patch.dict(sys.modules, {"WindPy": SimpleNamespace(w=wind)}):
            market.wind_rows("history", "000300.SH", codes, days, requests, messages.append)
        self.assertEqual(len(messages), 4)
        self.assertIn(codes[0], messages[0]["current"])
        self.assertEqual(messages[1]["rows"][0]["close"], 10)
        self.assertIn("未返回 1 条", messages[1]["error"])
        self.assertIn("-42", messages[3]["error"])
        wind.stop.assert_called_once()

    def test_a_new_valid_batch_extends_the_ddb_query_deadline(self):
        script = """
import json, sys, time
json.load(sys.stdin)
print('TRACK_QUERY {}', flush=True)
time.sleep(.36)
print('TRACK_BATCH [{}]', flush=True)
time.sleep(.36)
print('TRACK_RESULT {"rows":[]}', flush=True)
"""
        with subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True, encoding="utf8") as process:
            payload = market.stream_worker(process, {}, len, timeout=5, query_idle=.65)
        self.assertEqual(payload, {"rows": []})

    def test_stock_uses_pkey_for_recent_dates_and_keeps_the_legacy_history(self):
        groups = list(market.grouped_dates("stock", "600519.SH", ["2026-11-09", "2026-11-10", "2026-12-08"]))
        self.assertEqual([(plan["db"], plan["table"], days) for plan, days in groups], [
            ("dfs://ods_tsdb_m_wind", "ashareeodprices", ["2026-11-09"]),
            ("dfs://ods_pkey_y_wind", "ashareeodprices", ["2026-11-10", "2026-12-08"]),
        ])

    def test_ddb_multiple_revisions_use_the_latest_and_refuse_conflicting_ties(self):
        code, day = "600519.SH", "2026-12-08"
        row = {"symbol": code, "trade_date": day, "open": 10.0, "close": 11.0, "reference": 9.0,
               "revision": "2026-12-08 15:30:00", "operation": "I"}
        newer = {**row, "revision": "2026-12-08 16:00:00", "close": 12.0, "operation": "U"}
        self.assertEqual(market.verified_daily_rows([newer, row, newer], [code], [day]),
                         [(code, day, (10, 12, 9))])
        self.assertEqual(market.verified_daily_rows([row, {**newer, "operation": "D"}], [code], [day]), [])
        with self.assertRaisesRegex(ValueError, "修订有冲突"):
            market.verified_daily_rows([newer, {**newer, "close": 13.0}], [code], [day])

    def test_etf_uses_the_fund_daily_table(self):
        self.assertEqual(market.instrument_type("512000.SH"), "etf")
        self.assertEqual(market.instrument_type("159915.SZ"), "etf")
        self.assertEqual(market.instrument_type("600519.SH"), "stock")
        source, _ = next(iter(market.grouped_dates("etf", "512000.SH", ["2026-12-09"])))
        self.assertEqual(source["table"], "chinaclosedfundeodprice")

    def test_click_can_use_saved_vpn_after_a_network_failure(self):
        from dashboard.marketdata.history_maintenance import CredentialsUnavailable, DDBConnectionError
        profile = Path("ddb-fixture.local.json")
        with TemporaryDirectory() as tmp:
            vpn = Path(tmp) / "vpn.local.json"
            vpn.touch()
            with patch("dashboard.marketdata.history_maintenance.open_direct",
                       side_effect=[DDBConnectionError("tcp"), "connected"]) as direct, \
                 patch("index_strategy.history.credentials.load_config",
                       return_value={"host": "ddb.example.test", "port": 8904, "enable_ssl": True}), \
                 patch("dashboard.marketdata.ddb_vpn.ensure_connected") as login:
                self.assertEqual(market.connect_ddb(profile, None, vpn), "connected")
                self.assertEqual(direct.call_count, 2)
                self.assertEqual(login.call_args.args, (
                    {"host": "ddb.example.test", "port": 8904, "enable_ssl": True}, vpn, vpn))
            with patch("dashboard.marketdata.history_maintenance.open_direct", side_effect=CredentialsUnavailable), \
                 patch("dashboard.marketdata.ddb_vpn.ensure_connected") as login:
                with self.assertRaises(CredentialsUnavailable):
                    market.connect_ddb(profile, None, vpn)
                login.assert_not_called()


class ConnectionSettingsTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve()
        self.calls = []
        self.sealed = {}

    def runner(self, python, mode, arguments, *, on_batch=None, cancel=None):
        self.calls.append((mode, arguments))
        return [quote("index", arguments["benchmark"], arguments["days"][-1], 4000)]

    def fake_protect(self, path, value):
        self.sealed[path.name] = value.copy()
        metadata = {key: item for key, item in value.items() if key not in ("id", "username", "password")}
        metadata["protected_credentials"] = {"scheme": connection_settings.PROTECTED_SCHEME, "data": "test-opaque-blob"}
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(metadata), encoding="utf8")

    def test_credentials_are_write_only_and_ddb_sync_uses_the_saved_endpoint(self):
        app = create_app(self.path / "portfolio.sqlite3", runner=self.runner)
        client = app.test_client()
        payload = {"account": "fixture-user", "password": "fixture-password", "host": "db.example.test", "port": 8905}
        with patch.object(connection_settings, "save_config", side_effect=self.fake_protect):
            self.assertEqual(client.post("/api/connections/ddb", json=payload, headers=AUTH).status_code, 200)
            self.assertEqual(client.post("/api/connections/vpn", json=payload, headers=AUTH).status_code, 200)
        self.assertFalse(self.calls)
        state = client.get("/api/connections")
        self.assertEqual(state.json["ddb"]["source"], "saved")
        self.assertEqual(state.json["ddb"]["host"], "db.example.test")
        self.assertTrue(state.json["vpn"]["saved"])
        for secret in (b"fixture-user", b"fixture-password", b"test-opaque-blob"):
            self.assertNotIn(secret, state.data)
        self.assertEqual(self.sealed["ddb.connection.local.json"]["password"], "fixture-password")
        vpn = self.sealed["vpn.connection.local.json"]
        self.assertEqual(vpn["url"], vpn["endpoint"])
        self.assertEqual(len(vpn["certificate_sha256"]), 64)
        self.assertEqual(client.post("/api/quotes/ddb", json={"day": "2026-11-20"}, headers=AUTH).status_code, 200)
        mode, args = self.calls[-1]
        self.assertEqual(mode, "ddb")
        self.assertTrue(args["profile_endpoint"])
        self.assertEqual(Path(args["profile"]), self.path / "connections/ddb.connection.local.json")
        self.assertEqual(Path(args["vpn_profile"]), self.path / "connections/vpn.connection.local.json")
        self.assertNotIn("password", args)

    def test_explicit_override_and_validation_preserve_the_running_configuration(self):
        external = self.path / "launch-profile.local.json"
        external.write_text('{"host":"existing.example.test","port":8904}', encoding="utf8")
        app = create_app(self.path / "portfolio.sqlite3", ddb_profile=external, runner=self.runner)
        client = app.test_client()
        payload = {"account": "fixture-user", "password": "fixture-password", "host": "db.example.test", "port": 8905}
        with patch.object(connection_settings, "save_config", side_effect=self.fake_protect):
            invalid_origin = {**AUTH, "Origin": "https://other.example.test"}
            self.assertEqual(client.post("/api/connections/ddb", json=payload, headers=invalid_origin).status_code, 403)
            self.assertEqual(client.post("/api/connections/ddb", json={**payload, "password": ""}, headers=AUTH).status_code, 400)
            self.assertEqual(client.post("/api/connections/ddb", json={**payload, "port": 0}, headers=AUTH).status_code, 400)
            self.assertFalse(self.sealed)
            response = client.post("/api/connections/ddb", json=payload, headers=AUTH)
        self.assertEqual(response.json["ddb"]["source"], "explicit")
        self.assertTrue(response.json["ddb"]["saved"])
        client.post("/api/quotes/ddb", json={"day": "2026-11-20"}, headers=AUTH)
        self.assertEqual(Path(self.calls[-1][1]["profile"]), external)

    def test_saved_wind_python_is_used_only_on_a_manual_request(self):
        app = create_app(self.path / "portfolio.sqlite3", runner=self.runner)
        client = app.test_client()
        result = client.post("/api/connections/wind", json={"python": sys.executable}, headers=AUTH)
        self.assertEqual(result.status_code, 200, result.json)
        self.assertTrue(result.json["wind"]["saved"])
        self.assertFalse(self.calls)
        result = client.post("/api/quotes/wind-history", json={"day": "2026-11-20", "since": "2026-11-19"}, headers=AUTH)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.calls[0][0], "history")
        self.assertNotIn("vpn_profile", self.calls[0][1])


class BasketVersionTest(TestCase):
    def test_independent_baskets_and_moving_an_import_replaces_the_old_date(self):
        with TemporaryDirectory() as tmp:
            app = create_app(Path(tmp) / "portfolio.sqlite3")
            client = app.test_client()
            created = client.post("/api/baskets", json={"name": "另一个篮子", "index": "000905.SH"}, headers=AUTH)
            self.assertEqual(created.status_code, 201)
            basket = created.json["id"]
            workbook = excel(("持仓", [["证券代码", "股数"], [600519, 100]]))
            preview = client.post("/api/import/preview",
                                  data={"basket": basket, "kind": "holdings", "file": (BytesIO(workbook), "input.xlsx")},
                                  headers=AUTH).json
            confirmation = {"kind": "holdings", "date": "2026-11-17", "token": preview["token"]}
            self.assertEqual(client.post("/api/import/confirm", json=confirmation, headers=AUTH).status_code, 400)
            self.assertEqual(client.post("/api/import/confirm", json={**confirmation, "basket": basket}, headers=AUTH).status_code, 200)
            path = f"/api/dashboard?basket={basket}&day=2026-11-20"
            first = client.get(path).json
            self.assertEqual(first["benchmark"], "000905.SH")
            self.assertEqual(first["holdings"]["day"], "2026-11-17")
            self.assertIsNone(client.get("/api/dashboard?day=2026-11-20").json["holdings"])
            correction = excel(("持仓", [["证券代码", "股数"], [600519, 200]]))
            staged = client.post("/api/import/preview", data={"basket": basket, "kind": "holdings",
                                 "replace_id": first["imports"][0]["id"], "file": (BytesIO(correction), "revised.xlsx")},
                                 headers=AUTH).json
            self.assertEqual(client.post("/api/import/confirm", json={**confirmation, "basket": basket,
                                         "date": "2026-11-19", "token": staged["token"]}, headers=AUTH).status_code, 200)
            self.assertIsNone(client.get(f"/api/dashboard?basket={basket}&day=2026-11-18").json["holdings"])
            revised = client.get(path).json
            self.assertEqual(revised["basket"]["rows"][0]["held"], 200)
            self.assertTrue(revised["imports"][1]["superseded_by"])
            client.post("/api/coverage", json={"basket": basket, "lookback": 90}, headers=AUTH)
            self.assertEqual(client.get(path).json["lookback"], 90)
            self.assertEqual(client.get("/api/dashboard?day=2026-11-20").json["lookback"], 365)


class ReplayAndCloseRebalanceTest(TestCase):
    def test_calendar_window_is_inclusive_with_one_prior_trading_close(self):
        start, days = window_days("2026-12-08", 365)
        self.assertEqual(start, "2025-12-09")
        self.assertEqual(days[:2], ["2025-12-08", "2025-12-09"])
        self.assertEqual(days[-1], "2026-12-08")

    def test_historical_weights_stay_fixed_and_missing_quotes_do_not_renormalize(self):
        days = ["2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"]
        stock_a, stock_b, index = "600519.SH", "600036.SH", "000300.SH"
        data = {
            "snapshots": [{"day": "2026-12-09", "cash": None,
                           "rows": [{"symbol": stock_a, "quantity": 100}, {"symbol": stock_b, "quantity": 100}]}],
            "trades": [],
            "quotes": [row for i, day in enumerate(days) for row in (
                quote("stock", stock_a, day, (20, 20, 25, 30)[i]),
                quote("stock", stock_b, day, (20, 10, 10, 10)[i]),
                quote("index", index, day, 4000),
            )],
        }
        replay = analytics.history_replay(data, index, days, days[1], days[-1])
        rows = replay["daily"]
        self.assertEqual(replay["weights"], [(stock_a, .75), (stock_b, .25)])
        self.assertAlmostEqual(rows[0]["portfolio"], -.125)
        self.assertAlmostEqual(rows[1]["portfolio"], .1875)
        self.assertAlmostEqual(replay["te"], stdev([-.125, .1875, .15]) * sqrt(252))
        data["quotes"] = [row for row in data["quotes"] if row["symbol"] != stock_b or row["day"] != days[0]]
        incomplete = analytics.history_replay(data, index, days, days[1], days[-1])
        self.assertEqual(incomplete["samples"], 2)
        self.assertIsNone(incomplete["daily"][0]["active"])
        self.assertIsNone(incomplete["excess"])

    def test_end_of_day_snapshot_rebalance_attributes_returns_to_prior_holdings(self):
        days = ["2026-12-04", "2026-12-07", "2026-12-08"]
        sold, bought, index = "600519.SH", "600036.SH", "000300.SH"
        data = {
            "snapshots": [
                {"day": days[0], "cash": 0, "rows": [{"symbol": sold, "quantity": 100}]},
                {"day": days[1], "cash": None, "rows": [{"symbol": bought, "quantity": 200}]},
            ],
            "trades": [],
            "quotes": [row for i, day in enumerate(days) for row in (
                quote("stock", sold, day, (10, 11, 12)[i], opened=5),
                quote("stock", bought, day, (19, 20, 21)[i], opened=50),
                quote("index", index, day, 4000),
            )],
            "weights": None, "blacklist": None,
        }
        rows = analytics.simulation(data, index, days, None)
        self.assertEqual(rows[1]["quality"], "收盘调仓估算")
        self.assertEqual(rows[1]["close_rebalance"], 2)
        self.assertAlmostEqual(rows[1]["portfolio"], .1)
        self.assertAlmostEqual(rows[2]["portfolio"], .05)
        initial = {**data, "snapshots": [data["snapshots"][0]]}
        self.assertEqual(analytics.basket(initial, 1000, days[0], rounded=False)["rows"][0]["opening"], 10)

    def test_small_positions_carry_prior_close_and_index_gaps_block_relative_metrics(self):
        days = ["2026-12-04", "2026-12-07", "2026-12-08"]
        stock, small, index = "600519.SH", "512000.SH", "000300.SH"
        data = {"snapshots": [{"day": days[0], "cash": 0, "rows": [
            {"symbol": stock, "quantity": 100}, {"symbol": small, "quantity": 1}]}],
            "trades": [], "quotes": [
                quote("stock", stock, days[0], 100), quote("stock", stock, days[1], 102),
                quote("stock", stock, days[2], 103), quote("stock", small, days[0], 5),
                quote("stock", small, days[2], 5.5),
                *[quote("index", index, day, price) for day, price in zip(days, [4000, 4010, 4020], strict=True)]
            ]}
        rows = analytics.simulation(data, index, days, "")
        self.assertEqual(rows[1]["carried"], [small])
        self.assertAlmostEqual(rows[1]["portfolio"], 10205 / 10005 - 1)
        summary = analytics.actual_window(rows, days[0], days[-1])
        self.assertAlmostEqual(summary["portfolio_return"], 10305.5 / 10005 - 1)
        self.assertAlmostEqual(summary["excess"], summary["portfolio_return"] - (4020 / 4000 - 1))
        self.assertIsNotNone(summary["te"])
        replay = analytics.history_replay(data, index, days, days[1], days[-1])
        self.assertEqual(replay["carry_days"], 1)
        data["quotes"] = [row for row in data["quotes"] if row["asset"] != "index" or row["day"] != days[1]]
        summary = analytics.actual_window(analytics.simulation(data, index, days, ""), days[0], days[-1])
        self.assertEqual(summary["index_gaps"], days[1:])
        self.assertIsNone(summary["te"])
        self.assertIsNone(summary["excess"])
        self.assertIsNotNone(summary["portfolio_return"])

    def test_strict_three_percent_combines_missing_securities_without_diluting_by_cash(self):
        days = ["2026-12-04", "2026-12-07", "2026-12-08"]
        main, first, second, index = "600519.SH", "512000.SH", "000333.SZ", "000300.SH"
        for missing_total in (29, 30, 31):
            with self.subTest(missing_total=missing_total):
                data = {"snapshots": [{"day": days[0], "cash": 50000, "rows": [
                    {"symbol": main, "quantity": 1000 - missing_total},
                    {"symbol": first, "quantity": 15}, {"symbol": second, "quantity": missing_total - 15},
                ]}], "trades": [], "quotes": [
                    *[quote("stock", main, day, 1) for day in days],
                    *[quote("stock", code, day, 1) for code in (first, second) for day in (days[0], days[2])],
                    *[quote("index", index, day, price) for day, price in zip(days, [4000, 4010, 4011], strict=True)],
                ]}
                actual = analytics.simulation(data, index, days, "")
                replay = analytics.history_replay(data, index, days, days[1], days[-1])
                if missing_total < 30:
                    self.assertEqual(actual[1]["portfolio"], 0)
                    self.assertIn("2.90%", actual[1]["issues"][0])
                    self.assertIsNotNone(analytics.actual_window(actual, days[1], days[-1])["te"])
                    self.assertIsNotNone(replay["te"])
                    self.assertEqual(replay["carry_days"], 1)
                else:
                    self.assertIsNone(actual[1]["portfolio"])
                    self.assertIsNone(replay["daily"][0]["portfolio"])
                    self.assertIn("达到 3% 上限", actual[1]["issues"][0])
                    self.assertIn("达到 3% 上限", replay["daily"][0]["issues"][0])
        data["quotes"] = [row for row in data["quotes"] if row["symbol"] != first or row["day"] != days[0]]
        replay = analytics.history_replay(data, index, days, days[1], days[-1])
        self.assertIsNone(replay["daily"][0]["portfolio"])
        self.assertFalse(replay["daily"][0]["carried"])

    def test_missing_weight_uses_remaining_shares_after_a_priced_sale(self):
        days = ["2026-12-07", "2026-12-08"]
        main, small, index = "600519.SH", "512000.SH", "000300.SH"
        data = {"snapshots": [{"day": days[0], "cash": 0, "rows": [
            {"symbol": main, "quantity": 950}, {"symbol": small, "quantity": 50},
        ]}], "trades": [{"date": days[1], "symbol": small, "side": "sell", "quantity": 30, "price": 1, "fee": 0}],
            "quotes": [quote("stock", small, days[0], 1), *[quote("stock", main, day, 1) for day in days],
                       *[quote("index", index, day, 4000) for day in days]]}
        result = analytics.simulation(data, index, days, "")[1]
        self.assertEqual(result["carried"], [small])
        self.assertAlmostEqual(result["portfolio"], 0)
        data["trades"] = []
        data["snapshots"].append({"day": days[1], "cash": None, "rows": [
            {"symbol": main, "quantity": 950}, {"symbol": small, "quantity": 20},
        ]})
        result = analytics.simulation(data, index, days, "")[1]
        self.assertFalse(result["carried"])
        self.assertIsNone(result["portfolio"])

    def test_late_actual_trades_reprice_a_previously_estimated_rebalance(self):
        days = ["2026-12-04", "2026-12-07"]
        sold, bought, index = "600519.SH", "512000.SH", "000300.SH"
        data = {"snapshots": [
            {"day": days[0], "cash": 0, "rows": [{"symbol": sold, "quantity": 100}]},
            {"day": days[1], "cash": None, "rows": [{"symbol": bought, "quantity": 100}]},
        ], "trades": [], "quotes": [
            quote("stock", sold, days[0], 10), quote("stock", sold, days[1], 11),
            quote("stock", bought, days[1], 10), *[quote("index", index, day, 4000) for day in days],
        ]}
        estimated = analytics.simulation(data, index, days, "")[-1]
        self.assertAlmostEqual(estimated["portfolio"], 0.10)
        data["trades"] = [
            {"date": days[1], "symbol": sold, "side": "sell", "quantity": 100, "price": 10.5, "fee": 1},
            {"date": days[1], "symbol": bought, "side": "buy", "quantity": 100, "price": 9.9, "fee": 1},
        ]
        repriced = analytics.simulation(data, index, days, "")[-1]
        self.assertAlmostEqual(repriced["portfolio"], .058)
        self.assertEqual(repriced["quality"], "正式")
        self.assertEqual(repriced["calculation"], "采用实际成交价和收盘价计算")
        self.assertNotIn("等待", "".join(repriced["issues"]))

    def test_reference_adjustment_continues_the_portfolio_instead_of_stopping_it(self):
        days = ["2026-12-04", "2026-12-07"]
        code, index = "600519.SH", "000300.SH"
        data = {"snapshots": [{"day": days[0], "cash": 0, "rows": [{"symbol": code, "quantity": 100}]}],
                "trades": [], "quotes": [
                    quote("stock", code, days[0], 10),
                    {**quote("stock", code, days[1], 9.2), "reference": 9},
                    *[quote("index", index, day, 4000) for day in days],
                ]}
        day = analytics.simulation(data, index, days, "")[-1]
        self.assertAlmostEqual(day["portfolio"], 9.2 / 9 - 1)
        self.assertIn("按行情昨收口径衔接", day["issues"][0])
