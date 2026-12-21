"""Synthetic audit. Expected values use fixtures, cash flows and contract rules only."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import numpy as np
import pandas as pd

from .app_settings import LOCAL_ARTIFACTS
from .backtest import Settings, export_results, run_backtest
from .decision import Policy
from .liquidity import volume_profile
from .research import save_month
from .signals import COLUMNS, INTENT_COLUMNS
from .strategy import Strategy, intentions, run_intents, run_strategy
from .test_backtest import leg
from .test_range import fixture


def session(day, prior):
    sample, _ = fixture(date(2026, 12, day), date(2026, 12, prior), later=day >= 21)
    frame = sample[4].copy()
    frame["etf_volume_shares"] = 1000000.
    return frame


def flags(*events):
    return pd.DataFrame([[f"2026-12-{day}", t, "IF00", "510300", value]
                         for day, t, value in events], columns=INTENT_COLUMNS)


class Audit(TestCase):
    def setUp(self):
        parent = LOCAL_ARTIFACTS / "validation/2026-12-16/minute_etf_basis"
        parent.mkdir(parents=True, exist_ok=True)
        tmp = TemporaryDirectory(dir=parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        import json
        schedule = self.root/".minute_etf_basis"/"next_session.json"
        schedule.parent.mkdir(exist_ok=True)
        schedule.write_text(json.dumps({f"2026-12-{d}": f"2026-12-{n}"
                                        for d, n in [(10,11),(11,14),(14,15),(15,16),(16,17),
                                                     (21,22),(22,23)]}), encoding="utf8")

    def test_01_handoff(self):
        data = session(10, 9)
        times = data.minute_end.dt.strftime("%H:%M")
        data.loc[times == "10:01", "etf_volume_shares"] = 500000
        data.loc[times == "10:02", "etf_volume_shares"] = 300000
        data.loc[times == "15:00", ["future_close", "etf_close"]] = [4000., 4.01]
        save_month(self.root, [data])
        result = run_intents(self.root, flags((10, "10:00", 1)), Policy(opportunity_minutes=None, lots=1, open_minutes=2), Settings(sync=False))
        self.assertEqual(result["成交"][["分钟", "数量"]].values.tolist(),
                         [["10:01", 150000], ["10:02", 1], ["10:02", 99000]])
        self.assertEqual(result["订单"].撤销.tolist(), [0, 51000])
        self.assertEqual(result["组合"].ETF实仓.iloc[0], 25000000-249000)
        daily = result["每日"].iloc[0]
        self.assertEqual(daily.最大占用, 2198490)
        self.assertEqual(daily.收盘敞口, 201510)
        # Close marks less execution costs. One ETF share is the volume unit.
        fees = 3990.399*300*.000023 + 3.9996*249000*.00004
        net = 10*300 - .01*249000 - .399*300 - .0004*249000 - fees
        self.assertAlmostEqual(net, 223.3302309)
        self.assertAlmostEqual(daily.净损益, net)
        self.assertAlmostEqual(daily.手续费, fees)
        self.assertAlmostEqual(daily.滑点成本, 219.30)

    def test_02_history_and_future_mutation(self):
        # Days 1..30, then today's prices. Linear percentiles by sorted rank.
        base = session(10, 9)
        daily = base.loc[base.series.eq("IF00")].reset_index(drop=True)
        dates = pd.bdate_range(end="2026-12-10", periods=32)
        parts = []
        for i in range(1, 32):
            part = daily.copy()
            part["trade_date"] = str(dates[i].date())
            part["anchor_date"] = str(dates[i-1].date())
            part["minute_end"] += dates[i]-dates[-1]
            part["etf_volume_shares"] = i*1000 + np.arange(240)
            part["index_annualized_pct"] = np.arange(240)+240*(i-1) if i <= 30 else -1.
            parts.append(part)
        frame = pd.concat(parts, ignore_index=True)
        def compute():
            profile = volume_profile(frame)
            signals = intentions(profile, Strategy(window=30))
            return profile.tail(240), signals.tail(240)
        first, signals = compute()
        self.assertEqual(first.mean3.iloc[12], 29012)
        self.assertEqual(first.mean30.iloc[12], 15512)
        self.assertAlmostEqual(first.expected.iloc[12], 15512*29059.5/15559.5)
        self.assertAlmostEqual(signals.开仓线.iloc[0], 7199*.15)
        self.assertAlmostEqual(signals.平仓线.iloc[0], 7199*.80)
        frame.loc[frame.index[-100:], ["index_annualized_pct", "etf_volume_shares"]] = 1e9
        revised, after = compute()
        pd.testing.assert_frame_equal(signals.head(140), after.head(140))
        pd.testing.assert_series_equal(first.expected, revised.expected)
        history = session(9, 8)
        history["index_annualized_pct"] = np.tile(np.arange(240), 16)
        base["index_annualized_pct"] = -1.
        def plan():
            save_month(self.root, [history, base])
            return run_strategy(self.root, "2026-12-10", "2026-12-10",
                                Strategy(window=1), Policy(opportunity_minutes=None, lots=1))["指令"].head(2)
        before = plan()
        self.assertEqual(before.开始.tolist(), ["09:32"]*2)
        base.loc[base.minute_end.dt.hour.ge(13), ["index_annualized_pct", "etf_volume_shares",
                                                  "etf_close", "index_close"]] = 1e6
        pd.testing.assert_frame_equal(before, plan())

    def test_03_inventory_and_export(self):
        save_month(self.root, [session(10, 9), session(11, 10)])
        data = flags((10, "10:00", 1), (10, "10:01", 1), (10, "10:03", 0),
                     (11, "09:31", np.nan), (11, "09:32", 0))
        cfg = Settings(sync=False, etf_limit=.01, share_unit=100, quota=100000000)
        out = run_intents(self.root, data, Policy(opportunity_minutes=None, lots=2, initial_shares=300000,
                                                   open_minutes=2, close_minutes=2), cfg)
        self.assertEqual(out["决策"].处理.tolist()[1:4], ["已有在途订单", "窗口结束，期货配平", "ETF 日内反向，两腿作废"])
        self.assertEqual(out["指令"].数量.tolist(), [1, 300000, 1, 20000])
        self.assertEqual(out["指令"].开始.tolist(), ["10:01"]*2+["10:03","09:33"])
        self.assertEqual(out["订单"].组键.unique().tolist(), ["2026-12-10/001", "2026-12-10/002", "2026-12-11/001"])
        shares, lots = 300000, 0
        for day, trades in out["成交"].groupby("日期"):
            for f in trades.itertuples():
                signed = f.数量 if f.方向.startswith("买") else -f.数量
                if f.实际标的 == "510300":
                    shares += signed
                else:
                    lots += signed
            pos = out["组合"].set_index("日期").loc[day]
            self.assertEqual((pos.ETF实仓, pos.期货手数), (shares, lots))
        self.assertEqual((shares, lots), (300000, 0))
        replay = run_backtest(export_results(out, self.root)/"指令.csv", self.root, cfg)
        for key in ("每日", "成交", "持仓", "订单", "指令"):
            pd.testing.assert_frame_equal(out[key], replay[key])
        solo = run_intents(self.root, data.iloc[[0, 3, 4]], Policy(opportunity_minutes=None, lots=1, open_minutes=1, close_minutes=1),
                           Settings(sync=False, etf_limit=0))
        self.assertEqual(solo["指令"].数量.tolist(), [1, 300000, 1])
        self.assertEqual(solo["组合"].期货手数.tolist(), [0, 0])

    def test_04_half_lot(self):
        frames = [session(10, 9), session(11, 10)]
        for frame in frames:
            frame["etf_volume_shares"] = 100000000
        save_month(self.root, frames)
        out = run_intents(self.root, flags((10, "10:00", 1), (11, "10:00", 0)),
                          Policy(opportunity_minutes=None, lots=50, reduce=.29, open_minutes=1))
        # 50 * 29% = 14.5, nearest with ties up.
        self.assertEqual(out["指令"].数量.tolist(), [50, 15000000, 15, 4500000])

    def test_05_volume_boundary(self):
        save_month(self.root, [session(10, 9)])
        order = leg(size=2, algo="GPercent", rate=.009999999999)
        result = run_backtest(pd.DataFrame([order], columns=COLUMNS), self.root)
        self.assertEqual(result["订单"].成交.tolist(), [0])

    def test_06_sync_shared_lunch_and_cutoff(self):
        frame = session(10, 9)
        frame["etf_volume_shares"] = 1000.
        save_month(self.root, [frame])
        def replay(*orders, **opts):
            return run_backtest(pd.DataFrame(orders, columns=COLUMNS), self.root, Settings(**opts))
        pair = [leg(size=4), leg("510300", "卖出", 800, algo="GPercent", rate=.5)]
        self.assertEqual(replay(*pair, sync=False)["订单"].成交.tolist(), [4, 500])
        self.assertEqual(replay(*pair, sync=True)["订单"].成交.tolist(), [2, 400])
        out = replay(leg(size=5, start="11:30", end="13:01"),
                     leg("510300", "买入", 200), leg("510300", "买入", 500, group="002"),
                     leg(size=100, start="14:56", group="003", algo="GPercent", rate=.2),
                     sync=False, fast=True, share_unit=100)
        self.assertEqual(out["成交"][["分钟", "数量"]].values.tolist(),
                         [["10:00", 200], ["10:00", 100], ["10:01", 300], ["10:02", 100],
                          ["11:30", 2], ["13:01", 3], ["14:56", 20], ["14:57", 30]])
        self.assertEqual(out["订单"].撤销.sum(), 50)

    def test_07_forced_exit_reserves_pending_and_calendar_gap(self):
        save_month(self.root, [session(16, 15), session(17, 16)])
        events = flags((16, "10:00", 1), (17, "14:28", 0))
        out = run_intents(self.root, events, Policy(opportunity_minutes=None, no_open_days=1, lots=2, reduce=.5, open_minutes=2, close_minutes=3))
        self.assertEqual(out["指令"].开始.tolist()[-4:], ["14:29"]*2 + ["14:30"]*2)
        self.assertEqual(out["指令"].数量.tolist()[-4:], [1, 300000, 1, 300000])
        self.assertIn("扣除在途", out["决策"].处理.iloc[-1])
        self.assertEqual(out["组合"].ETF偏离.tolist(), [-600000, 0])
        self.assertIn("无日历", out["组合"].下个交易日.iloc[-1])
        save_month(self.root, [session(21, 18)])
        with self.assertRaisesRegex(ValueError, "不连续"):
            run_intents(self.root, events, through="2026-12-21")

    def test_08_cash_ledger(self):
        first, second = session(10, 9), session(11, 10)
        first.loc[first.minute_end.dt.strftime("%H:%M").eq("15:00"), ["future_close", "etf_close"]] = [4000, 4.01]
        second["future_close"], second["etf_close"] = 3970., 4.02
        save_month(self.root, [first, second])
        day = "2026-12-11"
        rows = [leg(size=1), leg("510300", "卖出", 300000), leg(size=1, day=day),
                leg(side="卖平", size=2, group="002", day=day), leg("510300", "买入", 300000, day=day, group="002")]
        out = run_backtest(pd.DataFrame(rows, columns=COLUMNS), self.root, Settings(etf_tax=.0001))
        self.assertEqual(out["成交"].平今手数.tolist(), [0, 0, 0, 1, 0])
        self.assertEqual(out["成交"].平昨手数.tolist(), [0, 0, 0, 1, 0])
        # Independent cash flows. Both day-two futures trades occur in one minute.
        buy1, sell1 = 3990*300*1.0001, 4*300000*.9999
        buy2, sell2, cover = 3970*300*1.0001, 3970*300*.9999, 4.02*300000*1.0001
        fees = [buy1*.000023 + sell1*.00004,
                buy2*.000023 + sell2*(.000023+.00023) + cover*.00004]
        futures = [1200000-buy1, 2*sell2-buy2-1200000]
        etf = [sell1-1203000, 1203000-cover]
        peaks = [2403000, 3970*600+4.02*300000]
        net = [futures[0]+etf[0]-fees[0]-sell1*.0001, futures[1]+etf[1]-fees[1]]
        daily = out["每日"]
        for col, expected in {"期货损益": futures, "ETF损益": etf, "手续费": fees,
                              "印花税": [sell1*.0001, 0], "净损益": net, "最大占用": peaks,
                              "滑点成本": [239.7, (3970*900+4.02*300000)*.0001],
                              "收盘敞口": [-3000, 0]}.items():
            np.testing.assert_allclose(daily[col], expected, atol=1e-7, rtol=0)
        for label, denom in (("实际", peaks), ("额度", [1e8, 1e8])):
            nav = high = 1.
            for i in range(2):
                ret = net[i]/denom[i]
                nav *= 1+ret
                high = max(high, nav)
                for suffix, expected in (("收益率", ret), ("净值", nav), ("回撤", 1-nav/high)):
                    self.assertAlmostEqual(daily[label+suffix].iloc[i], expected, places=12)
            self.assertAlmostEqual(out["绩效"][label+"最大回撤"].iloc[0], 1-nav/high, places=12)
        self.assertAlmostEqual(out["周期"].净损益.iloc[0], sum(net))

    def test_09_saved_strategies(self):
        from unittest.mock import patch
        from .strategy_runner import available, run_saved, saved_intents

        history, target = session(9, 8), session(10, 9)
        for col in ("index_annualized_pct", "etf_annualized_pct"):
            history[col] = np.tile(np.arange(240), 16)
            target[col] = -1.
            target.loc[target.minute_end.dt.hour.ge(13), col] = 500.
        save_month(self.root, [history, target])
        names = ("01_指数低分位开多", "02_ETF低分位开多", "03_指数高分位开空")
        self.assertTrue(set(names) <= set(available()))
        day = "2026-12-10"
        config = Strategy(window=1)
        for name, expected in zip(names, ([1, 0], [1, 0], [0, -1])):
            args = self.root, name, day, day, config
            data, hit, key = saved_intents(*args)
            self.assertFalse(hit)
            self.assertEqual(data.信号.dropna().tolist(), expected)
            with patch(__package__+".strategy_runner._generate", side_effect=AssertionError):
                result = run_saved(*args, Policy(opportunity_minutes=None, lots=1), Settings())
                self.assertTrue(result["参数"].已复用.iloc[0])
                self.assertEqual(result["指令"].数量.iloc[0], 1)
                again = run_saved(*args, Policy(opportunity_minutes=None, lots=2), Settings())
                self.assertEqual(again["指令"].数量.iloc[0], 2)
            path = self.root/".minute_etf_basis"/"signals"/name/(key+".csv")
            path.write_text("broken")
            self.assertFalse(saved_intents(*args)[1])
        self.assertFalse(saved_intents(*args[:-1], Strategy(window=2))[1])
        history["index_annualized_pct"] = -10.
        save_month(self.root, [history])
        self.assertFalse(saved_intents(*args)[1])
        with self.assertRaises(ValueError):
            saved_intents(self.root, "../strategy", day, day, config)

    def test_10_edits_and_bad_strategy(self):
        from unittest.mock import patch
        from .strategy_runner import saved_intents, DIRECTORY

        save_month(self.root, [session(10, 9)])
        args = self.root, "demo", "2026-12-10", "2026-12-10", Strategy(window=1)
        demo = self.root/"demo.py"
        code = (DIRECTORY/"01_指数低分位开多.py").read_bytes()
        with patch(__package__+".strategy_runner.DIRECTORY", self.root):
            demo.write_bytes(code)
            self.assertFalse(saved_intents(*args)[1])
            self.assertTrue(saved_intents(*args)[1])
            demo.write_bytes(code+b"\n# edited")
            self.assertFalse(saved_intents(*args)[1])
            demo.write_text("def generate(front, config): return front")
            with self.assertRaisesRegex(ValueError, "五列"):
                saved_intents(*args)

    def test_11_calendar_gap_and_real_contract_roll(self):
        # Synthetic long weekend: next session after the 15th is expiry on the 18th.
        first, last = session(14, 11), session(15, 14)
        save_month(self.root, [first, last])
        data = flags((14, "10:00", 1), (15, "15:00", np.nan))
        calendar = self.root/".minute_etf_basis"/"next_session.json"
        calendar.write_text("{}", encoding="utf8")
        unknown = run_intents(self.root, data, Policy(opportunity_minutes=None, lots=1, no_open_days=1))
        self.assertIn("无日历", unknown["组合"].下个交易日.iloc[-1])
        self.assertEqual(unknown["组合"].期货手数.iloc[-1], 1)
        calendar.write_text('{"2026-12-15":"2026-12-18","2026-12-21":"2026-12-22","2026-12-22":"2026-12-23"}', encoding="utf8")
        known = run_intents(self.root, data, Policy(opportunity_minutes=None, lots=1, no_open_days=1))
        self.assertEqual(known["指令"].开始.tolist()[-2:], ["14:30", "14:30"])
        self.assertEqual(known["组合"].期货手数.iloc[-1], 0)
        save_month(self.root, [session(18, 15), session(21, 18)])
        rolled = run_intents(self.root, flags((14, "10:00", 1), (21, "09:31", -1)), Policy(opportunity_minutes=None, lots=1, no_open_days=1))
        self.assertEqual(rolled["组合"].期货手数.tolist(), [1, 0, 0, -1])
        self.assertEqual(rolled["组合"].ETF偏离.tolist(), [-300000, 0, 0, 300000])
        codes = rolled["成交"].实际标的
        self.assertEqual(codes[codes.str.startswith("IF")].tolist(), ["IF2612", "IF2612", "IF2701"])

    def test_confirmation_retries_only_the_unfilled_target(self):
        from dataclasses import replace
        from .strategy import generate
        from .strategy_runner import run_saved
        past = session(9,8).assign(index_annualized_pct=0.)
        today = session(10,9).assign(index_annualized_pct=-20.,future_volume=1.)
        save_month(self.root,[past,today])
        config = Strategy(window=1)
        day = "2026-12-10"
        policy = Policy(opportunity_minutes=None, initial_shares=3000000,lots=3,open_minutes=1)
        cfg = Settings(instant=True,etf_limit=1.)
        def run(mode):
            return run_saved(self.root,"01_指数低分位开多",day,day,
                             replace(config,trigger=mode),policy,cfg)
        original = run("原始穿越")
        self.assertTrue(original["成交"].empty)
        result = run("成交确认")
        self.assertEqual(result["参数"].触发模式.iloc[0],"成交确认")
        orders = result["订单"]
        self.assertEqual(orders.loc[orders.方向.eq("买开"),"数量"].tolist(),[3,2,1])
        self.assertEqual(result["成交"].分钟.unique().tolist(),["09:32","09:33","09:34"])
        self.assertEqual(result["组合"].期货手数.iloc[-1],3)
        self.assertEqual(result["分位复核"].iloc[90]["当前分位%"],0.)
        self.assertEqual(run("持续条件")["组合"].期货手数.iloc[-1],10)
        data,_ = generate(self.root,day,day,config)
        advanced = run_intents(self.root,data,replace(policy,long_limit=.5),replace(cfg,guaranteed=True))
        self.assertEqual(advanced["成交"].分钟.tolist(),["09:32","09:32"])
        self.assertEqual(advanced["成交"].数量.iloc[0],5)

    def test_confirmation_expires_and_waits_for_pending_orders(self):
        from dataclasses import replace
        past = session(9,8)
        past["index_annualized_pct"] = np.tile(np.arange(240),16)
        today = session(10,9).assign(index_annualized_pct=100.)
        today.loc[today.minute_end.dt.strftime("%H:%M").eq("09:31"),"index_annualized_pct"]=-20.
        save_month(self.root,[past,today])
        day = "2026-12-10"
        policy = Policy(opportunity_minutes=None, lots=2,open_minutes=4)
        out = run_strategy(self.root,day,day,Strategy(window=1),policy,Settings(instant=True))
        self.assertTrue(out["订单"].empty)
        save_month(self.root,[today.assign(index_annualized_pct=-20.)])
        out = run_strategy(self.root,day,day,Strategy(window=1),policy,Settings(unlimited=True))
        self.assertEqual(len(out["订单"]),2)
        self.assertEqual(out["组合"].期货手数.iloc[-1],2)
        out = run_strategy(self.root,day,day,Strategy(window=1),replace(policy,no_open_days=10))
        self.assertTrue(out["订单"].empty)

    def test_independent_simulation_options(self):
        from .execution import Order
        from .strategy_ui import SimulationMenu
        from unittest.mock import Mock
        menu = Mock(flags=[Mock() for _ in SimulationMenu.labels])
        menu.full.get.return_value = False
        for flag in menu.flags:
            flag.get.return_value = False
        SimulationMenu.toggle(menu)
        for flag in menu.flags:
            flag.set.assert_called_once_with(True)
        menu.full.set.assert_not_called()
        o = Order("2026-12-10","001","IF00","买开",10,"10:00","10:01","TWAP",None,"IF2612",1)
        def amount(**kw):
            return o.plan("10:00",(4000.,2),0,Settings(**kw))
        self.assertEqual([amount(),amount(unlimited=True),amount(guaranteed=True),
                          amount(instant=True),amount(instant=True,unlimited=True)],[2,5,10,2,10])
        self.assertEqual(o.plan("10:00",(np.nan,0),0,Settings(guaranteed=True)),0)

    def test_ideal_review(self):
        from .trade_review import prepare
        from .strategy_ui import SimulationMenu
        from unittest.mock import Mock
        menu = Mock(flags=[Mock() for _ in SimulationMenu.labels])
        for flag in menu.flags:
            flag.get.return_value = True
        menu.full.get.return_value = True
        cfg = SimulationMenu.settings(menu,Settings())
        rows = flags((10,"10:00",1),(11,"10:02",0))
        save_month(self.root,[session(10,9).assign(etf_volume_shares=0.,index_annualized_pct=-8.),
                              session(11,10).assign(etf_volume_shares=0.,index_annualized_pct=-2.)])
        for data in (rows,rows.assign(目标仓位=[.25,0.])):
            out = run_intents(self.root,data,Policy(opportunity_minutes=None, initial_shares=1200000,fraction=.25,reduce=.25),cfg)
            fills = out["成交"]
            self.assertEqual(fills.分钟.tolist(),["10:00"]*2+["10:02"]*2)
            self.assertEqual(fills.数量.tolist(),[4,1200000]*2)
            self.assertEqual(fills.手续费.sum()+fills.滑点成本.sum(),0)
            curves,_ = prepare(self.root,out)
            self.assertIn("IF2612",curves)
            self.assertEqual(out["开平基差"].年化变化百分点.tolist(),[6.])
            self.assertAlmostEqual(out["开平基差"].双腿净损益元.iloc[0],out["周期"].净损益.iloc[0])
            self.assertEqual(out["组合"].ETF偏离.iloc[-1],0)

    def test_12_picker_run_without_tk(self):
        from unittest.mock import Mock, patch
        from .backtest_ui import BacktestPanel, PARAMETERS

        def field(value):
            obj = Mock()
            obj.get.return_value = value
            return obj

        save_month(self.root, [session(10, 9)])
        panel = Mock(kind="初步信号", sim_controls=[], controls=[], picker=field("01_指数低分位开多"),
                     end=field(""), sync=field(False), fast=field(False), twap_at_close=field(True))
        panel.config_vars = {k: field(v) for k, v in dict(product="IF", window="1", first="2026-12-10",
                              last="2026-12-10", entry="15", exit="80").items()}
        panel.inputs = {k: field(str(getattr(Settings(), k)*scale)) for k, _, scale in PARAMETERS}
        panel.simulation.settings.side_effect = lambda cfg: cfg
        panel.simulation.policy.side_effect = lambda policy: policy
        panel.policy.values.return_value = Policy()
        panel.root_path.return_value = self.root
        with patch(__package__+".backtest_ui.show"):
            for hit in (False, True):
                BacktestPanel.run(panel)
                result, review = panel.start.call_args.args[0](Mock())
                self.assertTrue(review[1].empty)
                self.assertEqual(result["参数"].已复用.iloc[0], hit)
                self.assertTrue(result["指令"].empty)
                self.assertEqual(result["每日"].实际净值.iloc[0], 1)

    def test_13_default_expiry_and_custom_time(self):
        from .strategy import decide_at
        from .decision import Position
        save_month(self.root, [session(d, d-1) for d in (15,16,17,18)])
        data = flags((15, "10:00", 1), (16, "10:00", 1), (17, "15:00", np.nan), (18, "10:00", -1))
        out = run_intents(self.root, data, Policy(opportunity_minutes=None, lots=1, add=True))
        self.assertEqual(out["组合"].临期阶段.tolist(), ["正常","T-2","T-1","到期日"])
        self.assertEqual(out["组合"].临期禁开.tolist(), [False,True,True,True])
        self.assertEqual(out["组合"].期货手数.tolist(), [1,1,0,0])
        self.assertEqual(out["指令"].开始.tolist(), ["10:01"]*2+["14:30"]*2)
        self.assertFalse(run_intents(self.root, data.iloc[1:])["指令"].shape[0])
        custom = Policy(opportunity_minutes=None, lots=1, force_days=2, force_time="13:01")
        changed = run_intents(self.root, data, custom)
        self.assertEqual(changed["指令"].开始.tolist()[-2:], ["13:01"]*2)
        self.assertEqual(changed["组合"].期货手数.tolist(), [1,0,0,0])
        self.assertEqual(changed["参数"].force_days.iloc[0], 2)
        pos = Position(600000,300000,1)
        order = decide_at(self.root, flags((16, "11:30", np.nan)).iloc[0], custom, "IF2612", pos)
        self.assertEqual(order.orders().开始.tolist(), ["13:01"]*2)
        carried = Position(600000, 442700, 0)
        retry = decide_at(self.root, flags((18, "09:31", np.nan)).iloc[0], custom, "IF2612", carried)
        self.assertEqual(retry.orders().数量.tolist(), [157300])
        self.assertEqual(retry.orders().开始.tolist(), ["09:32"])
        for invalid in (dict(force_days=3), dict(force_time="12:30"), dict(no_open_days=0)):
            with self.assertRaises(ValueError):
                Policy(**invalid)

    def test_14_expiry_diagnostic_and_sides(self):
        save_month(self.root, [session(d, d-1) for d in (15,16,17,18)])
        with self.assertRaisesRegex(ValueError, "到期未清.*1 手.*0/1"):
            run_intents(self.root, flags((15,"10:00",1),(18,"10:00",np.nan)),
                        Policy(opportunity_minutes=None, lots=1, close_algo="GPercent", close_rate=0))
        for mode, signal, side in [("只买基差",-1,"卖开"),("只卖基差",1,"买开")]:
            events = flags((15,"09:31",-signal),(15,"10:00",signal),(16,"10:00",-signal))
            result = run_intents(self.root, events, Policy(opportunity_minutes=None, min_ratio=int(signal < 0), max_ratio=1+int(signal < 0), lots=1))
            self.assertEqual(result["指令"].方向.iloc[0], side)
            self.assertEqual(result["组合"].期货手数.tolist(),[signal,0])
            self.assertIn("拦截反向", result["决策"].处理.iloc[0])

    def test_15_nonconsecutive_dates(self):
        save_month(self.root, [session(11,10),session(14,11),session(18,14)])
        result = run_intents(self.root, flags((11,"10:00",1),(18,"10:00",np.nan)), Policy(opportunity_minutes=None))
        self.assertEqual(result["组合"].临期阶段.tolist(), ["T-2","T-1","到期日"])
        self.assertTrue(result["指令"].empty)
        save_month(self.root, [session(21,18)])
        calendar = self.root/".minute_etf_basis"/"next_session.json"
        calendar.write_text("{}", encoding="utf8")
        unknown = run_intents(self.root, flags((21,"10:00",1)))
        self.assertEqual(unknown["组合"].临期阶段.iloc[0], "日历不足")
        self.assertTrue(unknown["指令"].empty)

    def test_16_directional_batches_restore_exact_base(self):
        from .strategy import BatchStrategy
        from .strategy_runner import BATCH, run_saved

        frames = [session(n, n-1) for n in (9,10,11)]
        for frame in frames:
            frame["etf_volume_shares"] = 10000000.
            frame["index_annualized_pct"] = frame.minute_end.rank(method="dense")
        name, = BATCH
        for product in ("IC", "IM"):
            sign = 1 if product == "IC" else -1
            for frame, times, extreme in [(frames[1], ["09:58","09:59","10:02","10:08"], -999*sign),
                                          (frames[2], ["09:35","09:40","09:45"], 999*sign)]:
                mask = frame.series.eq(product+"00")
                frame.loc[mask, "index_annualized_pct"] = np.roll(np.arange(240), 95)
                frame.loc[mask & frame.minute_end.dt.strftime("%H:%M").isin(times), "index_annualized_pct"] = extreme
            save_month(self.root, frames)
            conf = BatchStrategy(product, 1, 15, 80,
                                 "10:00", "10:03")
            policy = Policy(opportunity_minutes=None, initial_shares=1600022, min_ratio=int(sign < 0), max_ratio=1+int(sign < 0), fraction=.25, reduce=.5, open_minutes=1,
                            close_minutes=1, initial_cash=100000000)
            result = run_saved(self.root, name, "2026-12-10", "2026-12-11", conf, policy, Settings())
            orders = result["指令"]
            futures = orders[orders.标的.str.startswith(product)]
            self.assertEqual(futures.开始.tolist()[:2], ["10:00","10:03"])
            self.assertEqual(futures.数量.tolist(), [2,2,2,1,1])
            self.assertEqual(result["组合"].期货手数.tolist(), [sign*4,0])
            self.assertEqual(result["组合"].ETF实仓.tolist(), [1600022-sign*800000,1600022])
            self.assertEqual(result["组合"].零头寸.tolist(), [False,True])
            self.assertEqual(result["组合"].当日开仓手数.tolist(), [4,0])
            self.assertEqual(result["组合"].当日平仓手数.tolist(), [0,4])
            self.assertTrue(result["参数"].batch_by_base.iloc[0])
            self.assertEqual(result["参数"].max_ratio.iloc[0], 1+int(sign < 0))

    def test_17_no_fast_open_after_cutoff(self):
        save_month(self.root, [session(10,9)])
        policy = Policy(opportunity_minutes=None, initial_shares=1200000, batch_by_base=True, fraction=.5, add=True,
                        open_start="10:00", open_end="10:00")
        result = run_intents(self.root, flags((10,"09:58",1),(10,"09:59",1),(10,"10:00",1)),
                             policy, Settings(sync=False, fast=True,etf_limit=.1))
        self.assertEqual(result["成交"].分钟.unique().tolist(), ["10:00", "10:01"])
        self.assertEqual(result["成交"].方向.iloc[-1], "卖平")
        self.assertEqual(result["订单"].撤销.tolist(), [0,500000,0])
        self.assertEqual(result["组合"].ETF偏离.iloc[0], -100000)
        self.assertEqual(result["订单"].快速成交.sum(), 0)

    def test_18_batch_parameters(self):
        from .strategy import BatchStrategy
        with self.assertRaises(ValueError):
            BatchStrategy("IC",60,15,80,"09:32","15:00", 10, 5)
        with self.assertRaises(ValueError):
            BatchStrategy("IM",60,15,80,"13:01","11:30")
        with self.assertRaises(ValueError):
            BatchStrategy("IM",60,15,80,"12:30","15:00")

    def test_19_cancel_after_fill_and_balance_excess(self):
        save_month(self.root, [session(10,9), session(11,10)])
        for change in (0, -1):
            data = flags((10,"10:00",1), (10,"10:01",1), (10,"10:02",change), (11,"09:31",np.nan))
            out = run_intents(self.root, data, Policy(opportunity_minutes=None, lots=8, open_minutes=4, initial_cash=12345678),
                              Settings(sync=False, etf_limit=.1, fast=True))
            orders = out["订单"]
            self.assertEqual(orders.成交.tolist(), [4,200000,3])
            self.assertEqual(orders.撤单分钟.tolist(), ["10:02","10:02",""])
            self.assertEqual(orders.方向.tolist(), ["买开","卖出","卖平"])
            self.assertEqual(orders.参与率.iloc[-1], .30)
            replay = run_backtest(export_results(out, self.root)/"撤单回放.csv", self.root,
                                  Settings(sync=False, etf_limit=.1, fast=True, share_unit=100, quota=12345678),
                                  through="2026-12-11")
            for table in ("每日", "订单", "成交", "持仓"):
                pd.testing.assert_frame_equal(out[table], replay[table])
            self.assertEqual(out["成交"].分钟.iloc[-1], "10:03")
            self.assertEqual(out["组合"].ETF偏离.tolist(), [-200000,-200000])
            self.assertEqual(out["组合"].期货手数.tolist(), [1,1])
            self.assertAlmostEqual(out["每日"].额度收益率.iloc[0], out["每日"].净损益.iloc[0]/12345678)

    def test_20_cancel_and_top_up_missing_futures(self):
        save_month(self.root, [session(10,9)])
        out = run_intents(self.root, flags((10,"10:00",-1), (10,"10:01",0)),
                          Policy(opportunity_minutes=None, lots=4, open_algo="GPercent", open_rate=.6, balance_rate=.01),
                          Settings(sync=False))
        self.assertEqual(out["订单"].成交.tolist(), [4,600000,2])
        self.assertEqual(out["组合"].期货手数.tolist(), [-2])
        self.assertEqual(out["成交"].分钟.tolist()[-2:], ["10:02","10:03"])
        frame = session(10,9)
        frame["future_volume"] = 2.
        save_month(self.root, [frame])
        out = run_intents(self.root, flags((10,"10:00",-1),(10,"10:01",0)),
                          Policy(opportunity_minutes=None, lots=8, open_algo="GPercent", open_rate=.9, balance_rate=.5), Settings(sync=False))
        self.assertEqual(out["订单"].成交.tolist(), [1,900000,2])
        self.assertEqual(out["组合"].期货手数.tolist(), [-3])

    def test_21_limits_and_add(self):
        save_month(self.root, [session(10,9)])
        data = flags((10,"10:00",1), (10,"10:03",1), (10,"10:06",1))
        for lower, upper, lots in ((1,1,0),(.5,1.5,2),(0,2,3)):
            out = run_intents(self.root, data, Policy(opportunity_minutes=None, initial_shares=1200022, min_ratio=lower,
                                                      max_ratio=upper, lots=1, open_minutes=1))
            self.assertEqual(out["组合"].期货手数.iloc[0], lots)
            self.assertEqual(out["组合"].ETF实仓.iloc[0], 1200022-300000*lots)
        for args in (dict(min_ratio=1.1), dict(max_ratio=.9), dict(balance_rate=0)):
            with self.assertRaises(ValueError):
                Policy(**args)

    def test_22_pending_close_cancelled_on_reentry(self):
        save_month(self.root, [session(10,9), session(11,10)])
        data = flags((10,"10:00",1), (11,"10:00",0), (11,"10:01",1))
        out = run_intents(self.root, data, Policy(opportunity_minutes=None, lots=4, open_minutes=4, close_minutes=4))
        self.assertEqual(out["订单"].成交.tolist(), [4,1200000,1,300000])
        self.assertEqual(out["订单"].撤单分钟.tolist()[-2:], ["10:01","10:01"])
        self.assertEqual(out["组合"].期货手数.tolist(), [4,3])

    def test_23_both_directions_from_one_script(self):
        from .strategy import BatchStrategy
        from .strategy_runner import BATCH, run_saved
        frames = [session(n, n-1) for n in (8,9,10,11)]
        for frame in frames:
            frame["index_annualized_pct"] = frame.minute_end.rank(method="dense")
            frame["etf_volume_shares"] = 10000000.
        frames[2]["index_annualized_pct"] = 241-frames[2]["index_annualized_pct"]
        save_month(self.root, frames)
        config = BatchStrategy("IF", 1, 15, 80, "09:32", "09:32")
        policy = Policy(opportunity_minutes=None, initial_shares=1200000, fraction=.25, reduce=1, open_minutes=1, close_minutes=1)
        args = (self.root, next(iter(BATCH)), "2026-12-09", "2026-12-11", config, policy, Settings())
        out = run_saved(*args)
        self.assertEqual(out["组合"].期货手数.tolist(), [1,0,1])
        self.assertTrue(run_saved(*args)["参数"].已复用.iloc[0])
        frames[3]["index_annualized_pct"] *= -1
        frames[3]["index_annualized_pct"] += 241
        save_month(self.root, frames)
        out = run_saved(*args)
        self.assertEqual(out["组合"].期货手数.tolist(), [1,0,-1])
        self.assertFalse(out["参数"].已复用.iloc[0])
        direct = run_strategy(self.root, args[2], args[3], config, policy)
        pd.testing.assert_frame_equal(out["成交"], direct["成交"])

    def test_24_expiry_retries_only_confirmed_etf_residual(self):
        frames = [session(d,d-1) for d in (15,16,17,18)]
        frames[2]["etf_volume_shares"] = 0.
        frames[2].loc[frames[2].minute_end.dt.strftime("%H:%M").eq("14:31"), "etf_volume_shares"] = 142700.
        frames[3].loc[frames[3].minute_end.dt.strftime("%H:%M").le("09:32"), "etf_volume_shares"] = 0.
        save_month(self.root, frames)
        cfg = Settings(sync=False, etf_limit=1., share_unit=100)
        out = run_intents(self.root, flags((15,"10:00",1),(18,"09:31",np.nan)),
                          Policy(opportunity_minutes=None, lots=1, close_minutes=2), cfg)
        self.assertEqual(out["组合"].ETF偏离.tolist(), [-300000,-300000,-157300,0])
        self.assertEqual(out["组合"].期货手数.tolist(), [1,1,0,0])
        last = out["订单"].tail(2)
        self.assertEqual(last.开始.tolist(), ["09:31","09:33"])
        self.assertEqual(last.实际标的.tolist(), ["510300"]*2)
        self.assertEqual(last.数量.tolist(), [157300,157300])
        self.assertEqual(last.成交.tolist(), [0,157300])
        self.assertEqual(last.预计分钟.tolist(), [2,2])
        self.assertEqual(last.首笔成交.tolist(), ["","09:33"])
        self.assertEqual(last.末笔成交.tolist(), ["","09:34"])
        self.assertEqual(last.成交分钟数.tolist(), [0,2])
        replay = run_backtest(out["指令"], self.root, cfg)
        pd.testing.assert_frame_equal(out["成交"], replay["成交"])

    def test_25_separate_half_days_and_clipped_windows(self):
        from .signals import TIMES
        from .liquidity import estimate
        days = pd.bdate_range("2026-01-01", periods=32)
        rows = []
        for i in range(1,32):
            volume = np.arange(240, dtype=float)*100+10000
            if i >= 28:
                volume[:120] *= 2
                volume[120:] *= 3
            rows.append(pd.DataFrame(dict(trade_date=str(days[i].date()), anchor_date=str(days[i-1].date()),
                        minute_end=pd.to_datetime([f"{days[i].date()} {t}" for t in TIMES]),
                        etf_volume_shares=volume)))
        frame = pd.concat(rows, ignore_index=True)
        result = volume_profile(frame).tail(240).expected.to_numpy()
        for i, expected in [(0,10250*2), (117,21550*2), (119,21650*2),
                            (120,22250*3), (121,22300*3), (239,33650*3)]:
            self.assertAlmostEqual(result[i], expected)
        self.assertEqual(estimate(result,119,50000,.5)[0],120)
        frame.loc[frame.minute_end.dt.hour < 12,"etf_volume_shares"] = 0.
        updated = volume_profile(frame).tail(240).expected.to_numpy()
        np.testing.assert_array_equal(updated[120:], result[120:])
        self.assertTrue(np.isnan(updated[:120]).all())
