"""Execution contracts only. No profitability thresholds."""
from types import SimpleNamespace
from unittest import TestCase, mock

from ..lab import pairs, play, pair_ui, cycle, studio as s
from . import test_pairs


class Common(TestCase):
    setUp = test_pairs.Pairs.setUp
    setup_data = test_pairs.Pairs.setup_data
    window = test_pairs.Pairs.window

    def test_names(self):
        self.assertEqual(len(pair_ui.quick_catalog("trading")),5)
        for name in play.STRATEGIES:
            for trader in play.TRADING:
                spec = play.spec_for(name,trader)
                spec.build({})
                self.assertTrue(all(not v["optimize"] for k,v in spec.params.items() if k.startswith("trading_")))
        with self.assertRaises(ValueError):
            play.spec_for("../template.py")
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            play.main(["starter","IF","窗口日内","--limit","5"])

    def test_window(self):
        data,env = self.window()
        out = s.execute(self.root,play.spec_for("starter","batch"),{"trading_cap":.8},data,env)
        t = out["仓位追踪"]
        self.assertEqual(t.iloc[3].实际仓位,.05)
        self.assertEqual(t.iloc[3].在途仓位,.15)
        self.assertLessEqual(t.目标仓位.max(),.8)
        self.assertLessEqual(t.预计仓位.max(),.800000001)
        self.assertLessEqual(t.实际仓位.max(),.8)
        trader = play.spec_for("starter","batch").build({"trading_cap":.8}).trader
        self.assertEqual(trader.constrain(env[0]).bounds(37907500)[0],7581500)
        self.assertEqual(env[0].min_ratio,0.)
        first = out["订单反馈"].query("任务 == 1 and 方向 == '买开'")
        self.assertEqual((first.状态=="SUBMITTED").sum(),1)
        self.assertGreaterEqual(t.loc[t.任务==2,"时间"].iloc[0],"09:46")

    def test_decisions(self):
        c = SimpleNamespace(position_ratio=.6,account=SimpleNamespace(projected_ratio=.6,target_ratio=.6),
                            orders=SimpleNamespace(active=[]),lots={"IC":6},minutes_since_last_fill=10,
                            task=pairs.Task(),bar=1)
        for name,expected in zip(play.TRADING,[1,.8,.5,.4,.48]):
            tr = play.spec_for("starter",name).build({}).trader
            tr.prepare({})
            emit = lambda sig: tr.on_bar(c,sig)
            opening = pairs.Open("IC","test",.48)
            self.assertEqual(emit(opening).position,expected)
            c.task = pairs.Task(1,s.Target("IC",.7,"test"))
            self.assertIsInstance(emit(opening),s.Hold)
            c.orders.active = [1]
            self.assertEqual(emit(pairs.Reduce("IC","test")).position,.3)
            self.assertIsInstance(emit(pairs.Reduce("IC","test")),s.Hold)
            self.assertEqual(emit(pairs.Close("IC","test")).position,0)
            c.task,c.orders.active = pairs.Task(),[]
            with self.assertRaises(ValueError):
                emit(pairs.Open("IC","test",1.2))
            c.minutes_since_last_fill = 9
            if name in ("batch","dynamic"):
                self.assertIsInstance(emit(opening),s.Hold)
            c.minutes_since_last_fill = 10
            if name=="dynamic":
                self.assertIsInstance(emit(pairs.Open("IC","test",.62)),s.Hold)

    def test_signal_loop(self):
        task = dict(file="starter.py",product="IF",line=1,limit=1)
        with mock.patch.object(cycle,"plan",return_value=[task]),mock.patch.object(
                cycle,"product_round",side_effect=InterruptedError) as run:
            with self.assertRaises(InterruptedError):
                cycle.run(self.root,"pairtest","batch")
            self.assertTrue(run.call_args.args[3]["starter.py"].meta["paired"])
            with self.assertRaises(ValueError):
                cycle.run(self.root,"pairtest","fixed")

    def test_normalization(self):
        for key,raw,want in (("ladder",3,1.),("core",1,.5),("core",2,1.),("carry",3,1.),
                             ("confirmation",1,.5),("regime",1,.5)):
            strategy = play.spec_for(key,"dynamic").build({})
            strategy.trader.prepare({})
            ctx = SimpleNamespace(position_ratio=0,orders=SimpleNamespace(active=[]),lots={},
                                  codes=["IC"],task=pairs.Task(),bar=1,forced=False)
            strategy.signal.on_bar = lambda c: pairs.Open("IC","test",raw)
            self.assertEqual(strategy.on_bar(ctx).position,want)
            if key=="core":
                raw = 0
                self.assertEqual(strategy.on_bar(ctx).position,want)

    def test_reuse(self):
        with mock.patch.object(play.manual,"_backtest",return_value=("path",{})) as run:
            result = play.backtest("dual_basis","batch",strategy_params={"low":20},trading_params={"cap":.8})
            self.assertEqual(result.path,"path")
            self.assertEqual(run.call_args.args[3],{"signal_low":20,"trading_cap":.8})
            self.assertEqual(run.call_args.args[4],"开发段")
