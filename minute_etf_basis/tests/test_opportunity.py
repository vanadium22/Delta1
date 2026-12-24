"""Synthetic liquidity budgets, execution feedback and chart integration."""
from dataclasses import replace
from unittest import TestCase, mock

import numpy as np

from ..decision import Policy
from ..research import save_month
from ..strategy import Settings, Strategy, run_strategy, run_intents, generate
from .. import test_validation as fixtures
from ..trade_review import Review, prepare, envelope


class Windows(TestCase):
    setUp = fixtures.Audit.setUp
    day = "2026-12-10"
    cfg = Settings(instant=True, full_position=True, unlimited=True, guaranteed=True)
    policy = Policy(initial_shares=1200000, volume_days=2, forecast_rate=.1)

    def market(self, drop=False):
        history = [fixtures.session(day,day-1).assign(etf_volume_shares=volume,
                   index_annualized_pct=np.tile(np.arange(240),16)) for day,volume in [(8,200000.),(9,400000.)]]
        today = fixtures.session(10,9).assign(index_annualized_pct=-1.,etf_volume_shares=9999999.)
        if drop:
            today.loc[today.minute_end.dt.strftime("%H:%M")>="09:42","index_annualized_pct"]=100.
        save_month(self.root,[*history,today,fixtures.session(11,10).assign(index_annualized_pct=500.)])

    def test_frontend_default_execution(self):
        import tkinter as tk
        from ..strategy_ui import SimulationMenu, RESEARCH_START, RESEARCH_END
        self.assertEqual((RESEARCH_START,RESEARCH_END),("2023-01-01","2026-12-01"))
        menu = SimulationMenu(tk.Tcl())
        cfg = menu.settings(Settings())
        self.assertTrue(cfg.full_position and cfg.sync)
        self.assertFalse(cfg.instant or cfg.guaranteed or cfg.unlimited or cfg.fast)
        self.assertEqual((cfg.etf_slip,cfg.future_slip),(0,0))
        self.assertGreater(min(cfg.etf_fee,cfg.open_fee,cfg.close_fee,cfg.today_fee),0)
        menu.toggle()
        self.assertTrue(all(v.get() for v in menu.flags))
        menu.toggle()
        self.assertEqual(menu.settings(Settings()),cfg)
        self.market()
        out = run_intents(self.root,fixtures.flags((10,"09:31",1)),self.policy,cfg)
        fills = out["成交"]
        self.assertGreater(fills.手续费.sum(),0)
        self.assertEqual(fills.滑点成本.sum(),0)
        self.assertTrue(fills.分钟.between("09:32","09:41").all())
        self.assertEqual(out["机会窗口"].申请份.tolist(),[1200000])
        self.assertEqual(out["机会窗口"].委托份.tolist(),[300000])

    def test_ignore_window_is_independent(self):
        import tkinter as tk
        from ..strategy_ui import SimulationMenu
        from ..strategy import decide_at
        from ..decision import Position
        from ..trading.portfolio import Inventory
        from ..trading.simulate import point
        self.market()
        menu = SimulationMenu(tk.Tcl())
        normal = menu.settings(Settings())
        self.assertFalse(menu.policy(self.policy).ignore_opportunity)
        menu.flags[menu.labels.index("忽略交易机会窗口")].set(True)
        p = menu.policy(self.policy)
        self.assertTrue(p.ignore_opportunity)
        self.assertEqual(menu.settings(Settings()),normal)
        data = fixtures.flags((10,"09:32",1))
        pos = Position(1200000,1200000,0)
        single = decide_at(self.root,data.iloc[0],p,"IF2612",pos)
        multi = point(self.root,data,p,Inventory(pos.base,pos.shares,{}),normal)
        for decision in (single,multi):
            self.assertEqual(decision.orders().数量.tolist(),[4,1200000])
        for policy in (p,replace(p,follow="完全跟随")):
            out = run_intents(self.root,data,policy,normal)
            self.assertTrue(out["机会窗口"].empty)
            self.assertEqual(out["指令"].数量.tolist(),[4,1200000])
            self.assertTrue((out["成交"].分钟>"09:32").all())
            self.assertGreater(out["成交"].手续费.sum(),0)
            self.assertTrue(out["参数"].filter(regex="ignore_opportunity$").iloc[0].item())

    def test_ideal_window_wait_and_risk(self):
        import tkinter as tk
        from ..strategy_ui import SimulationMenu
        self.market()
        menu = SimulationMenu(tk.Tcl())
        menu.full.set(False)
        menu.toggle()
        cfg = menu.settings(Settings())
        self.assertFalse(cfg.full_position)
        p = menu.policy(replace(self.policy,lots=1))
        data = fixtures.flags((10,"09:32",1),(10,"09:33",1))
        out = run_intents(self.root,data,p,cfg)
        self.assertEqual(out["成交"].分钟.unique().tolist(),["09:32","09:33"])
        limited = run_intents(self.root,data,replace(p,ignore_opportunity=False),cfg)
        self.assertEqual(limited["成交"].分钟.unique().tolist(),["09:32"])
        for policy in (replace(p,no_open_days=10),replace(p,initial_shares=100)):
            self.assertTrue(run_intents(self.root,data,policy,cfg)["成交"].empty)
        menu.toggle()
        self.assertFalse(menu.policy(self.policy).ignore_opportunity)

    def test_multiple_windows(self):
        self.market()
        data,_ = generate(self.root,self.day,self.day,Strategy(window=1))
        for p in [self.policy,replace(self.policy,follow="完全跟随")]:
            out = run_intents(self.root,data,p,self.cfg)
            w = out["机会窗口"]
            self.assertEqual(list(w.开始),["09:32","09:42","09:52","10:02"])
            self.assertTrue(w.委托份.eq(300000).all())
            self.assertTrue(w.上限市值元.eq(1200000).all())
            self.assertEqual(out["组合"].ETF偏离.iloc[-1],-1200000)
            cfg = replace(self.cfg,full_position=False)
            out = run_intents(self.root,data,replace(p,lots=2,fraction=.5,batch_by_base=True),cfg)
            self.assertEqual(out["组合"].ETF偏离.iloc[-1],-600000)

    def test_next_minute_and_close_slices(self):
        self.market()
        cfg = replace(self.cfg,instant=False)
        data = fixtures.flags((10,"09:31",1),(10,"09:32",1),(10,"09:41",1),
                              (11,"09:31",0),(11,"09:41",0))
        p = replace(self.policy,close_algo="GPercent",close_rate=.006)
        for policy in [p,replace(p,follow="完全跟随")]:
            out = run_intents(self.root,data,policy,cfg)
            w = out["机会窗口"]
            self.assertEqual(w.开始.tolist(),["09:32","09:42"]*2)
            self.assertEqual(w.委托份.tolist(),[300000]*4)
            self.assertEqual(out["组合"].ETF偏离.tolist(),[-600000,0])

    def test_stop_and_short_history(self):
        self.market(True)
        out = run_strategy(self.root,self.day,self.day,Strategy(window=1),self.policy,self.cfg)
        self.assertEqual(out["机会窗口"].委托份.tolist(),[300000])
        out = run_strategy(self.root,self.day,self.day,Strategy(window=1),Policy(),self.cfg)
        self.assertTrue(out["成交"].empty)
        self.assertIn("同期历史量不足",out["机会窗口"].处理.tolist())
        for args in [dict(volume_days=0),dict(opportunity_minutes=0),dict(opportunity_minutes=241)]:
            self.assertRaises(ValueError,Policy,**args)

    def test_lunch_cutoff_and_history(self):
        self.market()
        events = fixtures.flags((10,"11:28",1),(10,"13:01",1),(10,"13:03",1),(10,"14:59",1))
        p = replace(self.policy,volume_days=1,opportunity_minutes=5,open_algo="GPercent",open_rate=.2)
        out = run_intents(self.root,events,p,self.cfg)
        self.assertEqual(out["机会窗口"].结束.tolist(),["13:02","13:07","15:00"])
        self.assertEqual(out["机会窗口"].上限份.tolist(),[400000,400000,160000])
        self.assertEqual(out["机会窗口"].委托份.tolist(),[300000,300000,0])

    def test_close_and_chart(self):
        self.market()
        out = run_strategy(self.root,self.day,"2026-12-11",Strategy(window=1),self.policy,self.cfg)
        r = Review.__new__(Review)
        r.reference = mock.Mock()
        r.reference.get.return_value = "ETF"
        for key in ("canvas","code","day","profit","mode","info"):
            setattr(r,key,mock.Mock())
        r.canvas.winfo_width.return_value=940
        r.canvas.winfo_height.return_value=520
        r.day.get.return_value="全部日期"
        r.code.get.return_value="全历史"
        r.mode.get.return_value=1
        r.profit.current.return_value=0
        r.load(out,prepare(self.root,out))
        self.assertEqual(len(r.times),480)
        self.assertEqual(len(r.cycles),1)
        r.after = mock.Mock(return_value="queued")
        r.pending_draw = None
        r.zoom(mock.Mock(x=496,delta=120))
        r.flush_draw()
        self.assertEqual(len(r.times),312)
        self.assertEqual(r.left,84)
        from .. import trade_review
        r.popup = None
        with mock.patch.object(trade_review.tk,"Toplevel") as top, mock.patch.object(trade_review,"Review") as view:
            r.expand()
            view.return_value.reference.set.assert_called_once_with("ETF")
            top.return_value.state.assert_called_once_with("zoomed")
            self.assertEqual((view.return_value.left,view.return_value.span),(84,312))
            view.return_value.draw.assert_called_once()
        r.begin_drag(mock.Mock(x=300))
        r.pan(mock.Mock(x=2000))
        r.flush_draw()
        self.assertEqual(r.left,0)
        r.pan(mock.Mock(x=-2000))
        r.flush_draw()
        self.assertEqual(r.left,168)
        r.end_drag()
        r.reset_view()
        self.assertEqual(len(r.times),480)
        self.assertEqual(r.left,0)
        self.assertIsNone(r.span)
        self.assertAlmostEqual(r.cycles.净损益.iloc[0],out["每日"].净损益.sum())
        a,b,*_ = r.markers[0]
        r.hover(mock.Mock(x=a,y=b))
        self.assertIn("底仓贡献",r.info.set.call_args.args[0])
        r.profit.current.return_value=1
        r.day.get.return_value="2026-12-11"
        r.mode.get.return_value=0
        r.draw()
        self.assertEqual(len(r.times),240)
        self.assertTrue(r.markers)
        out = run_strategy(self.root,self.day,self.day,Strategy(window=1),Policy(),self.cfg)
        r.day.get.return_value="全部日期"
        r.load(out,prepare(self.root,out))
        self.assertFalse(r.markers)
        self.assertIn(33,envelope(np.arange(100),np.eye(1,100,33)[0],.01))
