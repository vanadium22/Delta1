"""Small deterministic synthetic sessions. These are execution tests, not performance tests."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase, mock
import pandas as pd

from . import test_studio
from ..lab import pairs, manual, studio as s, pair_ui
from ..navigation import preview


def source(role,name):
    return (s.SOURCES/role/(name+".py")).read_text(encoding="utf8")


def spec(signal="signal_template",trading="steps",action=""):
    a = source("signal",signal)
    if action:
        a = a.replace("        rate =",f'        if ctx.time>="09:35": return {action}\n        rate =')
    return manual.inspect(pairs.compose(a,source("trading",trading)))


class Pairs(TestCase):
    setUp = test_studio.Studio.setUp
    setup_data = test_studio.Studio.setup_data

    def window(self):
        self.setup_data()
        p,cfg,z = s.carry3.environment("窗口日内")
        p = replace(p,volume_days=2,initial_shares=6_000_000)
        return s.sample(self.root,"IF",p,5,False),(p,cfg,z)

    def test_trigger(self):
        for mode,want in zip(pairs.MODES,([0,4],[0,1,2,4],[0,2,4],[0,4],[0,2,4],[0,1,2,4])):
            gate = pairs.Trigger()
            seen = []
            for i,v in enumerate([1,2,3,None,1]):
                c = SimpleNamespace(bar=i,minutes_since_last_fill=10,task=pairs.Task(),orders=SimpleNamespace(active=i==2))
                if gate.accept(c,pairs.Open("IF2612","test",v) if v else s.Hold(),mode,2,2):
                    seen.append(i)
            self.assertEqual(seen,want,mode)

    def test_window(self):
        data,env = self.window()
        o = s.execute(self.root,spec(),{},data,env)
        track = o["仓位追踪"]
        self.assertEqual(len(track),720)
        row = track.iloc[3]
        self.assertEqual((row.时间,row.实际仓位,row.在途仓位,row.预计仓位),("09:34",.05,.15,.2))
        self.assertEqual((row.可卖份,row.冻结份,row.在途笔数),(4800000,900000,2))
        self.assertEqual(track.iloc[239].可卖份,1200000)
        self.assertLessEqual(track.预计仓位.max(),.800001)
        events = o["订单反馈"]
        first = events[(events.任务==1)&(events.方向=="买开")]
        self.assertEqual((first.状态=="SUBMITTED").sum(),1)
        self.assertEqual(first.iloc[-1].成交,4)
        self.assertEqual(first.iloc[-1].均价,3990)
        self.assertIn("EXPIRED",events.状态.values)
        self.assertGreaterEqual(events.loc[events.任务==2,"时间"].iloc[0],"09:46")
        self.assertTrue((events.数量==events.成交+events.余量).all())

    def test_interrupt(self):
        data,env = self.window()
        for action,end in [('Hold("结束")',.05),('Close(ctx.codes[0],"退出")',0)]:
            o = s.execute(self.root,spec(action=action),{"trading_lost":"撤销剩余"},data,env)
            events = o["订单反馈"]
            order = events[events.状态=="CANCELLED"].iloc[0]
            self.assertEqual((order.成交,order.余量),(1,3))
            self.assertEqual(o["仓位追踪"].iloc[239].实际仓位,end)
            self.assertEqual(o["仓位追踪"].iloc[5].冻结份,0)

    def test_pairs_and_archive(self):
        data,env = self.setup_data()
        df,info,_ = preview(self.root,"IF","","00")
        self.assertEqual(len(df),240)
        self.assertEqual(list(df),info.字段.tolist())
        self.assertIn("trade_template",[p.stem for p in pair_ui.catalog("trading").values()])
        with mock.patch.object(s,"sample",return_value=data):
            path,out = manual.backtest_pair(s.SOURCES/"signal/signal_template.py",
                s.SOURCES/"trading/trade_template.py",root=self.root,mode="理想日内",scope="全部历史")
        saved,_ = s.restore(path)
        self.assertEqual(len(out["成交"]),12)
        self.assertIn("REJECTED",out["订单反馈"].状态.values)
        pd.testing.assert_frame_equal(saved["仓位追踪"],out["仓位追踪"],check_dtype=False)
        self.assertEqual(len(saved["订单反馈"]),len(out["订单反馈"]))
        self.assertEqual(spec(trading="trade_template").source,(path/"strategy.py").read_text(encoding="utf8"))
        with self.assertRaises(ValueError):
            s.execute(self.root,spec("dual_rank"),{},data,env)
        for a in ("curve_select","dual_rank"):
            for b in ("steps","trade_template"):
                signal = source("signal",a).replace('"warmup":90','"warmup":5')
                pair = s.Spec(pairs.compose(signal,source("trading",b)))
                o = s.execute(self.root,pair,{"signal_days":5},data,env)
                self.assertFalse(o["成交"].empty)
                self.assertNotIn("仓位追踪",s.execute(self.root,pair,{"signal_days":5},data,env,False))

    def test_custom_and_stop(self):
        data,env = self.window()
        out = s.execute(self.root,spec(trading="confirm_then_add"),{},data,env)
        trace = out["仓位追踪"].iloc[:240]
        self.assertAlmostEqual(trace.实际仓位.max(),.5)
        self.assertEqual(trace.loc[trace.目标仓位==.5,"时间"].iloc[0],"09:51")
        self.assertEqual(trace.目标仓位.drop_duplicates().tolist(),[.2,.5,0.])
        out = s.execute(self.root,spec(),{"trading_life":4},data,env)
        self.assertEqual(out["仓位追踪"].iloc[:240].实际仓位.max(),.05)
        with self.assertRaises(ValueError):
            s.evaluate(self.root,spec(),data,env,"窗口日内",{},2,lambda _:None)
        with self.assertRaises(ValueError):
            pairs.component(source("trading","steps").replace("on_bar(self,ctx,signal)","on_bar(self,ctx)"),"trading")

    def test_position_drawing(self):
        from .. import position_view
        data,env = self.window()
        trace = s.execute(self.root,spec(),{},data,env)["仓位追踪"]
        with mock.patch.object(position_view,"tk") as tk, mock.patch.object(position_view,"ttk") as ttk:
            ttk.Combobox.return_value.get.return_value = trace.日期.iloc[0]
            canvas = tk.Canvas.return_value
            canvas.winfo_width.return_value = 900
            canvas.winfo_height.return_value = 450
            position_view.open_positions(None,trace,"全历史")
            canvas.bind.call_args.args[1]()
            self.assertTrue(canvas.create_polygon.called)
            canvas.bind.call_args.args[1](SimpleNamespace(x=76))
            self.assertIn("在途 2 笔",tk.StringVar.return_value.set.call_args.args[0])
