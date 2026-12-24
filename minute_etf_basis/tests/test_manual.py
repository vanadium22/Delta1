from unittest import TestCase,mock
from types import SimpleNamespace

import pandas as pd

from . import test_studio
from ..lab import manual as model, studio as api
from ..lab.workbench import Workbench
from ..equity_view import Equity
from ..trade_review import positions,reasons


class Manual(TestCase):
    setUp = test_studio.Studio.setUp

    def test_template_and_files(self):
        original = test_studio.spec("template").source
        text = 'raise RuntimeError("不得在载入时执行")\n'+original
        with mock.patch.object(api,"SOURCES",self.root):
            a = model.save_version(text)
            self.assertEqual(model.source_file(a),text)
            self.assertEqual(a,model.save_version(text))
            b = model.save_version(text+"\n")
            self.assertNotEqual(a,b)
            self.assertEqual(model.source_file(a),text)
            a.write_text("occupied")
            with self.assertRaises(ValueError):
                model.save_version(text)
        with self.assertRaisesRegex(ValueError,"第 1 行"):
            model.inspect("def ???")
        with self.assertRaisesRegex(ValueError,"方向事件"):
            model.inspect(model.source_file(api.SOURCES/"directions.py"))
        with self.assertRaisesRegex(ValueError,"on_bar"):
            model.inspect(original.replace("def on_bar","def miss"))

    def test_rule_form(self):
        for factor in model.FACTORS:
            for contract in model.CONTRACTS:
                for both in (True,False):
                    spec = model.inspect(model.make_rule(factor,contract,both))
                    raw = {k:str(v["default"]) for k,v in spec.params.items()}
                    obj = spec.build(model.parameters(spec,raw))
                    obj.prepare({})
                    ctx = SimpleNamespace(codes=list("ABCD"),lots={},valid=[True]*4,points=[-10]*4,
                            ratio=[-10]*4,annual=[-10]*4,allowed=[True]*4,quantile=lambda *args:[-5]*4)
                    target = obj.on_bar(ctx)
                    self.assertEqual(target.contract,ctx.codes[model.CONTRACTS.index(contract)])
                    ctx.lots[target.contract]=1
                    ctx.points=[0]*4
                    self.assertEqual(obj.on_bar(ctx).position,0)
                    with self.assertRaises(ValueError):
                        model.parameters(spec,dict(raw,size="0.53"))
        for first,last in (("2026-10-01","2026-09-01"),("",""),("2026-02-30","2026-12-01")):
            with self.assertRaises(ValueError):
                model.check_range("自选日期",first,last)

    def test_manual_roundtrip(self):
        test_studio.Studio.setup_data(self)
        file = self.root/"outside.py"
        file.write_text(test_studio.spec("template").source,encoding="utf8")
        previous = None
        for size in (.25,.75):
            path,out = model.backtest_file(file,root=self.root,scope="全部历史",mode="理想日内",params=dict(days=5,size=size))
            m = api.load(path/"manifest.json")
            self.assertEqual(m["scope"],"人工回放")
            self.assertEqual(api.load(path/"ranking.json"),[])
            self.assertEqual(len(out["策略判断"]),720)
            saved,(curves,fills) = api.restore(path)
            self.assertTrue(curves)
            self.assertFalse(fills.empty)
            for r in fills.itertuples():
                self.assertIn((r.日期,r.交易组),reasons(saved))
            current = path,m,saved["每日"]
            if previous:
                self.assertIn("0.25 → 0.75",model.comparison(current,previous))
                self.assertIn("统一条件",model.comparison((path,dict(m,product="IC"),saved["每日"]),previous))
            previous = current
        self.assertEqual(len(list(api.records(self.root))),2)

    def test_development_is_not_training_feedback(self):
        data,_ = test_studio.Studio.setup_data(self)
        data.scope = "训练前段"
        with mock.patch.object(api,"sample",return_value=data) as sample, mock.patch.dict(api.wb.SPANS,训练=["2026-12-10","2026-12-12"]):
            path,_ = model.run(self.root,test_studio.spec("template"),dict(days=5),"IF","窗口日内","开发段","a","b",lambda _:None)
            self.assertEqual(sample.call_args.args[-3:],(True,"",""))
            self.assertEqual(api.load(path/"manifest.json")["scope"],"人工开发")
            self.assertEqual(data.scope,"训练前段")
        with mock.patch.object(api,"sample",return_value=data),self.assertRaises(ValueError):
            model.run(self.root,test_studio.spec("template"),dict(days=5),"IF","窗口日内","开发段","","",lambda _:None)

    def test_marks_and_groups(self):
        rows = positions(pd.DataFrame(dict(实际标的=["IF1"]*4,方向=["买开","买开","卖平","卖平"],数量=[3,2,1,4])))
        self.assertEqual(rows.动作.tolist(),["开仓","加仓","减仓","平仓"])
        self.assertEqual(rows.余仓.tolist(),[3,5,4,0])
        data = dict(决策=pd.DataFrame([dict(日期=d,时间="09:40",交易组=1,指令组="001,002",处理=d) for d in ("a","b")]))
        self.assertIn("a",reasons(data)["a","002"])
        self.assertIn("b",reasons(data)["b","001"])

    def test_chart(self):
        view = Equity.__new__(Equity)
        view.canvas = c = mock.Mock()
        view.info = mock.Mock()
        view.actual = mock.Mock()
        view.open_day = mock.Mock()
        dates = pd.date_range("2024-04-01",periods=12).strftime("%Y-%m-%d")
        d = pd.DataFrame(dict(日期=dates,净损益=1.,额度净值=1.1,实际净值=1.1,额度回撤=.01,基准净值=1.02))
        for w,h in ((920,440),(460,260),(390,190)):
            c.winfo_width.return_value = w
            c.winfo_height.return_value = h
            view.load({"每日":d,"组合":pd.DataFrame(dict(日期=dates,ETF份额使用率=.5))})
            view.click(mock.Mock(x=w-22,y=80))
            view.open_day.assert_called_with(dates[-1])
            view.wheel(mock.Mock(x=72,delta=120))
            self.assertLess(view.zoom[1],12)
            view.hover(mock.Mock(x=72))
            self.assertIn(dates[0],view.info.set.call_args.args[0])
        view.load({"每日":d.head(1)})
        view.load(None)
        self.assertIsNone(view.data)

    def test_editor_guard(self):
        page = mock.Mock()
        page.path = self.root/"edited.py"
        page.path.write_text("changed",encoding="utf8")
        page.saved = "original"
        with self.assertRaisesRegex(ValueError,"外部文件"):
            Workbench.run(page)
        page.start.assert_not_called()
