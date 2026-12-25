from math import sqrt
from statistics import stdev
import unittest
from unittest.mock import Mock, patch
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from . import oci_daily as daily


class DailyTest(unittest.TestCase):
    @patch.object(daily.ddb_vpn, "ensure_connected")
    def test_history_and_actual(self, vpn):
        launches = []
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            book = dict(positions={"600000.SH": 100}, cost=1000, day="2026-12-23")
            def runner(python, mode, args, **kwargs):
                self.assertEqual(mode, "ddb")
                launches.append(args["days"])
                self.assertEqual(vpn.call_count, len(launches))
                self.assertNotIn("vpn_profile", args)
                return [dict(day=d, asset=a, symbol=s, close=100 if a == "index" else
                             10 + int(d[-2:])/100, source="DDB test", reference=None, open=10)
                        for d in args["days"] for a, s in [("index", daily.INDEX), ("stock", "600000.SH")]]
            config = daily.app.create_app(root/"test.sqlite3", runner=runner).config
            for dt in ("2026-12-23 16:00", "2026-12-24 09:10", "2026-12-25 09:10"):
                now = datetime.fromisoformat(dt)
                days, quotes = daily.download(book, now, config)
                result = daily.report(book, days, quotes, now, "user@example.com", root)
                mail = result["mail"]
                markup = mail["html_body"]
                self.assertEqual(markup.count("<td "), 3)
                for title in ("年化跟踪误差", "实盘累计收益", "上一交易日收益"):
                    self.assertLess(markup.index(title), markup.index("<img"))
                cards = markup.split("</table>")[0].split("<td ")[1:]
                self.assertEqual("待更新" in cards[1].split("</div>")[0], dt[:10] == book["day"])
                self.assertEqual("待更新" in cards[2].split("</div>")[0], dt[:10] < "2026-12-25")
                if dt.startswith("2026-12-25"):
                    self.assertIn("+2.400%", cards[1])
                    self.assertIn("+0.098%", cards[2])
                    self.assertIn("累计超额 +2.400%", cards[1])
                    self.assertIn("2026-12-24", cards[2])
                self.assertTrue(days[-1] < dt[:10])
                expected = {"history@oci"}
                if dt.startswith("2026-12-25"):
                    expected.add("returns@oci")
                self.assertEqual({item["content_id"] for item in mail["attachments"]}, expected)
                self.assertEqual("自成交以来" in mail["body"], dt[:10] > book["day"])
                if dt[:10] == book["day"]:
                    self.assertIn("历史模拟", mail["subject"])
                    self.assertIn("2026-12-22", mail["body"])
                    self.assertNotIn("实盘", mail["body"])
                prices = [10 + int(d[-2:])/100 for d in days[-len(daily.app.window_days(days[-1], 365)[1]):]]
                te = sqrt(252) * stdev(b/a - 1 for a, b in zip(prices, prices[1:]))
                self.assertIn(f"历史年化跟踪误差 {te:.3%}", mail["body"])
                self.assertNotIn("样本不足", mail["body"])
                if dt[:10] > book["day"]:
                    self.assertIn("+2.300%", mail["body"])
                self.assertEqual("当日组合" in mail["body"], dt.startswith("2026-12-25"))
                self.assertTrue((root/"oci-history.png").read_bytes().startswith(b"\x89PNG"))
                delayed = daily.report(book, days, [q for q in quotes if q["day"] != days[-1]],
                                       now, "user@example.com", root)["mail"]
                self.assertIn(days[-2], delayed["subject"])
                self.assertIn(days[-1] + " 缺数据", delayed["body"])
                self.assertEqual([a["content_id"] for a in delayed["attachments"]], ["history@oci"])
                empty = daily.report(book, days, [], now, "user@example.com", root)["mail"]
                self.assertIn("缺数据", empty["subject"])
                self.assertEqual(empty["html_body"].count(">待更新</div>"), 3)
                self.assertIn(">待更新</div>", delayed["html_body"].split("<td ")[3])

    def test_negative_flat_and_delayed(self):
        self.assertIn("#08734F", daily.metric_card("收益", -.01, "", []))
        self.assertIn("#BB3038", daily.metric_card("收益", .01, "", []))
        self.assertIn(">0.000%</div>", daily.metric_card("收益", 0, "", []))
        stale = dict(day="2026-12-23", equity=98, active=.01)
        markup = daily.summary_html(dict(cost=100, positions={}), stale["day"], "2026-12-24",
                                    [stale], dict(te=.03, samples=240), [])
        self.assertIn(">3.000%</div>", markup)
        self.assertIn(">-2.000%</div>", markup)
        self.assertIn(">待更新</div>", markup.split("<td ")[3])

    def test_default_vpn_before_worker_and_no_direct_retry(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            shared = root/"project/dolphindb_data/localsetting"
            shared.mkdir(parents=True)
            files = (shared/"sslvpn.json", shared/"sslvpn.trust.local.json")
            for path in files:
                path.touch()
            profile = root/"ddb.json"
            profile.write_text('{"host":"test.example","port":8904}')
            args = dict(profile=str(profile), profile_endpoint=True, calendar_only=True)
            calls = []
            config = dict(MARKET_RUNNER=lambda *a: calls.append("ddb"))
            with patch.object(daily.market, "ROOT", root/"project/dashboard"), \
                 patch.object(daily.ddb_vpn, "ensure_connected") as vpn:
                run = daily.vpn_runner(config)
                vpn.side_effect = daily.ddb_vpn.VPNError("interactive")
                with self.assertRaisesRegex(ValueError, "JC VPN"):
                    run("python", "ddb", args)
                self.assertEqual(calls, [])
                vpn.assert_called_once_with(dict(host="test.example", port=8904, enable_ssl=True), *files)
                vpn.side_effect = lambda *a: calls.append("vpn")
                run("python", "ddb", args)
                self.assertEqual(calls, ["vpn", "ddb"])


class OpeningIndexTests(unittest.TestCase):
    def test_cash_weighting_and_actual_curve(self):
        fills = {"13:34:00": 400, "13:36:00": 600}
        runner = Mock(return_value={"13:34:00": 100, "13:36:00": 120})
        config = dict(MARKET_RUNNER=runner, DDB_PYTHON="python")
        with patch.object(daily.app, "ddb_arguments", return_value={}):
            anchor = daily.opening_index(config, "2026-12-23", fills)
            self.assertAlmostEqual(anchor, 1000/9)
            runner.return_value = {"13:34:00": 100}
            self.assertIsNone(daily.opening_index(config, "2026-12-23", fills))
        rows = [dict(equity=990, index_close=110), dict(equity=999.9, index_close=121)]
        series, note = daily.actual_series(dict(cost=1000, opening_index=anchor), rows)
        self.assertAlmostEqual(series[0][0], -.01)
        self.assertAlmostEqual(series[0][1], -.01)
        self.assertAlmostEqual(series[1][0], -.0001)
        self.assertAlmostEqual(series[1][1], .089)
        self.assertNotIn("回退", note)
        fallback, note = daily.actual_series(dict(cost=1000), rows)
        self.assertIn("回退", note)
        self.assertEqual(fallback[0][1], 0)
        self.assertAlmostEqual(fallback[-1][1], .1)
        self.assertAlmostEqual(fallback[-1][0], -.0001)

    def test_exact_minute_not_future_bar(self):
        import pandas as pd
        client = Mock()
        client.fetch.return_value = (pd.DataFrame(dict(
            timestamp=pd.to_datetime(["2026-12-23 13:34:00", "2026-12-23 13:35:00"]), close=[4100, 4200])), {})
        prices = daily.market.execution_prices
        self.assertEqual(prices(client, daily.INDEX, "2026-12-23", ["13:34:00"]), {"13:34:00": 4100})
        self.assertEqual(prices(client, daily.INDEX, "2026-12-23", ["13:34:01"]), {})

    def test_only_fully_matched_executions(self):
        from openpyxl import Workbook
        wb = Workbook()
        sh = wb.active
        sh.title = "交易流水"
        sh.append(["成交"])
        sh.append(["代码", "成交数量", "成交金额", "买卖", "委托时间"])
        sh.append(["600000.SH", 100, 1000, "BUYER", "2026-12-23 13:34:00"])
        day = "2026-12-23"
        book = dict(day=day, positions={"600000.SH": 100}, cost=1000)
        read = daily.oci_account.execution_amounts
        self.assertEqual(read(wb, day, book), {})
        sh["E2"] = "成交时间"
        self.assertEqual(read(wb, day, book), {"13:34:00": 1000})
        sh["B3"] = 99
        self.assertEqual(read(wb, day, book), {})
        self.assertIsNone(daily.oci_account.execution_time(day, 107.65))
