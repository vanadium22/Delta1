from datetime import date, time
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pandas as pd

from .app_settings import LOCAL_ARTIFACTS
from .backtest import Settings, export_results, run_backtest
from .research import save_month
from .signals import COLUMNS, EXAMPLE, normalize_signals, write_signals
from .test_range import fixture


FIRST, NEXT = "2026-12-10", "2026-12-11"


def leg(code="IF00", side="买开", size=10, start="10:00", end=None,
        algo="TWAP", rate=None, group="001", day=FIRST):
    return [day, group, code, side, size, start, end or start, algo, rate]


class BacktestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        parent = LOCAL_ARTIFACTS / "validation/2026-12-15/minute_etf_basis"
        parent.mkdir(parents=True, exist_ok=True)
        temp = TemporaryDirectory(dir=parent)
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        parts = []
        for d, prev in ((10, 9), (11, 10), (14, 11)):
            sample, _ = fixture(date(2026, 12, d), date(2026, 12, prev))
            frame = sample[4]
            frame["future_close"] += d-10
            frame["etf_close"] += (d-10)*.01
            parts.append(frame)
        save_month(cls.root, parts)

    def simulate(self, *orders, **options):
        return run_backtest(pd.DataFrame(orders, columns=COLUMNS), self.root, Settings(**options))

    def test_group_keys_and_excel_types(self):
        frame = normalize_signals(EXAMPLE)
        self.assertEqual(list(frame.交易组), ["001"]*4)
        frame["交易组"] = 1
        frame["开始"] = time(10)
        frame["日期"] = pd.to_datetime(frame.日期)
        with patch("pandas.read_excel", return_value=frame):
            data = normalize_signals(self.root / "test.xlsx")
        dest = write_signals(data, self.root / "test.csv")
        pd.testing.assert_frame_equal(data, normalize_signals(dest))
        self.assertEqual(data.参与率.iloc[1], .1)
        with self.assertRaisesRegex(ValueError, "重复"):
            normalize_signals(pd.concat([data, data]))
        with self.assertRaisesRegex(ValueError, "重复实际"):
            self.simulate(leg(), leg("IF2612"))

    def test_cross_day_pnl_peak_quota_and_export(self):
        result = self.simulate(leg(), leg("510300", "卖出", 30),
                               leg("IF2612", "卖平", day=NEXT), leg("510300", "买入", 30, day=NEXT),
                               etf_fee=0, open_fee=0, close_fee=0, etf_slip=0, future_slip=0)
        self.assertEqual(result["成交"].组键.unique().tolist(), [FIRST+"/001", NEXT+"/001"])
        self.assertEqual(result["成交"].平昨手数.sum(), 10)
        day = result["每日"].iloc[1]
        self.assertAlmostEqual(day.净损益, 2999.7)
        self.assertAlmostEqual(day.最大占用, 3991*3000+30*4.01)
        self.assertAlmostEqual(day.实际收益率, 2999.7/day.最大占用)
        self.assertAlmostEqual(day.额度收益率, 2999.7/1e8)
        self.assertEqual(result["绩效"].周期胜率.iloc[0], 1.)
        path = export_results(result, self.root)
        self.assertEqual(len(list(path.glob("*.csv"))), len(result))
        self.assertEqual(len(normalize_signals(path/"指令.csv")), 4)

    def test_speed_limit_and_cutoff(self):
        result = self.simulate(leg("510300", "买入", 400, "14:55"), fast=True, etf_limit=.30)
        fills = result["成交"]
        self.assertEqual(fills.分钟.tolist(), ["14:55", "14:56", "14:57"])
        self.assertEqual(result["订单"].快速成交.iloc[0], 60)
        self.assertEqual(result["订单"].撤销.iloc[0], 310)

    def test_mixed_execution_and_sync(self):
        pair = [leg(size=20), leg("510300", "卖出", 100, algo="GPercent", rate="50%")]
        self.assertEqual(self.simulate(*pair, sync=False)["成交"].数量.tolist(), [20, 50])
        self.assertEqual(self.simulate(*pair)["成交"].数量.tolist(), [10, 50])
        result = self.simulate(leg(size=80, algo="GPercent", rate=.15),
                               leg("510300", "卖出", 100), etf_limit=0, sync=False)
        self.assertEqual(result["订单"].成交.tolist(), [15, 0])

    def test_lunch_rounding_and_shared_volume(self):
        result = self.simulate(leg(size=5, start="11:30", end="13:01"),
                               leg("510300", "买入", 20), leg("510300", "买入", 30, group="002"), etf_limit=.30, sync=False)
        self.assertEqual(result["成交"].数量.tolist(), [20, 10, 2, 3])
        self.assertEqual(result["成交"].分钟.tolist()[-2:], ["11:30", "13:01"])

    def test_fee_and_slip_no_double_count(self):
        result = self.simulate(leg(), leg(side="卖平", start="10:01", group="002"))
        gross = 3990*10*300
        fees = gross*(1.0001*.000023+.9999*.00023)
        day = result["每日"].iloc[0]
        self.assertAlmostEqual(day.净损益, -gross*.0002-fees)
        self.assertAlmostEqual(day.滑点成本, gross*.0002)
        self.assertEqual(result["成交"].平今手数.sum(), 10)

    def test_carry_and_oversell(self):
        result = self.simulate(leg(size=1), leg(side="卖平", size=3, day="2026-12-14"))
        self.assertEqual(len(result["每日"]), 3)
        self.assertEqual(result["订单"].撤销.iloc[1], 2)
        self.assertEqual(result["持仓"].持仓.tolist(), [1, 1])

    def test_invalid_inputs(self):
        for row in (leg(size=-2), leg(start="12:30"), leg(algo="GPercent", rate=30), leg("IF04")):
            with self.assertRaises(ValueError):
                self.simulate(row)
        with self.assertRaises(ValueError):
            Settings(fast_rate=1.01)

    def test_roll_tracks_contract_after_slot_change(self):
        with TemporaryDirectory(dir=self.root) as folder:
            parts = []
            for day, previous, later in ((18, 17, False), (21, 18, True)):
                sample, _ = fixture(date(2026, 12, day), date(2026, 12, previous), later=later)
                frame = sample[4]
                frame.loc[frame.contract.eq("IF2701.CFE"), "future_close"] = 4100.
                parts.append(frame)
            save_month(Path(folder), parts)
            expiry = "2026-12-18"
            signals = pd.DataFrame([
                leg(day=expiry), leg(side="卖平", start="14:00", day=expiry, group="002"),
                leg("IF01", start="14:00", day=expiry, group="002"),
                leg("IF00", "卖平", day="2026-12-21")], columns=COLUMNS)
            result = run_backtest(signals, folder, Settings(open_fee=0, today_fee=0, close_fee=0, future_slip=0))
            self.assertEqual(result["成交"].实际标的.tolist(), ["IF2612", "IF2612", "IF2701", "IF2701"])
            self.assertEqual(result["每日"].净损益.sum(), 0)
            self.assertEqual(result["成交"].平昨手数.sum(), 10)

    def test_same_minute_roundtrip_has_capital(self):
        result = self.simulate(leg(), leg(side="卖平", group="002"))
        self.assertEqual(result["每日"].最大占用.iloc[0], 3990*300*10)
        self.assertLess(result["每日"].实际收益率.iloc[0], 0)

    def test_zero_fill_and_empty_tables(self):
        result = self.simulate(leg(algo="GPercent", rate=0))
        self.assertTrue(result["成交"].empty)
        self.assertTrue(result["持仓"].empty)
        self.assertEqual(result["每日"].实际净值.iloc[0], 1.)
        self.assertEqual(result["订单"].撤销.iloc[0], 10)
        self.assertEqual(result["绩效"].撤余订单数.iloc[0], 1)
        path = export_results(result, self.root)
        self.assertTrue(pd.read_csv(path/"成交.csv").empty)

    def test_fast_future_uses_own_volume_and_through_date(self):
        signals = pd.DataFrame([leg(size=100, start="14:56", algo="GPercent", rate="5%")], columns=COLUMNS)
        result = run_backtest(signals, self.root, Settings(fast=True), through=NEXT)
        self.assertEqual(result["成交"].数量.tolist(), [5, 30])
        self.assertEqual(result["每日"].日期.tolist(), [FIRST, NEXT])
        self.assertEqual(result["持仓"].持仓.tolist(), [35, 35])

    def test_missing_anchor_day_blocks_silent_gap(self):
        with TemporaryDirectory(dir=self.root) as folder:
            sample, _ = fixture(date(2026, 12, 10), date(2026, 12, 9))
            later, _ = fixture(date(2026, 12, 14), date(2026, 12, 11))
            save_month(Path(folder), [sample[4], later[4]])
            with self.assertRaisesRegex(ValueError, "不连续"):
                run_backtest(pd.DataFrame([leg()], columns=COLUMNS), folder, through="2026-12-14")
