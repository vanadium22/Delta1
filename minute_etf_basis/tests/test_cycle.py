from unittest import TestCase, mock
from dataclasses import replace
import pandas as pd

from .. import test_validation as fixture
from ..lab import cycle as c, studio as s, directions as d
from ..signals import COLUMNS, normalize_signals
from . import test_studio


class Directions(TestCase):
    setUp = fixture.Audit.setUp

    def test_explicit(self):
        codes = ("IM2701","IM2702","IM2703","IM2706")
        def resolve(legs):
            return d.rows("2027-01-04",0,"IM",codes,d.Signal(legs,"实测接口"))
        pair = resolve({"im2701":1,"IM2703":-1})
        self.assertEqual(pair,resolve({"IM00":1,"im02":-1}))
        self.assertEqual([r[3:5] for r in pair],[["IM2701",1],["IM2703",-1]])
        self.assertEqual(resolve({"512100.SH":-1})[0][3],"512100")
        for legs in ({},{"IM2701":0},{"IM2701":True},{"IM2701":-2},{"IC00":1},
                     {"IM00":1,"IM2701":-1},{"IM2704":1},{"510500":-1}):
            with self.assertRaises(ValueError):
                resolve(legs)
        events = pd.DataFrame(pair,columns=d.FIELDS)
        orders = pd.DataFrame([[r[0],r[2],r[3],"买开" if r[4]>0 else "卖开",3,
                                "09:32","09:35","TWAP",None] for r in pair],columns=COLUMNS)
        path = self.root/"v1.csv"
        for invalid in (orders.iloc[:1],orders.assign(方向="买开"),orders.assign(开始="09:31")):
            with self.assertRaises(ValueError):
                d.export_v1(events,invalid,path)
        self.assertFalse(path.exists())
        d.export_v1(events,orders,path)
        self.assertEqual(normalize_signals(path).方向.tolist(),["买开","卖开"])

    def test_source(self):
        test_studio.Studio.setup_data(self)
        spec = s.Spec((s.SOURCES/"directions.py").read_text(encoding="utf8"))
        with mock.patch.object(s,"simulate",side_effect=AssertionError):
            for kind,n in (("跨月",2),("ETF",1),("期货",1)):
                path,out = s.run(self.root,spec,"IF","窗口日内",dict(kind=kind))
                record = s.load(path/"manifest.json")
                self.assertNotIn("metrics",record)
                self.assertEqual(record["groups"],8)
                self.assertEqual(len(out["方向信号"]),n*8)
                self.assertEqual(pd.read_csv(path/"directions.csv").shape,(n*8,6))
            with self.assertRaises(ValueError):
                s.run(self.root,spec,"IF","窗口日内",{},optimize=1)


class Cycle(TestCase):
    setUp = fixture.Audit.setUp

    def test_plan(self):
        state = dict(best={},rounds=[])
        tasks = c.plan("audit",state)
        self.assertEqual(len(tasks),24)
        self.assertEqual(sum(row["limit"]*2 for row in tasks),576)
        results = [dict(row,窗口日内=dict(评分=row["line"])) for row in tasks]
        for n in (12,8,0):
            c.update_best(state,results)
            state["rounds"].append(results)
            self.assertEqual(len(c.plan("audit",state)),n)
        self.assertEqual(state["best"]["IC/2"]["file"],"audit_ic_2_v1.py")

    def test_resume(self):
        with mock.patch.object(c,"UNIVERSE",("IF",)),mock.patch.object(c,"WIDTHS",(1,1)), \
             mock.patch.object(c,"LIMITS",(2,2)),mock.patch.object(c,"product_round") as execute:
            source = self.root/"strategies"
            source.mkdir()
            original = (s.SOURCES/"template.py").read_text(encoding="utf8")
            (source/"carry.py").write_bytes((s.SOURCES/"carry.py").read_bytes())
            with mock.patch.object(s,"SOURCES",source):
                report = c.run(self.root,"test")
                self.assertEqual(s.load(report)["状态"],"等待源码")
                path = source/"test_if_1_v1.py"
                path.write_text(original,encoding="utf8")
                execute.side_effect = KeyboardInterrupt
                with self.assertRaises(KeyboardInterrupt):
                    c.run(self.root,"test")
                path.write_text(original+"\n# Changed",encoding="utf8")
                with self.assertRaisesRegex(ValueError,"变化"):
                    c.run(self.root,"test")
                path.write_text(original,encoding="utf8")
                def complete(root,state,product,specs,persist):
                    row = state["work"]["results"][0]
                    for m in c.MODES:
                        row[m] = dict(评分=0.1)
                execute.side_effect = complete
                result = s.load(c.run(self.root,"test"))
                self.assertEqual(result["下一轮"][0]["parent"],path.name)
                next_file = source/result["下一轮"][0]["file"]
                next_file.write_text(original,encoding="utf8")
                with self.assertRaisesRegex(ValueError,"逻辑重复"):
                    c.run(self.root,"test")
                next_file.write_text(original.replace("ctx.points[j] >= 0","ctx.points[j] >= 3"),encoding="utf8")
                final = s.load(c.run(self.root,"test"))
                self.assertEqual(final["状态"],"结束")
                self.assertEqual(s.load(c.run(self.root,"test")),final)
                self.assertEqual(final["轮次"],2)

    def test_checkpoint(self):
        data,env = test_studio.Studio.setup_data(self)
        data.scope = "训练前段"
        spec = s.Spec((s.SOURCES/"template.py").read_text(encoding="utf8").replace('"warmup": 90','"warmup": 5'))
        params = spec.values({"days":5})
        args = self.root,spec,data,env,"理想日内",params,1,lambda *_:None
        cache = []
        def stop(rows):
            cache.extend(rows)
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            s.evaluate(*args,checkpoint=stop)
        with mock.patch.object(s,"execute",wraps=s.execute) as execute:
            path,out = s.evaluate(*args,resume=cache)
            self.assertEqual(execute.call_count,1)
            self.assertIsNotNone(out)
        with self.assertRaises(ValueError):
            s.evaluate(self.root,spec,replace(data,scope="人工回放"),*args[3:])
