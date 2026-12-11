from contextlib import nullcontext
from datetime import date
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from dashboard.marketdata import ddb_vpn
from index_strategy.history.protected_config import load_config

from .app_download import run
from .app_settings import LOCAL_ARTIFACTS, Settings, output_directory
from .sample import export_sample


class DesktopTests(unittest.TestCase):
    def setUp(self):
        area = LOCAL_ARTIFACTS / "validation" / date.today().isoformat() / "minute_etf_basis"
        area.mkdir(parents=True, exist_ok=True)
        temporary = TemporaryDirectory(prefix="app-test-", dir=area)
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)

    def test_rejects_z_unc_and_tracked_output(self):
        for path in (r"Z:\quotes", r"\\server\share\quotes", LOCAL_ARTIFACTS.parent / "minute_etf_basis"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                output_directory(path)
        self.assertEqual(output_directory(self.home / "exports"), self.home / "exports")

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_credentials_round_trip_without_plaintext_and_retain_password(self):
        profiles = Settings(self.home)
        profiles.save_ddb("test.local", 8904, "sample-ddb-user", "sample-ddb-secret", True)
        profiles.save_ddb("test.local", 8905, "sample-ddb-user", "", True)
        ddb = load_config(profiles.ddb)
        self.assertEqual(ddb["port"], 8905)
        self.assertEqual(ddb["password"], "sample-ddb-secret")
        profiles.save_vpn("https://vpn.test.local:443", "A" * 64, "sample-vpn-user", "sample-vpn-secret")
        profiles.save_vpn("https://vpn.test.local:443", "A" * 64, "sample-vpn-user", "")
        config, trust = Settings(self.home).vpn_files()
        self.assertEqual(ddb_vpn.validate_profile(config, trust)[0], "https://vpn.test.local:443")
        self.assertEqual(load_config(config)["password"], "sample-vpn-secret")
        for path in (profiles.ddb, config, config.parent.parent / "app.local.json"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("sample-ddb-secret", text)
            self.assertNotIn("sample-vpn-secret", text)
            self.assertNotIn("sample-ddb-user", text)
            self.assertNotIn("sample-vpn-user", text)
        self.assertIn("protected_credentials", json.loads(config.read_text(encoding="utf-8")))

    def test_download_checks_route_and_logs_in_only_when_needed(self):
        import pandas as pd

        chosen = self.home / "exports"
        profiles = SimpleNamespace(ddb=self.home / "ddb.local.json",
                                   vpn_files=lambda: (self.home / "vpn.local.json", self.home / "vpn.trust.local.json"))
        trade_day = date(2026, 12, 10)
        prices = pd.DataFrame({"minute_end": [pd.Timestamp("2026-12-10 15:00")]})
        sample = trade_day, date(2026, 12, 9), None, {}, prices, {}
        requested = (trade_day, trade_day)
        for reachable, calls in (([True], 0), ([False, False, True], 1)):
            with (
                self.subTest(reachable=reachable),
                patch("minute_etf_basis.app_download.load_config",
                      side_effect=lambda _: {"host": "test.local", "port": 8904, "enable_ssl": True}),
                patch.object(ddb_vpn, "reachable", side_effect=reachable),
                patch.object(ddb_vpn, "login_lock", return_value=nullcontext()),
                patch.object(ddb_vpn, "invoke", return_value={"mode": "native_login"}) as invoke,
                patch("minute_etf_basis.app_download.open_direct") as connect,
                patch("minute_etf_basis.app_download.date_pairs", return_value=[sample[:2]]),
                patch("minute_etf_basis.app_download.download_day", return_value=sample) as download,
                patch("minute_etf_basis.app_download.export_sample", return_value={"complete": True}) as export,
                patch("minute_etf_basis.app_download.Daily") as daily,
                patch("minute_etf_basis.app_download.export_range", return_value=(chosen / "ranges", {"complete": True})),
            ):
                daily.return_value.basis.return_value = prices
                daily.return_value.quality.return_value = {}
                report = Mock()
                result = run(profiles, chosen, requested, report, lambda: False)
                self.assertEqual(invoke.call_count, calls)
                self.assertEqual(result.directory, chosen / "ranges")
                download.assert_called_once()
                connect.return_value.close.assert_called_once()
                export.assert_called_once()
                self.assertTrue(export.call_args.args[0].name.startswith("2026-12-10_"))
                self.assertEqual(export.call_args.args[1], sample)
                self.assertIn("已自动连接" if calls else "DDB 网络已连通", report.call_args_list[2].args[0])

    def test_write_error_never_publishes_partial_batch(self):
        destination = self.home / "exports" / "batch"

        def fail(staged):
            staged.mkdir()
            (staged / "ddb_minutes.csv").write_text("partial", encoding="utf-8")
            raise OSError("unwritable file")

        with patch("minute_etf_basis.sample.write_sample", side_effect=fail), self.assertRaises(OSError):
            export_sample(destination, ())
        self.assertFalse(destination.exists())
        self.assertEqual(list(destination.parent.iterdir()), [])
