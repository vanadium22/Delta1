from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from .app_download import run
from .app_settings import LOCAL_ARTIFACTS
from .basis import PRODUCTS, align, calculate, minute_labels
from .range_history import catalog, closing_points, export_range, retained, select_series
from .desktop import App
from .research import read_minutes, validate_day
from .sample import download_day, export_sample


def fixture(day, previous, later=False, holes=False):
    labels = minute_labels(day)
    contracts = {}
    aligned, audit, quotes, anchors = {}, {}, [], {}
    for product, (index, etf) in PRODUCTS.items():
        months = (("2701", 15), ("2702", 19), ("2703", 19), ("2706", 18)) if later else (
            ("2612", 18), ("2701", 15), ("2703", 19), ("2706", 18))
        contracts[product] = [(f"{product}{code}.CFE", date(2000 + int(code[:2]), int(code[2:]), d))
                              for code, d in months]
        anchors[product] = dict(anchor_date=str(previous), index_anchor_close=4000.0,
                                index_anchor_source="fixture", etf_unit_nav=4.0, etf_scale=1000.0)
        for symbol, close in [(index, 4000.0), (etf, 4.0), *[(c, 3990.0) for c, _ in contracts[product]]]:
            frame = pd.DataFrame(dict(timestamp=labels.tz_localize(None), trading_date=str(day),
                                      symbol=symbol, source="fixture", close=close, volume=100.0))
            if holes and symbol == "IF2612.CFE":
                frame.loc[22, "volume"] = float("nan")
            if holes and symbol == "000300.SH":
                frame = frame.drop(index=13)
            if holes and symbol == "510300.SH":
                frame.loc[42, "volume"] = float("nan")
            aligned[symbol], audit[symbol] = align(frame, labels, {"source": "fixture", "source_rows": len(frame)})
            quotes.append(frame)
    basis = calculate(day, aligned, contracts, anchors)
    return (day, previous, pd.concat(quotes, ignore_index=True), audit, basis, anchors), contracts


