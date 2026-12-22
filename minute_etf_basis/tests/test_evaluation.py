from unittest import TestCase, mock

from .. import test_validation as fixture
from ..lab import evaluation as ev, studio as s
from ..lab.evaluation_ui import Overview
from ..trade_review import Review
from ..trading.simulate import intent_key
from . import test_studio


class Evaluation(TestCase):
    setUp = fixture.Audit.setUp

    def test_four_products(self):
        test_studio.Studio.setup_data(self)
        spec = s.Spec(test_studio.spec("template").source.replace('"default":45','"default":5'))
        report = ev.replay(self.root,spec,lambda _:None)
        data = ev.curves(self.root,spec,report)
        self.assertEqual(len(data),8,report)
        self.assertEqual(ev.read_report(self.root,spec),report)
        for (p,mode),(path,d,spans) in data.items():
            out,(curves,fills) = s.restore(path)
            self.assertEqual(len(out["策略判断"]),720)
            self.assertIn("开平基差",out)
            review = Review.__new__(Review)
            for key in ("canvas","code","day","profit","mode","info"):
                setattr(review,key,mock.Mock())
            review.canvas.winfo_width.return_value = 940
            review.canvas.winfo_height.return_value = 520
            review.day.get.return_value = "全部日期"
            review.code.get.return_value = "全历史"
            review.mode.get.return_value = 1
            review.profit.current.return_value = 0
            review.load(out,(curves,fills))
            self.assertEqual(len(review.times),720)
            self.assertEqual(bool(review.markers),not fills.empty)
            if mode=="理想日内":
                self.assertTrue(curves)
                self.assertFalse(fills.empty)
                self.assertTrue(fills.实际标的.str.startswith(p).all())
            metrics = list(ev.summarize(d,spans,None))
            self.assertEqual(metrics[1]["区间"],"留出")
            self.assertAlmostEqual(metrics[0]["固定收益"],d.净损益.sum()/1e8)
            self.assertEqual(s.load(path/"ranking.json"),[])
        with mock.patch.object(s,"execute",side_effect=AssertionError) as execute:
            self.assertEqual(ev.replay(self.root,spec,lambda _:None),report)
            execute.assert_not_called()
        self.assertEqual(len(list(s.records(self.root))),8)
        view = mock.Mock()
        view.charts = {p:mock.Mock() for p in ev.NAMES}
        Overview.load(view,self.root,spec)
        self.assertEqual(len(view.choices),8)
        view.visible.return_value = view.days
        for p,c in view.charts.items():
            c.winfo_width.return_value = 480
            c.winfo_height.return_value = 220
            Overview.draw(view,p)
            self.assertGreaterEqual(c.create_line.call_count,6)

    def test_missing_and_no_trades(self):
        test_studio.Studio.setup_data(self)
        spec = s.Spec(test_studio.spec("template").source.replace("def on_bar(self, ctx):","def on_bar(self, ctx):\n        return Hold()"))
        original = s.sample
        def sample(root,product,*args):
            if product=="IH":
                raise ValueError("缺行情")
            return original(root,product,*args)
        with mock.patch.object(s,"sample",side_effect=sample):
            r = ev.replay(self.root,spec,lambda _:None)
        self.assertIn("准备失败",r["IH"]["状态"])
        for mode in ev.MODES:
            path,_ = ev.archive(self.root,spec,"IF",mode,r["IF"][mode])
            self.assertTrue(s.restore(path)[0]["成交"].empty)
        with self.assertRaises(ValueError):
            ev.replay(self.root,test_studio.spec("directions"),lambda _:None)

    def test_frozen(self):
        spec = test_studio.spec()
        rows = [(self.root/name,dict(sha=spec.sha,product="IF",scope=scope,mode=mode,
                                    metrics={},first="a",last="b"))
                for name,scope,mode in (("human","人工回放","窗口日内"),("ideal","训练前段","理想日内"),
                                        ("train","训练前段","窗口日内"))]
        with mock.patch.object(s,"load",return_value={"days":5}):
            self.assertEqual(ev.frozen(spec,"IF",rows)[1],"train")
            self.assertEqual(ev.frozen(spec,"IF",rows,rows[1][0])[1],"ideal")
            self.assertEqual(ev.frozen(spec,"IC",rows)[1],"默认参数")

    def test_phase_and_target(self):
        spans = {"训练":["01","05"],"验证":["06","08"]}
        self.assertEqual([ev.phase(d,spans,["01","03"]) for d in ("01","03","04","06","08","09")],
                         ["开发","开发","训练剩余","验证","验证","留出"])
        def key(n):
            return intent_key([dict(code="IH2609",信号=0,本次比例=n)])
        self.assertNotEqual(key(.25),key(.5))

    def test_changed_reduction(self):
        data,env = test_studio.Studio.setup_data(self)
        item = test_studio.spec("template")
        src = item.source.split("    def on_bar")[0]+"""
    def on_bar(self, ctx):
        if ctx.day!="2026-12-10":
            return Hold("结束")
        code = ctx.codes[0]
        if ctx.time=="09:32":
            return Target(code,.8,"开仓")
        if "09:33"<=ctx.time<="09:34":
            return Target(code,0,"减四分之一",reduce_by=.25)
        if "09:35"<=ctx.time<="09:36":
            return Target(code,0,"再减半",reduce_by=.5)
        return Hold("结束")
"""
        out = s.execute(self.root,s.Spec(src),{},data,env)
        fills = out["成交"]
        orders = fills[fills.实际标的.str.startswith("IF")]
        self.assertEqual(orders.分钟.tolist(),["09:32","09:33","09:35"])
        a,b,c = orders.数量
        self.assertAlmostEqual(b,a*.25,delta=1)
        self.assertAlmostEqual(c,(a-b)*.5,delta=1)

    def test_history(self):
        self.assertIn("没有",ev.history(self.root))
        job = self.root/"workbuddy"/"cycles"/"abc"
        job.mkdir(parents=True)
        row = dict(product="IH",file="ih.py",窗口日内=dict(失败="无行情"))
        (job/"state.json").write_text(s.json.dumps(dict(rounds=[],work=dict(results=[row]))))
        summary = ev.history(self.root)
        self.assertIn("未完成断点",summary)
        self.assertIn("无行情",summary)
