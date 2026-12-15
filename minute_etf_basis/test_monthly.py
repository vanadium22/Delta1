"""Exercise production SQL planning and local recovery with synthetic rows only."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import pandas as pd

from dashboard.marketdata.ddb_vpn import VPNCancelled
from .app_download import local_result, run
from .app_settings import LOCAL_ARTIFACTS
from .basis import PRODUCTS, minute_labels
from .range_history import select_series
from .research import read_minutes


class Market:
    def __init__(self):
        self.session = self
        self.params = {}
        self.queries = []
        self.stopped = False
        self.stop_after = None
        self.days = pd.bdate_range("2026-11-26", "2026-12-11")

    def upload(self, params):
        self.params.update(params)

    def bind(self, source, code):
        self.source = source

    def close(self):
        pass

    def run(self, sql):
        p = self.params
        if "cfuturescalendar" in sql:
            return pd.DataFrame(dict(TRADE_DAYS=self.days[self.days <= pd.Timestamp(p["basisThrough"])]))
        if "cfuturesdescription" in sql:
            return pd.DataFrame([
                dict(S_INFO_WINDCODE=root+month+".CFE", S_INFO_LISTDATE=pd.Timestamp("2026-10-01"),
                     S_INFO_DELISTDATE=pd.Timestamp(expiry), FS_INFO_LTDLDATE=pd.Timestamp(expiry),
                     OPDATE=pd.Timestamp("2026-10-01"), OPMODE="I")
                for root in PRODUCTS for month, expiry in zip(("2612", "2701", "2703", "2706"),
                    ("2026-12-18", "2027-01-15", "2027-03-19", "2027-06-18"))])
        if "chinamutualfundnav" in sql:
            return pd.DataFrame([dict(PRICE_DATE=pd.Timestamp(day), ANN_DATE=pd.Timestamp(day)+pd.Timedelta(days=n),
                                      F_INFO_WINDCODE=etf, S_INFO_ASHARECODE=etf, F_NAV_UNIT=value)
                                 for day in p["basisDates"] for _, etf in PRODUCTS.values()
                                 for n, value in ((1, 4.), (10, 9.))])
        if "downloadSource" not in sql:
            raise AssertionError(sql)
        self.queries.append((p["basisDays"], p["basisSymbols"], sql))
        self.stopped = len(self.queries) == self.stop_after
        return pd.concat([
            pd.DataFrame(dict(trading_date=pd.Timestamp(day), basisSymbol=code,
                              timestamp=minute_labels(pd.Timestamp(day).date()).tz_localize(None),
                              close=4. if code.startswith("5") else 4000. if code.startswith("0") else 3990.,
                              volume=100.))
            for day in p["basisDays"] for code in p["basisSymbols"]
        ], ignore_index=True).loc[lambda df: df.timestamp.isin(p["basisTimes"]) if "basisTimes" in sql
                                 else df.close.notna()]


class MonthlyTests(TestCase):
    def setUp(self):
        area = LOCAL_ARTIFACTS / "validation" / date.today().isoformat() / "minute_etf_basis"
        area.mkdir(parents=True, exist_ok=True)
        temp = TemporaryDirectory(dir=area)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.market = Market()
        self.first, self.last = date(2026, 12, 1), date(2026, 12, 3)

    def download(self, first, last):
        with patch("minute_etf_basis.app_download.connect", return_value=self.market):
            return run(None, self.root, (first, last), Mock(), lambda: self.market.stopped)

    def test_batch_skip_extend_and_parquet_only(self):
        result = self.download(self.first, self.last)
        self.assertEqual(result.summary["complete_pct"], 100)
        self.assertEqual(len(self.market.queries), 3)
        self.assertEqual(sorted((len(d), len(s)) for d, s, _ in self.market.queries), [(1, 4), (3, 8), (3, 16)])
        self.assertFalse(list(self.root.rglob("*.csv")))
        self.assertTrue(result.latest_basis.etf_basis_points.eq(-10).all())
        paths = list(self.root.rglob("*.parquet"))
        stamp = [p.stat().st_mtime_ns for p in paths]
        with patch("minute_etf_basis.app_download.connect", side_effect=AssertionError):
            repeat = run(None, self.root, (self.first, self.last), Mock(), lambda: False)
        self.assertEqual(repeat.summary["reused_days"], 3)
        self.assertEqual(stamp, [p.stat().st_mtime_ns for p in paths])
        self.market.queries.clear()
        end = date(2026, 12, 4)
        self.download(self.first, end)
        self.assertEqual(len(self.market.queries), 2)
        self.assertTrue(all(list(pd.DatetimeIndex(days).date) == [end] for days, _, _ in self.market.queries))
        (self.root / "parquet/2026-12.json").unlink()
        local = local_result(self.root)
        self.assertEqual(len(local.sessions), 4)
        self.assertEqual(len(local.coverage), 24)
        self.assertEqual(len(local.latest_basis), 16)
        self.assertEqual(local.summary["incomplete_sessions"], [])
        self.assertEqual(len(select_series(self.root, self.first, end, "IF00", "index_basis_points")), 960)

    def test_legacy_etf_volume_missing_column_and_shared_slot_repair(self):
        self.download(self.first, self.first)
        path = self.root / "parquet/IF/2026/12/minutes.parquet"
        frame = pd.read_parquet(path)
        self.assertTrue(frame.etf_volume_shares.eq(100).all())
        frame.loc[0, "etf_volume_shares"] = float("nan")
        frame.to_parquet(path)
        with patch("minute_etf_basis.app_download.connect", side_effect=AssertionError):
            run(None, self.root, (self.first, self.first), Mock(), lambda: False)
        self.assertTrue(pd.read_parquet(path).etf_volume_shares.eq(100).all())
        self.market.queries.clear()
        frame.drop(columns="etf_volume_shares").to_parquet(path)
        self.download(self.first, self.first)
        self.assertEqual([q[1] for q in self.market.queries], [["510300"]])
        self.assertTrue(pd.read_parquet(path).etf_volume_shares.eq(100).all())

    def test_stop_after_spot_then_resume_only_missing(self):
        self.market.stop_after = 1
        with self.assertRaises(VPNCancelled):
            self.download(self.first, self.last)
        local = local_result(self.root)
        self.assertEqual(len(local.sessions), 3)
        self.assertTrue(local.latest_basis.etf_close.eq(4).all())
        self.assertTrue(local.latest_basis.future_close.isna().all())
        self.market.stopped = False
        result = self.download(self.first, self.last)
        self.assertEqual(result.summary["complete_pct"], 100)
        self.assertFalse(any("510300" in codes for _, codes, _ in self.market.queries[1:]))

    def test_month_boundary_stop_and_calendar_reuse(self):
        start = date(2026, 11, 28)
        self.market.stop_after = 3
        with self.assertRaises(VPNCancelled):
            self.download(start, self.last)
        self.assertEqual(local_result(self.root).summary["last_session"], "2026-11-30")
        self.market.stopped = False
        self.download(start, self.last)
        self.assertEqual(len(read_minutes(self.root, "IF", start, self.last)), 3840)
        with patch("minute_etf_basis.app_download.connect", side_effect=AssertionError):
            run(None, self.root, (start, self.last), Mock(), lambda: False)

    def test_failure_keeps_successful_table_and_worker_reloads_offline(self):
        from queue import Queue
        from .desktop import App
        original = self.market.run

        def fail(sql):
            if self.market.queries and "downloadSource" in sql:
                raise ConnectionError()
            return original(sql)

        with patch.object(self.market, "run", side_effect=fail), self.assertRaises(ConnectionError):
            self.download(self.first, self.first)
        view = Mock(events=Queue())
        view.scan = lambda *args: App.scan(view, *args)
        with patch("minute_etf_basis.desktop.run", side_effect=VPNCancelled):
            App.worker(view, self.root, (self.first, self.last))
        event, (result, notice) = view.events.get_nowait()
        self.assertEqual(event, "local")
        self.assertIn("已停止", notice)
        self.assertEqual(len(result.sessions), 1)
        self.assertTrue(result.latest_basis.etf_close.eq(4).all())

    def test_missing_product_recovers_without_reloading_other_products(self):
        self.download(self.first, self.first)
        (self.root / "parquet/IF/2026/12/minutes.parquet").unlink()
        self.assertEqual(local_result(self.root).summary["incomplete_sessions"], [str(self.first)])
        self.market.queries.clear()
        result = self.download(self.first, self.first)
        requested = {symbol for _, symbols, _ in self.market.queries for symbol in symbols}
        self.assertEqual(requested, {"510300", "000300", "IF2612", "IF2701", "IF2703", "IF2706"})
        self.assertEqual(result.summary["complete_pct"], 100)

    def test_only_sparse_volume_is_fetched_and_other_files_unchanged(self):
        self.download(self.first, self.first)
        path = self.root / "parquet/IM/2026/12/minutes.parquet"
        stamp = path.stat().st_mtime_ns
        target = self.root / "parquet/IF/2026/12/minutes.parquet"
        frame = pd.read_parquet(target)
        frame.loc[0, "future_volume"] = float("nan")
        frame.loc[0, "future_close"] = 3987.
        frame.to_parquet(target)
        self.market.queries.clear()
        self.download(self.first, self.first)
        self.assertEqual(len(self.market.queries), 1)
        self.assertEqual(self.market.queries[0][1], ["IF2612"])
        self.assertEqual(len(self.market.params["basisTimes"]), 1)
        self.assertEqual(path.stat().st_mtime_ns, stamp)
        repaired = pd.read_parquet(target)
        self.assertEqual(repaired.future_volume.iloc[0], 100)
        self.assertEqual(repaired.future_close.iloc[0], 3987.)
