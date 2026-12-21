from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import pandas as pd

from .. import test_strategy
from ..backtest import run_backtest
from ..decision import Policy
from ..execution import Settings
from ..signals import normalize_intents
from ..strategy import run_intents
from ..plugins.runner import generate_plugin
from ..trading.portfolio import Inventory, distribute, next_stage, plan
from ..trading.simulate import point


class Allocation(TestCase):
    def test_queue_and_working(self):
        events = [dict(code="IC2607", 信号=1, 档位="a", 候选档位='[["a",0.25],["b",0.25]]')]
        a = next_stage(events, {"a": 1000000}, set(), 10000000, .25, 200000)
        self.assertAlmostEqual(a[0]["本次比例"], .15)
        b = next_stage(events, {"a": 2400000}, set(), 10000000, .25, 200000)
        self.assertEqual(b[0]["档位"], "b")
        working = (dict(实际合约="IC2606", 交易组="001", 数量=10, 已成交=3, 已撤=2, 原信号=1),)
        pos = Inventory(10000000, 9400000, {"IC2606": 3}, working=working)
        kw = dict(day="2026-06-10", minute="11:30", product="IC", price=5, index=5000,
                  profile=[None]*240, quotes={"IC2606": 5000, "IC2607": 5010})
        self.assertIn("撤余 5", plan(Policy(), pos, events, **kw).reason)
        self.assertFalse(plan(Policy(), pos, [dict(code="IC2606", 信号=1)], **kw).rows)

    def test_follow(self):
        for mode, expected in zip(("完全跟随", "有限跟随", "完全不跟随"), (30, 40, 58)):
            self.assertEqual(distribute({"a": 40}, {"a": .3, "b": .7}, 100, mode)["a"], expected)
        actual = distribute({"a": 40, "b": 10}, {"a": .3, "b": .4, "c": .3}, 75, "有限跟随")
        self.assertAlmostEqual(actual["b"], 10+25*20/42.5)
        self.assertEqual(distribute({"a": 50, "b": 30}, {"a": .2, "b": .8}, 50, "有限跟随"), {"a": 20, "b": 30})

    def test_net_roll(self):
        position = Inventory(10000000, 6000000, {"IC2606": 20})
        params = dict(day="2026-06-10", minute="10:30", product="IC", price=5, index=5000,
                      profile=[None]*240, quotes={"IC2606": 5000, "IC2607": 5010})
        events = [dict(code="IC2607", 信号=1, 目标仓位=.4)]
        res = plan(Policy(follow="完全跟随"), position, events, **params)
        self.assertEqual([r[2:5] for r in res.rows], [("IC2606", "卖平", 20), ("IC2607", "买开", 20)])
        self.assertFalse(plan(Policy(), position, events, **params).rows)
        self.assertFalse(plan(Policy(), position, [dict(code="IC2607", 信号=1, 本次比例=.1)],
                              reserved=["IC2606"], **params).rows)
        self.assertRaises(ValueError, Policy, long_limit=1.01)

    def test_gross(self):
        pos = Inventory(10000000, 10000000, {})
        events = [dict(code="IC2606", 信号=1, 目标仓位=.6, 范围="合约"),
                  dict(code="IC2607", 信号=-1, 目标仓位=.3, 范围="合约")]
        kw = dict(day="2026-06-10", minute="11:30", product="IC", price=5, index=5000,
                  profile=[None]*240, quotes={"IC2606": 5000, "IC2607": 5010})
        res = plan(Policy(), pos, events, **kw)
        self.assertEqual(res.rows[-1][2:6], ("510500", "卖出", 3000000, "13:01"))
        for p in [Policy(forbid_mixed=True), Policy(long_limit=.5), Policy(min_net=0)]:
            self.assertFalse(plan(p, pos, events, **kw).rows)


