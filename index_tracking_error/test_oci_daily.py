from math import sqrt
from statistics import stdev
import unittest
from unittest.mock import patch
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
