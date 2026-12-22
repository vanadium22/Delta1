from unittest import TestCase, mock
from dataclasses import asdict
import pandas as pd

from .. import test_validation as fixture
from ..lab import studio as s
from ..lab.discount import Signals, Rule
from ..research import save_month


def spec(name="carry",warmup=5):
    src = (s.SOURCES/(name+".py")).read_text(encoding="utf8")
    return s.Spec(src.replace('"warmup":90','"warmup":'+str(warmup)).replace('"warmup": 90','"warmup": '+str(warmup)))


class Studio(TestCase):
    setUp = fixture.Audit.setUp

    def test_catalog(self):
        self.assertIn("template.py",[p.name for p in s.catalog()])
        item = spec("template")
        s.Spec("raise RuntimeError()\n"+item.source)
        with self.assertRaises(RuntimeError):
            s.Spec("raise RuntimeError()\n"+item.source).build({})
        for bad in (dict(size=0.51),dict(size=True),dict(low=0),dict(days=5.5),dict(foo=0)):
            with self.assertRaises(ValueError):
                item.values(bad)
        for operation in ("x.shift(-1)","x.bfill()"):
            with self.assertRaises(ValueError):
                s.Spec(item.source+"\n"+operation)
        choices = list(s.candidates(item,{},12))
        self.assertEqual(len(choices),12)
        self.assertEqual(len({str(v) for v in choices}),12)
        self.assertEqual(choices[0],item.values({}))

    def setup_data(self):
        parts = []
        for i in range(5,13):
            frame = fixture.session(i,i-1)
            frame["etf_basis_points"] = -10.
            frame["etf_annualized_pct"] = -5.
            if i>=10:
                early = frame.minute_end.dt.hour<11
                frame.loc[early,["etf_basis_points","etf_annualized_pct"]] = [-25.,-12.]
                frame.loc[~early,["etf_basis_points","etf_annualized_pct"]] = [-1.,-.5]
            parts.append(frame)
        calendar = self.root/".minute_etf_basis"/"next_session.json"
        calendar.write_text(s.json.dumps({f"2026-12-{d}":f"2026-12-{d+1}" for d in range(10,22)}))
        save_month(self.root,parts)
        env = s.carry3.environment("理想日内")
        return s.sample(self.root,"IF",env[0],5,False),env

    def test_equivalence(self):
        data,env = self.setup_data()
        p,cfg,allow = env
        m = data.market
        for i in range(10):
            with self.subTest(i=i):
                rule = Rule(i,days=5)
                old = Signals(m,rule,cfg)
                meta = pd.DataFrame([dict(日期="2026-12-10",期货="IF00")])
                meta.attrs["触发模式"] = "成交确认"
                ref = s.simulate(self.root,meta,"2026-12-12",p,cfg,prepared=data.prepared,
                                 intraday=allow,long_only=True,signal_source=old)
                out = s.execute(self.root,spec(),asdict(rule),data,env)
                self.assertFalse(ref["成交"].empty)
                for key in ("成交","每日","指令"):
                    pd.testing.assert_frame_equal(out[key],ref[key])
                self.assertEqual(len(out["策略判断"]),720)

    def test_archive(self):
        data,env = self.setup_data()
        item = spec("template")
        with mock.patch.object(s,"sample",return_value=data):
            path,out = s.run(self.root,item,"IF","理想日内",dict(days=5))
        self.assertEqual(list(s.records(self.root))[0][1]["sha"],item.sha)
        self.assertEqual((path/"strategy.py").read_bytes(),item.source.encode())
        self.assertEqual(s.load(path/"parameters.json")["days"],5)
        saved,(curves,fills) = s.restore(path)
        self.assertEqual(set(saved),set(out))
        self.assertTrue(curves)
        self.assertFalse(fills.empty)
        pd.testing.assert_frame_equal(out["成交"],saved["成交"])
        self.assertEqual(len(pd.read_parquet(path/"decisions.parquet")),720)
        self.assertTrue(out["策略判断"].原因.str.contains("双基差").any())
        with self.assertRaises(ValueError):
            s.run(self.root,item,"IF","理想日内",{},optimize=5,last="2026-12-01")

    def test_optimizer(self):
        data,env = self.setup_data()
        data.scope = '训练前段'
        item = spec("template")
        # For compact fixtures vary only size, without varying required warm-up.
        item = s.Spec(item.source.replace('"grid":[20,60,90]', '"grid":[]'))
        with mock.patch.object(s,"sample",return_value=data) as prepare:
            path,out = s.run(self.root,item,"IF","理想日内",dict(days=5),optimize=4)
            self.assertTrue(prepare.call_args.args[4])
        ranking = s.load(path/"ranking.json")
        self.assertEqual(len(ranking),4)
        self.assertEqual(len(s.sensitivity(ranking)),3)
        self.assertEqual(s.load(path/"parameters.json"),ranking[0]["params"])
        self.assertIsNotNone(out)
        with mock.patch.object(s,"sample",return_value=data):
            hold = s.Spec(item.source.replace("def on_bar(self, ctx):","def on_bar(self, ctx):\n        return Hold()"))
            path,out = s.run(self.root,hold,"IF","理想日内",dict(days=5),optimize=1)
            self.assertIsNone(out)
            self.assertIsNone(s.load(path/"ranking.json")[0]["评分"])
            path,out = s.run(self.root,hold,"IF","理想日内",dict(days=5))
            self.assertTrue(s.restore(path)[0]["成交"].empty)

    def test_runtime_boundaries(self):
        data,env = self.setup_data()
        m = data.market
        day = data.prepared[1][0][0]
        class Watch(s.BaseStrategy):
            def on_bar(self,ctx):
                self.current = ctx
                return s.Hold("检查")
        obj = Watch({})
        rt = s.Runtime(obj,m,env[1],5,True)
        rt(day,0,{},[])
        ctx = obj.current
        self.assertEqual(ctx.trailing("points",1).tolist(),[[-10.]*4])
        self.assertEqual(ctx.quantile("points",5,20),(-10.,)*4)
        with self.assertRaises(ValueError):
            ctx.trailing("points",1201)
        for decision in (s.Target(ctx.codes[0],-0.2,"反向"),s.Target("ZZ",1,"错误合约"),None):
            obj.on_bar = lambda ctx:decision
            with self.assertRaises(ValueError):
                rt(day,0,{},[])

    def test_development_only(self):
        data,env = self.setup_data()
        history,sessions = data.prepared
        raw = s.research.read_minutes(self.root,"IF","2026-12-05","2026-12-12")
        with mock.patch.object(s.wb,"prepare",return_value=(raw,data.prepared,"hash")), \
                mock.patch.object(s.wb,"SPANS",{"训练":["2026-12-10","2026-12-12"]}):
            dev = s.sample(self.root,"IF",env[0],5,True)
        self.assertEqual(dev.market.days[-1],"2026-12-10")
        self.assertEqual(len(dev.prepared[1]),1)
        self.assertEqual(dev.prepared[0][0].trade_date.max(),"2026-12-10")
        self.assertEqual(dev.prepared[0][2].trade_date.max(),"2026-12-10")
