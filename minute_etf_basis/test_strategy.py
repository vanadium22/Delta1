from datetime import date
from importlib.util import find_spec
from unittest import skipUnless
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd

from .app_settings import LOCAL_ARTIFACTS
from .backtest import export_results, run_backtest
from .basis import minute_labels
from .chart import BasisChart
from .decision import Policy, Position, decide, round_shares
from .execution import Settings
from .liquidity import chart_data, estimate, volume_profile
from .research import save_month
from .signals import TIMES, EXAMPLE, normalize_signals, read_inputs, normalize_intents
from .backtest_ui import BacktestPanel
from .strategy import SNAPSHOT, snapshot, generate, decide_at, run_intents
from .strategy import Strategy, intentions, run_strategy
from .test_range import fixture


def plan(signal=1, pos=Position(1000000, 1000000, 0), cfg=Policy(lots=1), **kwargs):
    return decide(cfg, pos, day="2026-12-10", minute="10:00", contract="IF2612", signal=signal,
                  index_price=6400, etf_price=6.2, profile=[1000000]*240, group="001", **kwargs)


class Decisions(TestCase):
    def test_share_rounding_index_nominal_and_unit(self):
        rows = plan().rows
        self.assertEqual(rows[1][4], 309700)
        self.assertEqual(rows[0][5:7], ("10:01", "10:01"))
        self.assertEqual(round_shares(150), 200)
        self.assertEqual(plan(pos=Position(20000000, 20000000, 0), cfg=Policy()).rows[0][4], 52)
        self.assertEqual(plan(pos=Position(20000000, 20000000, 0), cfg=Policy(fraction=.5)).rows[0][4], 26)
        self.assertFalse(plan(pos=Position(309600, 309600, 0)).rows)
        self.assertEqual(plan(pos=Position(309700, 309700, 0)).rows[0][4], 1)
        self.assertFalse(plan(float("nan")).rows)

    def test_one_step_to_neutral_and_reverse(self):
        long = Position(309700, 0, 1)
        self.assertFalse(plan(1, long).rows)
        self.assertEqual([r[3] for r in plan(-1, long).rows], ["卖平", "买入"])
        self.assertEqual([r[3] for r in plan(-1).rows], ["卖开", "买入"])
        self.assertFalse(plan(-1, Position(309700, 619400, -1), Policy(add=True)).rows)
        self.assertEqual(plan(0, Position(1000000, 400000, 2), Policy(reduce=.5)).rows[1][4], 300000)

    def test_safety_gates(self):
        self.assertFalse(plan(0, Position(1000000, 500000, 1, -1)).rows)
        self.assertFalse(plan(1, Position(1000000, 1000000, 0, pending=True)).rows)
        self.assertFalse(plan(restricted=True).rows)
        self.assertFalse(plan(1, Position(1000000, 700000, 1), Policy(add=False)).rows)
        self.assertTrue(plan(1, Position(1000000, 700000, 1), Policy(lots=1, add=True)).rows)
        self.assertEqual(plan(0, Position(1000000, 700000, 0)).rows[0][2], "510300")

    def test_twap_only_uses_etf_and_skips_lunch(self):
        start = TIMES.index("11:30")
        end, reason = estimate([10000]*240, start, 6600, .33)
        self.assertEqual(TIMES[end], "13:01")
        self.assertEqual(reason, "历史同期量")
        self.assertEqual(estimate([np.nan]*240, 1, 1000, .33)[0], 10)
        self.assertEqual(estimate([0]*240, 5, 1000, .33)[0], 239)
        self.assertEqual(plan(cfg=Policy(lots=1, open_algo="GPercent", open_rate=.2)).rows[1][-1], .2)

    def test_means_and_quantiles_exclude_today_and_respect_roll(self):
        days = pd.bdate_range("2026-08-31", periods=62)
        data = pd.concat([pd.DataFrame(dict(trade_date=str(d.date()), anchor_date=str(days[i-1].date()),
                            minute_end=minute_labels(d.date()), series="IF00", contract="old" if i < 30 else "new",
                            etf_volume_shares=(i*1000+np.arange(240)), index_annualized_pct=i,
                            etf_annualized_pct=-i)) for i, d in enumerate(days[1:], 1)], ignore_index=True)
        frame = volume_profile(data)
        today = frame.iloc[-240:]
        self.assertEqual(today.mean3.iloc[7], 59007)
        self.assertEqual(today.mean30.iloc[7], 45507)
        self.assertAlmostEqual(today.expected.iloc[7], 45507*59059.5/45559.5)
        events = intentions(frame, Strategy())
        self.assertTrue(events.iloc[:-240].信号.isna().all())
        self.assertEqual(events.iloc[-1].样本数, 14400)
        self.assertAlmostEqual(events.iloc[-1].开仓线, np.percentile(np.repeat(np.arange(1,61),240), 15))
        self.assertEqual(events.iloc[-240].信号, 0)
        self.assertEqual(intentions(frame, Strategy(spot="etf")).iloc[-240].信号, 1)
        self.assertTrue(pd.isna(events.iloc[-239].信号))