class RangeTests(unittest.TestCase):
    def setUp(self):
        area = LOCAL_ARTIFACTS / "validation" / date.today().isoformat() / "minute_etf_basis"
        area.mkdir(parents=True, exist_ok=True)
        temporary = TemporaryDirectory(prefix="range-test-", dir=area)
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)

    def test_complete_dates_skip_network_and_export_stable_series_across_roll(self):
        first, second = date(2026, 12, 18), date(2026, 12, 21)
        initial, _ = fixture(first, date(2026, 12, 17))
        following, _ = fixture(second, first, later=True)
        legacy = self.output / f"{first}_old"
        export_sample(legacy, initial)
        basis_path = legacy / "minute_basis.csv"
        pd.read_csv(basis_path, dtype={"slot": str}).drop(columns=["series", "future_volume"]).to_csv(basis_path, index=False)
        (legacy / "contract_map.csv").unlink()
        export_sample(self.output / f"{second}_new", following)
        with (
            patch("minute_etf_basis.app_download.connect") as connect,
            patch("minute_etf_basis.app_download.last_closed_date", return_value=second),
        ):
            result = run(SimpleNamespace(), self.output, (first, second), Mock(), lambda: False)
        connect.assert_not_called()
        self.assertEqual(result.summary["reused_days"], 2)
        self.assertEqual(result.summary["basis_rows"], 7680)
        self.assertFalse((self.output / "ranges").exists())
        directory, _ = export_range(self.output, result.sessions, (first, second), 2, pd.Timestamp.now(), Mock())
        frame = pd.read_csv(directory / "continuous_basis.csv", dtype={"slot": str})
        mappings = pd.read_csv(directory / "contract_map.csv", dtype={"slot": str})
        self.assertEqual(len(mappings), 32)
        self.assertTrue(frame.series.eq(frame["product"] + frame.slot).all())
        self.assertEqual(frame.loc[frame.series.eq("IF00"), "contract"].unique().tolist(), ["IF2612.CFE", "IF2701.CFE"])
        line = select_series(self.output, first, second, "IF00", "etf_basis_points")
        self.assertEqual(len(line), 480)
        self.assertEqual(line.contract.nunique(), 2)
        data = read_minutes(self.output, "IF", first, second, "00")
        self.assertEqual(len(data), 480)
        self.assertEqual(data.contract.unique().tolist(), ["IF2612.CFE", "IF2701.CFE"])
        self.assertTrue(data.future_volume.eq(100).all())
        self.assertTrue(data.iloc[:240].index_annualized_pct.isna().all())
        self.assertEqual(result.summary["complete_pct"], 100)
        self.assertEqual(str(data.minute_end.dt.tz), "Asia/Shanghai")
        with patch("minute_etf_basis.app_download.last_closed_date", return_value=second):
            run(SimpleNamespace(), self.output, (first, first), Mock(), lambda: False)
        self.assertEqual(len(read_minutes(self.output, "IF", first, second)), 1920)

    def test_partial_day_fetches_exact_holes_and_preserves_existing_close(self):
        day, previous = date(2026, 12, 10), date(2026, 12, 9)
        partial, contracts = fixture(day, previous, holes=True)
        folder = self.output / f"{day}_partial"
        export_sample(folder, partial)
        records = catalog(self.output)
        cached, local_contracts, saved_anchors = retained(records[day], previous)
        self.assertEqual(local_contracts, contracts)
        self.assertEqual(closing_points(records[day])["000300.SH"], (4000.0, "fixture"))
        calls = {}

        def fill(_client, code, requested, frequency, labels):
            calls[code] = (requested, frequency, labels.tolist())
            new = pd.DataFrame(dict(timestamp=labels.tz_localize(None), trading_date=str(day),
                                    close=5.0 if code == "510300.SH" else 4000.0, volume=120.0))
            return new, {"source": "fixture", "source_rows": len(new)}

        with patch("minute_etf_basis.sample.fetch", side_effect=fill), patch(
            "minute_etf_basis.sample.anchors", return_value=saved_anchors
        ):
            repaired = download_day(Mock(), day, previous, quotes=cached, contracts=local_contracts,
                                    reference=saved_anchors)
        labels = minute_labels(day)
        self.assertEqual(calls, {"000300.SH": (day, "1m", [labels[13]]), "510300.SH": (day, "1m", [labels[42]]),
                                 "IF2612.CFE": (day, "1m", [labels[22]])})
        future = repaired[4].loc[repaired[4].series.eq("IF00")].iloc[22]
        self.assertEqual((future.future_close, future.future_volume), (3990, 120))
        raw = repaired[2]
        etf = raw.loc[raw.symbol.eq("510300.SH") & raw.timestamp.eq(labels[42].tz_localize(None))].iloc[0]
        self.assertEqual((etf.close, etf.volume), (4.0, 120.0))
        self.assertTrue(export_sample(self.output / f"{day}_fixed", repaired)["complete"])

    def test_missing_volume_is_not_zero_and_repair_updates_partition(self):
        day = date(2026, 12, 10)
        previous = date(2026, 12, 9)
        sample, _ = fixture(day, previous, holes=True)
        export_sample(self.output / f"{day}_partial", sample)

        def fill(_client, code, requested, frequency, labels):
            frame = pd.DataFrame(dict(timestamp=labels.tz_localize(None), trading_date=str(day),
                                      close=4000., volume=0.))
            if code.endswith(".CFE") and not available:
                frame["volume"] = float("nan")
            return frame, {"source": "fixture", "source_rows": len(frame)}

        def query(client, key, symbols):
            return {(day, code): fill(client, code, day, "1m", pd.DatetimeIndex(key[-1]))
                    for code in symbols.values()}

        with (patch("minute_etf_basis.app_download.connect", return_value=Mock()),
              patch("minute_etf_basis.app_download.last_closed_date", return_value=day),
              patch("minute_etf_basis.monthly.query", side_effect=query) as fetch):
            for available in (False, True):
                fetch.reset_mock()
                result = run(SimpleNamespace(), self.output, (day, day), Mock(), lambda: False)
                data = read_minutes(self.output, "IF", day, day, "00")
                self.assertEqual(len(data), 240)
                self.assertEqual(result.summary["usable_rows"], 3840 if available else 3839)
                self.assertEqual(result.summary["incomplete_sessions"], [] if available else [str(day)])
                if available:
                    self.assertEqual(fetch.call_count, 1)
                    self.assertEqual(data.future_volume.iloc[22], 0)
                else:
                    self.assertTrue(pd.isna(data.future_volume.iloc[22]))

    def test_review_displays_contract_map_and_missing_fields(self):
        day = date(2026, 12, 10)
        sample, _ = fixture(day, date(2026, 12, 9), holes=True)
        summary = export_sample(self.output / f"{day}_partial", sample)
        self.assertFalse(summary["complete"])
        self.assertEqual(summary["future_missing_volume_rows"], 1)
        view = Mock()
        basis = sample[4]
        App.show_session(view, sample[3].items(), basis[basis.minute_end.eq(basis.minute_end.max())],
                         SimpleNamespace(summary=summary))
        self.assertEqual(view.mapping.insert.call_count, 16)
        self.assertEqual(view.coverage.insert.call_count, 24)
        self.assertEqual(view.gaps.insert.call_count, 3)
        self.assertEqual(view.mapping.insert.call_args_list[0].kwargs["values"],
                         ("IF00", "IF2612.CFE", "2026-12-18", 8, "000300.SH", "510300.SH"))

    def test_reject_inconsistent_expiry_and_duplicate_keys(self):
        day = date(2026, 12, 10)
        sample, contracts = fixture(day, date(2026, 12, 9))
        frame = sample[4]
        for field, value in (("remaining_days", 100), ("minute_end", frame.minute_end.iloc[1])):
            invalid = frame.copy()
            invalid.loc[0, field] = value
            with self.assertRaises(ValueError):
                validate_day(invalid, day, contracts)

    def test_cross_year_filters(self):
        first, second = date(2026, 12, 31), date(2027, 1, 4)
        for day, previous in ((first, date(2026, 12, 30)), (second, first)):
            sample, _ = fixture(day, previous, later=True)
            export_sample(self.output / f"{day}_saved", sample)
        with patch("minute_etf_basis.app_download.last_closed_date", return_value=second):
            run(SimpleNamespace(), self.output, (first, second), Mock(), lambda: False)
        data = read_minutes(self.output, "IM", str(first), str(second), "03")
        self.assertEqual(len(data), 480)
        self.assertEqual(len(read_minutes(self.output, "IH", second, second)), 960)
        self.assertEqual(data.remaining_days.iloc[0] - data.remaining_days.iloc[-1], 4)
        with self.assertRaises(ValueError):
            read_minutes(self.output, "IC", first, second, "3")
