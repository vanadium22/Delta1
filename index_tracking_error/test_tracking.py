from datetime import date, timedelta
from io import BytesIO
import json
from math import sqrt
from pathlib import Path
from statistics import stdev
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from openpyxl import Workbook

from . import analytics, connection_settings, market
from .app import create_app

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
