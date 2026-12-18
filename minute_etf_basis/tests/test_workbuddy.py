import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from .. import workbuddy as wb
from ..app_settings import LOCAL_ARTIFACTS
from ..lab import formula, monitor, rules
from ..test_validation import session


class BuddyTests(TestCase):
    @classmethod
    def setUpClass(cls):
        parent = LOCAL_ARTIFACTS/"validation"/"2026-12-17"/"minute_etf_basis"
        parent.mkdir(parents=True, exist_ok=True)
        temp = TemporaryDirectory(dir=parent)
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        dates = pd.bdate_range(end="2026-12-15", periods=36)
        data = session(10,9).query("product=='IM'")
        parts = []
        for a,b in zip(dates,dates[1:]):
            bars = data.assign(trade_date=str(b.date()), anchor_date=str(a.date()),
                               minute_end=data.minute_end+(b-pd.Timestamp("2026-12-10")),
                               remaining_days=(pd.to_datetime(data.expiry)-b).dt.days,
                               index_annualized_pct=data.minute_end.dt.hour.astype(float))
            parts.append(bars)
        cls.raw = pd.concat(parts, ignore_index=True)
        for _,group in cls.raw.groupby(cls.raw.trade_date.str[:7]):
            wb.research.save_month(cls.root,[group])
        cls.spans = {"训练":["2026-12-09","2026-12-10"], "验证":["2026-12-11","2026-12-14"]}

    def test_company_check(self):
        from .. import company_check
        with patch.object(wb,"SPANS",self.spans), patch.multiple(
                wb.dividends,FIRST="2026-01-01",LAST="2026-12-31",VERSION="test",
                DISTRIBUTIONS=[("2026-12-01","2026-11-30","512100",.01)]), patch.object(
                company_check,"DEFAULT_OUTPUT",self.root), patch.object(company_check,"Settings") as settings:
            settings.return_value.data = {"output_directory":str(self.root)}
            with redirect_stdout(io.StringIO()), patch.object(wb,"prepare",wraps=wb.prepare) as prepare:
                self.assertEqual(company_check.main(),0)
                prepare.assert_called_once_with(self.root,"训练")
            report = next((self.root/"company_checks").glob("*.md")).read_text(encoding="utf8")
            for k in ("30日 25/90","15日 25/90","25日 35/90"):
                self.assertIn(k,report)
            for k in ("日期",str(self.root),"example.py","512100","basis","成交价"):
                self.assertNotIn(k,report)
            self.assertFalse(wb.record(self.root).exists())
            self.assertEqual(len(list(wb.lab.folder(self.root).glob("WB-check-*.json"))),1)

    def test_formula_boundaries(self):
        first,last = self.spans["训练"]
        def generate(code):
            return formula.generate(self.raw,first,last,code)
        result = generate(wb.EXAMPLE)
        reference = rules.signals(self.raw,"IM",first,last,wb.BASE)
        for k in ("日期","时间","信号","目标仓位"):
            pd.testing.assert_series_equal(result[k],reference[k])
        self.assertEqual(generate(wb.EXAMPLE.replace("size = 1","size = where(dte > 2, 0.5, 1)")).目标仓位.max(),.5)
        for code in ("import os","x = basis[-1]", "x = basis.mean()", "x = lag(basis,-1)",
                     "x = open('file')","x = q(basis,60,10)","basis = 3","x = lambda: 1"):
            with self.subTest(code=code), self.assertRaises(ValueError):
                generate(code+"\n"+wb.EXAMPLE)
        with self.assertRaises(ValueError):
            wb.snapshot(self.root,"../other.py")

    def test_shared_and_locked(self):
        opts = ["--root",str(self.root)]
        def cli(*args):
            out = io.StringIO()
            with redirect_stdout(out):
                wb.main(opts+list(args))
            return out.getvalue()
        reads = []
        original = pd.read_parquet
        def bounded(*args,**kwargs):
            filters = kwargs["filters"]
            reads.append(next(v for k,op,v in filters if k=="trade_date" and op=="<="))
            return original(*args,**kwargs)
        with patch.object(wb,"SPANS",self.spans), patch.multiple(
                wb.dividends, FIRST="2026-01-01", LAST="2026-12-31", VERSION="cash-test",
                DISTRIBUTIONS=[("2026-12-01","2026-11-30","512100",.01)]), patch.object(pd,"read_parquet",bounded):
            cli("init")
            directory = wb.workspace(self.root)
            (directory/"bad.py").write_text("import os")
            (directory/"rule.json").write_text(json.dumps(wb.BASE))
            cli("train","example.py","bad.py","rule.json","--note","门槛对照")
            self.assertEqual(max(reads),self.spans["训练"][1])
            path = wb.record(self.root)
            s = wb.lab.load(path)
            self.assertEqual([t["状态"] for t in s["试验"]],["已训练","已训练","模拟异常","重复"])
            self.assertNotIn("验证",s["试验"][1])
            api = dict(配置={"品种":"IM"},区间=self.spans,试验=[dict(s["试验"][0],验证={"收益":999})])
            wb.lab.save(path.parent/"api.json",api)
            reply = cli("history")
            self.assertIn("api",reply)
            self.assertNotIn("999.0",reply)
            self.assertNotIn('"验证"',reply)
            self.assertIn("训练排名",monitor.ranking(s))
            (directory/"example.py").write_text("import os")
            self.assertEqual(len(monitor.history_lines(s)["训练年化"]),1)
            cli("train","example.py","--note","检查非法改动")
            self.assertEqual(wb.lab.load(path)["试验"][-1]["轮次"],2)
            original_eval = wb.evaluate
            def interrupt(root,phase,t,data):
                if t["编号"]==2:
                    raise OSError()
                return original_eval(root,phase,t,data)
            with patch.object(wb,"evaluate",side_effect=interrupt):
                cli("validate","1","2")
            self.assertEqual(wb.lab.load(path)["状态"],"验证待续")
            with patch.object(wb,"evaluate",wraps=original_eval) as evaluate:
                cli("validate","1","2")
                self.assertEqual(evaluate.call_count,1)
            self.assertEqual(max(reads),self.spans["验证"][1])
            s = wb.lab.load(path)
            self.assertEqual(len(s["排行榜"]),2)
            self.assertNotIn("留出",s)
            self.assertIn("WorkBuddy",monitor.overview(s,0))
            self.assertIn("example.py",monitor.ranking(s))
            self.assertIn("年化",path.with_suffix(".md").read_text(encoding="utf8"))
            with patch.object(wb,"prepare",side_effect=AssertionError):
                cli("validate","1","2")
                with self.assertRaises(ValueError):
                    cli("validate","2")
                with self.assertRaises(ValueError):
                    cli("train","example.py","--note","继续")
            api = dict(配置={"品种":"IM"},区间=self.spans,试验=[s["试验"][0]],留出={"秘密":"不得反馈"})
            wb.lab.save(path.parent/"api.json",api)
            reply = cli("history")
            self.assertIn("api",reply)
            for key in ("秘密","留出","净值","512100","import os"):
                self.assertNotIn(key,reply)
