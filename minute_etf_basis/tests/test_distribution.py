from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from .. import dividends, test_backtest as bt, test_validation as tv
from ..lab import experiment, feedback, rules
from ..plugins.runner import generate_plugin
from ..strategy import Policy, run_intents


class Distribution(TestCase):
    setUpClass = classmethod(bt.BacktestTests.setUpClass.__func__)
    simulate = bt.BacktestTests.simulate

    @patch.object(dividends, "DISTRIBUTIONS", [(bt.NEXT, bt.FIRST, "510300", .1)])
    def test_prior_close_only(self):
        for first, last, sign in [("卖出", "买入", -1), ("买入", "卖出", 1)]:
            out = self.simulate(bt.leg("510300", first, 30), bt.leg("510300", last, 30, day=bt.NEXT),
                                etf_fee=0, twap_at_close=True)
            self.assertEqual(out["每日"].分红损益.tolist(), [0., sign*3])
            self.assertAlmostEqual(out["每日"].净损益.sum(), sign*3.3)
            experiment.audit(out)
            out["每日"].loc[1, "分红损益"] = 0.
            with self.assertRaisesRegex(ValueError, "分红"):
                experiment.audit(out)

    def test_distribution_file(self):
        import json
        path = self.root/"events.json"
        row = [bt.NEXT, bt.FIRST, "510300", .1]
        for events in ([row], [row, row]):
            path.write_text(json.dumps(dict(first=bt.FIRST, last=bt.NEXT, events=events)))
            if len(events) == 1:
                self.assertEqual(dividends.load(path)[2], [tuple(row)])
            else:
                with self.assertRaisesRegex(ValueError, "重复"):
                    dividends.load(path)

    def test_twap(self):
        cfg = bt.Settings(twap_at_close=True)
        self.assertEqual(cfg.slippage(True, "TWAP"), 0.)
        self.assertEqual(cfg.slippage(False, "TWAP", True), .0001)
        self.assertEqual(cfg.slippage(True, "GPercent"), .0001)
        self.assertEqual(experiment.stress_settings(cfg).slippage(False, "TWAP"), .0002)

    def test_feedback(self):
        metrics = dict(收益=.01, 回撤=.01, 成交日=3, ETF成交率=.6)
        trial = dict(训练=metrics, 验证=metrics, 编号=1, 规则=rules.FRONT)
        cfg = dict(方向="综合", 回撤上限=.12)
        candidate = feedback.next_control([trial], cfg)
        self.assertEqual(candidate["规则"], dict(rules.FRONT, size=.125))
        self.assertIsNone(feedback.next_control([trial, candidate], cfg))


class Execution(TestCase):
    setUp = tv.Audit.setUp

    def test_next_contract_residual(self):
        parts = [tv.session(d, p) for d,p in [(14,11),(15,14),(16,15),(17,16),(18,17),(21,18)]]
        parts[4]["etf_volume_shares"] = 100000.
        tv.save_month(self.root, parts)
        flags = tv.flags((14, "10:00", 1), (18, "14:59", 0))
        flags["期货"] = "IF01"
        flags["目标仓位"] = [.25, 0.]
        out = run_intents(self.root, flags, Policy(opportunity_minutes=None, initial_shares=1200000, open_minutes=1,
                          close_minutes=1), bt.Settings(sync=False), through="2026-12-21")
        self.assertGreater(out["组合"].待恢复ETF份数.iloc[-2], 0)
        self.assertEqual(out["组合"].ETF偏离.iloc[-1], 0)
        self.assertEqual(out["成交"].分钟.iloc[-1], "09:31")
        self.assertEqual(out["成交"].实际标的.str.startswith("IF").sum(), 2)
        experiment.audit(out)

    def test_front_plugin(self):
        days = pd.bdate_range("2026-11-02", periods=32)
        bars = tv.session(10, 9).query("product == 'IF'")
        parts = []
        for a, b in zip(days, days[1:]):
            parts.append(bars.assign(trade_date=str(b.date()), anchor_date=str(a.date()),
                         minute_end=bars.minute_end + (b - pd.Timestamp("2026-12-10")),
                         index_annualized_pct=bars.minute_end.dt.hour.astype(float)))
        raw = pd.concat(parts, ignore_index=True)
        day = str(days[-1].date())
        with patch("minute_etf_basis.plugins.runner.read_minutes", return_value=raw):
            frame = generate_plugin(self.root, "09_当月初步信号", "IF", day, day, {"目标比例": .5})
            other = generate_plugin(self.root, "09_当月初步信号", "IF", day, day,
                                    {"窗口": 15, "开仓分位": 35, "退出分位": 90, "目标比例": 1})
            with self.assertRaises(ValueError):
                generate_plugin(self.root, "09_当月初步信号", "IF", day, day, {"开仓分位": 95})
        self.assertEqual(other.历史日数.min(), 15)
        self.assertEqual(other.目标仓位.dropna().tolist(), [1, 0])
        self.assertEqual(frame.信号.dropna().tolist(), [1, 0])
        self.assertEqual(frame.目标仓位.dropna().tolist(), [.5, 0.])