class Simulation(TestCase):
    # Original scenarios deliberately open on T-2. Preserve the earlier 1-day setting here.
    @classmethod
    def setUpClass(cls):
        parent = LOCAL_ARTIFACTS / "validation/2026-12-15/minute_etf_basis"
        parent.mkdir(parents=True, exist_ok=True)
        temp = TemporaryDirectory(dir=parent)
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        parts = []
        for n in (14, 15, 16, 17, 18):
            sample, _ = fixture(date(2026, 12, n), date(2026, 12, 11 if n == 14 else n-1))
            f = sample[4]
            f["etf_volume_shares"] = 1_000_000.
            f["future_volume"] = 50.
            f["index_annualized_pct"] = np.tile(np.arange(240), 16)
            f["etf_close"] = 4. if n == 14 else 5.
            if n == 16:
                f["index_annualized_pct"] = -10.
                f.loc[f.minute_end.dt.hour.ge(13), "index_annualized_pct"] = 500.
            if n == 17:
                f["index_annualized_pct"] = -20.
            parts.append(f)
        save_month(cls.root, parts)

    def test_signal_to_fills_and_expiry(self):
        result = run_strategy(self.root, "2026-12-14", "2026-12-18", Strategy(window=2),
                              Policy(opportunity_minutes=None, no_open_days=1, lots=1, open_minutes=1, close_minutes=1))
        orders = result["指令"]
        self.assertEqual(orders.数量.tolist(), [1,240000,1,240000])
        self.assertEqual(orders.开始.tolist(), ["09:32","09:32","14:30","14:30"])
        self.assertEqual(orders.日期.unique().tolist(), ["2026-12-16", "2026-12-17"])
        self.assertIn("ETF 日内反向，两腿作废", result["决策"].处理.tolist())
        self.assertEqual(result["组合"].ETF底仓.iloc[0], 25000000)
        self.assertEqual(result["组合"].ETF偏离.iloc[-1], 0)
        self.assertEqual(result["每日"].ETF损益.iloc[1], 0)
        self.assertEqual(result["每日"].额度本金.iloc[0], 1e8)
        exported = export_results(result, self.root)
        replay = run_backtest(normalize_signals(exported/"指令.csv"), self.root, Settings(share_unit=100))
        self.assertAlmostEqual(result["绩效"].净损益.iloc[0], replay["绩效"].净损益.iloc[0])

    def test_insufficient_history_and_no_baseline_pnl(self):
        result = run_strategy(self.root, "2026-12-14", "2026-12-18")
        self.assertTrue(result["指令"].empty)
        self.assertEqual(result["每日"].净损益.sum(), 0)
        self.assertTrue(result["每日"].实际净值.eq(1).all())

    def test_remainder_and_no_etf_short_when_liquidity_is_low(self):
        result = run_strategy(self.root, "2026-12-16", "2026-12-17", Strategy(window=2),
                              Policy(opportunity_minutes=None, no_open_days=1, initial_shares=240000, lots=10, open_minutes=1,
                                     close_minutes=1), Settings(sync=False, etf_limit=.01))
        self.assertEqual(result["订单"].数量.tolist(), [1,240000,1,10000])
        self.assertEqual(result["订单"].成交.tolist(), [1,10000,1,10000])
        self.assertEqual(result["组合"].ETF实仓.tolist(), [230000,240000])
        self.assertFalse(result["组合"].临期未清.any())
        self.assertEqual(result["组合"].期货手数.tolist(), [0,0])

    def test_incomplete_exit_is_disclosed_not_fabricated(self):
        result = run_strategy(self.root, "2026-12-16", "2026-12-17", Strategy(window=2),
                              Policy(opportunity_minutes=None, no_open_days=1, lots=1, open_minutes=1, close_minutes=1, close_algo="GPercent",
                                     close_rate=0), Settings(etf_limit=.33))
        self.assertTrue(result["组合"].临期未清.iloc[-1])
        self.assertEqual(result["组合"].ETF偏离.iloc[-1], -240000)
        self.assertEqual(result["组合"].期货手数.iloc[-1], 1)
        self.assertEqual(result["参数"].组数.iloc[0], 2)
        self.assertEqual(result["每日"].额度本金.iloc[0], 1e8)

    def test_gpercent_and_null_prior_no_trade(self):
        result = run_strategy(self.root, "2026-12-16", "2026-12-17", Strategy(window=2),
                              Policy(opportunity_minutes=None, no_open_days=1, lots=1, open_algo="GPercent", open_rate=.5, close_minutes=1))
        self.assertEqual(result["订单"].算法.tolist(), ["GPercent","GPercent","TWAP","TWAP"])
        self.assertEqual(result["订单"].成交.tolist(), [1,240000,1,240000])
        self.assertEqual(result["初步信号"].信号.dropna().tolist(), [1.,0.,1.])
        self.assertEqual(result["初步信号"].信号.isna().sum(), 477)

    def test_chart_shares_are_not_lots(self):
        data = chart_data(self.root, date(2026,12,17), date(2026,12,17), "IF00", "index_basis_points")
        self.assertEqual(len(data), 240)
        self.assertTrue(data.etf_volume_shares.eq(1000000).all())
        self.assertTrue(data.mean3.eq(1000000).all())
        self.assertTrue(data.mean30.isna().all())
        view = Mock(points=data.rename(columns={"index_basis_points":"value"}))
        view.canvas.winfo_width.return_value = 800
        view.canvas.winfo_height.return_value = 440
        BasisChart.draw(view)
        BasisChart.hover(view, Mock(x=100))
        self.assertIn("1,000,000 份", view.notice.set.call_args.args[0])
        self.assertIn("50 手", view.notice.set.call_args.args[0])

    def test_split_workflow(self):
        data, lines = generate(self.root, "2026-12-16", "2026-12-17", Strategy(window=2))
        self.assertEqual(len(lines), 2)
        path = self.root / "intents.csv"
        data.to_csv(path, encoding="utf-8-sig", index=False)
        kind, imported = read_inputs([path])
        self.assertEqual(kind, "初步信号")
        self.assertEqual(imported.信号.dropna().tolist(), [1, 0, 1])
        self.assertEqual(imported.信号.isna().sum(), 477)
        self.assertEqual(read_inputs([EXAMPLE])[0], "指令")
        with self.assertRaises(ValueError):
            read_inputs([path, EXAMPLE])
        with patch(__package__+".strategy.intentions", side_effect=AssertionError):
            result = run_intents(self.root, imported, Policy(opportunity_minutes=None, no_open_days=1, lots=1, open_minutes=1, close_minutes=1))
        self.assertEqual(result["指令"].数量.tolist(), [1, 240000, 1, 240000])
        self.assertNotIn("分位", result)

    def test_sparse_intents_keep_session_feedback(self):
        data, _ = generate(self.root, "2026-12-16", "2026-12-16", Strategy(window=2))
        policy = Policy(opportunity_minutes=None, no_open_days=1, initial_shares=240000, lots=1, open_minutes=1, close_minutes=1)
        result = run_intents(self.root, data.iloc[:1], policy, Settings(sync=False, etf_limit=.01), through="2026-12-17")
        self.assertEqual(result["组合"].ETF实仓.tolist(), [230000, 240000])
        self.assertEqual(result["指令"].数量.tolist(), [1, 240000, 1, 10000])
        with self.assertRaises(ValueError):
            run_intents(self.root, data, through="2026-12-15")

    def test_snapshot_conversion(self):
        data, _ = generate(self.root, "2026-12-16", "2026-12-16", Strategy(window=2))
        row = data.iloc[0]
        frame = pd.DataFrame([["IF2612", 240000, 240000, 0, 0, 0]], columns=SNAPSHOT)
        decision = decide_at(self.root, row, Policy(opportunity_minutes=None, no_open_days=1, lots=1), *snapshot(frame))
        self.assertEqual(decision.orders().数量.tolist(), [1, 240000])
        frame["在途"] = 1
        self.assertTrue(decide_at(self.root, row, Policy(opportunity_minutes=None), *snapshot(frame)).orders().empty)
        frame["实际合约"] = "IF2701"
        with self.assertRaisesRegex(ValueError, "不符"):
            decide_at(self.root, row, Policy(opportunity_minutes=None), *snapshot(frame))

    def test_reject_bad_intents(self):
        data, _ = generate(self.root, "2026-12-16", "2026-12-16", Strategy(window=2))
        for invalid in (data.assign(信号="O"), data.assign(ETF="510500"), data.assign(时间="12:00"),
                        pd.concat([data, data])):
            with self.assertRaises(ValueError):
                normalize_intents(invalid)

    def test_switch_replay_input(self):
        panel = Mock(busy=False, controls=[], sim_controls=[Mock(),Mock()], result={"每日": pd.DataFrame()})
        with patch(__package__+".backtest_ui.show"):
            BacktestPanel.receive(panel, "指令", normalize_signals(EXAMPLE))
            self.assertEqual(panel.result, {})
            BacktestPanel.enable(panel)
            panel.direct.configure.assert_called_with(state="normal")
            panel.joint.configure.assert_called_with(state="disabled")
            panel.busy = True
            with self.assertRaises(ValueError):
                BacktestPanel.receive(panel, "指令", normalize_signals(EXAMPLE))

    @skipUnless(find_spec("openpyxl"), "Excel 支持为可选依赖")
    def test_excel_inputs(self):
        data, _ = generate(self.root, "2026-12-16", "2026-12-16", Strategy(window=2))
        path = self.root / "signals.xlsx"
        data.to_excel(path, index=False)
        pd.testing.assert_frame_equal(read_inputs([path])[1], data)
        instructions = normalize_signals(EXAMPLE)
        instructions.to_excel(path, index=False)
        pd.testing.assert_frame_equal(read_inputs([path])[1], instructions)

    def test_return_preserves_result_and_inputs(self):
        result = {"每日":pd.DataFrame({"日期":["2026-12-10"]})}
        panel = Mock(result=result,kind="初步信号",pages={"输入":Mock()})
        panel.body.pack_slaves.return_value = [panel.chart]
        panel.nav.selection.return_value = ("输入",)
        panel.nav.item.return_value = "信号导入"
        panel.select.side_effect = lambda: BacktestPanel.select(panel)
        BacktestPanel.return_to_settings(panel)
        panel.nav.item.assert_any_call("回测设置",open=True)
        panel.nav.selection_set.assert_called_once_with("输入")
        panel.nav.see.assert_called_once_with("输入")
        panel.pages["输入"].pack.assert_called_once()
        panel.chart.pack_forget.assert_called_once()
        panel.choose.assert_not_called()
        panel.picker.set.assert_not_called()
        panel.policy.switch.assert_not_called()
        self.assertIs(panel.result,result)
        BacktestPanel.invalidate(panel)
        self.assertFalse(panel.result)

    def test_navigation_by_mode(self):
        panel = Mock()
        panel.nav.get_children.return_value = ()
        for kind, completed in (("指令", False), ("指令", True), ("初步信号", True)):
            panel.kind = kind
            panel.result = {"每日": True} if completed else {}
            panel.nav.insert.reset_mock()
            BacktestPanel.navigation(panel)
            items = [call.kwargs["iid"] for call in panel.nav.insert.call_args_list]
            self.assertEqual("收益分析" in items, completed)
            self.assertEqual("决策追溯" in items, kind == "初步信号")
            self.assertEqual("组合" in items, kind == "初步信号")
            panel.nav.selection_set.assert_called_with("净值" if completed else "输入")