class Pipeline(TestCase):
    @classmethod
    def setUpClass(cls):
        test_strategy.Simulation.setUpClass.__func__(cls)

    def test_plugins(self):
        for name in ("05_单合约模板", "06_多合约动态选约", "07_分位阶梯"):
            args = self.root, name, "IF", "2026-12-16", "2026-12-17", ({"窗口": 2} if name.startswith("07") else {})
            data = generate_plugin(*args)
            self.assertEqual(len(data), 480)
            cached = generate_plugin(*args)
            self.assertTrue(cached.attrs["已复用"])
            self.assertEqual(data.信号.fillna(2).tolist(), cached.信号.fillna(2).tolist())

    def test_point_replay(self):
        p = Policy(opportunity_minutes=None, initial_shares=2400022, open_minutes=1, close_minutes=1)
        for slot in ("01", "02", "03", "00", "2612"):
            data = normalize_intents(pd.DataFrame([dict(日期="2026-12-14", 时间="09:31", 期货="IF"+slot,
                                                         ETF="510300", 信号=1, 本次比例=.25)]))
            decision = point(self.root, data, p, Inventory(p.initial_shares, p.initial_shares, {}))
            self.assertEqual(decision.rows[0][4], 2)
            out = run_intents(self.root, data, p, Settings(etf_limit=1))
            pd.testing.assert_frame_equal(decision.orders(), out["指令"])
            replay = run_backtest(out["指令"], self.root, Settings(etf_limit=1, share_unit=100))
            pd.testing.assert_frame_equal(replay["成交"], out["成交"])
            self.assertEqual(out["组合"].ETF实仓.iloc[0], 1800022)

    def test_cross_day_progress(self):
        p = Policy(opportunity_minutes=None, initial_shares=2400022, open_minutes=1, close_minutes=1)
        events = pd.DataFrame([dict(日期="2026-12-"+day, 时间=t, 期货="IF01", ETF="510300",
                                   信号=1, 本次比例=.25, 档位="first")
                               for day, t in [("14","09:31"), ("15","09:31"), ("15","10:00")]])
        out = run_intents(self.root, events, p, Settings(etf_limit=.30))
        # Day two ETF price rises from 4 to 5. One lot now covers 4000*300/5 shares.
        self.assertEqual(out["组合"].ETF实仓.tolist(), [2100022, 1860022])
        self.assertEqual(out["订单"].loc[out["订单"].标的.eq("510300"), "数量"].tolist(), [600000, 240000])

    def test_expiry_separate(self):
        p = Policy(opportunity_minutes=None, initial_shares=1200022, open_minutes=1, close_minutes=1)
        data = pd.DataFrame([dict(日期="2026-12-14", 时间="09:31", 期货=c, ETF="510300",
                                  信号=1, 目标仓位=.25, 范围="合约") for c in ("IF00", "IF01")])
        out = run_intents(self.root, data, p, Settings(etf_limit=1), through="2026-12-18")
        self.assertEqual(out["组合"].实际持仓.iloc[-1], "{'IF2701': 1}")
        self.assertEqual(out["指令"].开始.tolist(), ["09:32"]*3+["14:30"]*2)
        self.assertEqual(out["组合"].ETF实仓.iloc[-1], 900022)

    def test_expiry_retries_and_restores_tail(self):
        from ..research import save_month
        from ..test_range import fixture
        with TemporaryDirectory(dir=self.root) as folder:
            parts = []
            for day in (14, 15, 16, 17, 18):
                sample, _ = fixture(date(2026, 12, day), date(2026, 12, 11 if day == 14 else day-1))
                bars = sample[4]
                bars["etf_volume_shares"] = 0 if day == 17 else 1000000
                parts.append(bars)
            save_month(Path(folder), parts)
            data = pd.DataFrame([dict(日期="2026-12-14", 时间="09:31", 期货="IF2612",
                                      ETF="510300", 信号=1, 本次比例=.25)])
            p = Policy(opportunity_minutes=None, initial_shares=1200022, open_minutes=1, close_minutes=1)
            out = run_intents(Path(folder), data, p, Settings(etf_limit=1), through="2026-12-18")
            self.assertEqual(out["组合"].ETF实仓.iloc[-1], 1200022)
            self.assertEqual(out["成交"].分钟.iloc[-1], "09:31")

    def test_partial_sync(self):
        p = Policy(opportunity_minutes=None, initial_shares=3000022, open_minutes=1)
        data = pd.DataFrame([dict(日期="2026-12-14", 时间="09:31", 期货=c, ETF="510300",
                                  信号=1, 目标仓位=.4, 分配比例=.5) for c in ("IF00", "IF01")])
        out = run_intents(self.root, data, p, Settings(etf_limit=.6, sync=True))
        self.assertEqual(out["成交"].数量.tolist(), [1,1,600000])
        self.assertEqual(out["组合"].ETF实仓.iloc[-1], 2400022)

    def test_staircase_skips(self):
        data = generate_plugin(self.root, "07_分位阶梯", "IF", "2026-12-16", "2026-12-17", {"窗口": 2})
        self.assertTrue(data.loc[data.信号.eq(-1), "档位"].str.endswith("/4").all())
        self.assertTrue(data.信号.eq(-1).any())

    def test_roll_modes_and_replay(self):
        data = pd.DataFrame([dict(日期="2026-12-14", 时间=t, 期货=c, ETF="510300", 信号=1, 目标仓位=.25)
                             for t, c in [("09:31","IF00"), ("10:00","IF01")]])
        for mode, sides in [("同步", ["卖平","买开"]), ("独立", ["卖平","买开"]),
                            ("先开后平", ["买开","卖平"]), ("先平后开", ["卖平","买开"])]:
            p = Policy(opportunity_minutes=None, initial_shares=2400022, follow="完全跟随", roll=mode, open_minutes=1)
            cfg = Settings(roll_mode=mode, share_unit=100, etf_limit=1)
            out = run_intents(self.root, data, p, cfg)
            self.assertEqual(out["成交"].方向.tolist(), ["买开","卖出"]+sides)
            self.assertEqual(out["组合"].ETF实仓.iloc[0], 1800022)
            replay = run_backtest(out["指令"], self.root, cfg)
            pd.testing.assert_frame_equal(out["成交"], replay["成交"])
            pd.testing.assert_frame_equal(out["每日"], replay["每日"])

    def test_future_perturbation(self):
        from unittest.mock import patch
        from ..research import read_minutes
        args = self.root, "06_多合约动态选约", "IF", "2026-12-14", "2026-12-15", {}
        baseline = generate_plugin(*args)
        def altered(*a, **kw):
            bars = read_minutes(*a, **kw)
            bars.loc[bars.minute_end.dt.hour.ge(14) & bars.slot.eq("01"), "index_annualized_pct"] = 1000
            return bars
        with patch("minute_etf_basis.plugins.runner.read_minutes", altered):
            changed = generate_plugin(*args)
        self.assertFalse(changed.attrs["已复用"])
        pd.testing.assert_frame_equal(baseline.iloc[:120], changed.iloc[:120])
        self.assertFalse(baseline.equals(changed))

    def test_cancel_and_replay(self):
        data = pd.DataFrame([dict(日期="2026-12-14", 时间=t, 期货=c, ETF="510300", 信号=s, 本次比例=.5)
                             for t, c, s in [("09:31","IF01",1), ("09:32","IF02",0)]])
        p = Policy(opportunity_minutes=None, initial_shares=2400022, open_minutes=2)
        cfg = Settings(share_unit=100, etf_limit=.30)
        out = run_intents(self.root, data, p, cfg)
        self.assertEqual(out["订单"].撤单分钟.tolist()[:2], ["09:32","09:32"])
        self.assertEqual(out["组合"].实际持仓.iloc[0], "{'IF2701': 1}")
        replay = run_backtest(out["指令"].assign(撤单分钟=out["订单"].撤单分钟), self.root, cfg)
        pd.testing.assert_frame_equal(out["成交"], replay["成交"])
