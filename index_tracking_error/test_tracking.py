from datetime import date, timedelta
from io import BytesIO
import json
from math import sqrt
from pathlib import Path
import sys
from statistics import stdev
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from openpyxl import Workbook

from . import analytics, connection_settings, market
from .app import create_app
from .app import window_days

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

    def runner(self, python, mode, arguments):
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

    def test_missing_trade_price_marks_estimated_and_snapshot_reanchors(self):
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
        self.assertEqual(rows[2]["quality"], "基准")
        self.assertIsNone(rows[2]["active"])
        self.assertEqual(rows[3]["quality"], "正式")


class MarketRoutingTest(TestCase):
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


class ConnectionSettingsTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve()
        self.calls = []
        self.sealed = {}

    def runner(self, python, mode, arguments):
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
