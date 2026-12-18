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
        parent = LOCAL_ARTIFACTS/"validation"/"2026-12-18"/"minute_etf_basis"
        parent.mkdir(parents=True, exist_ok=True)
        temp = TemporaryDirectory(dir=parent)
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        dates = pd.bdate_range(end="2026-12-15", periods=36)
        data = session(10,9)
        parts = []
        for a,b in zip(dates,dates[1:]):
            bars = data.assign(trade_date=str(b.date()), anchor_date=str(a.date()),
                               minute_end=data.minute_end+(b-pd.Timestamp("2026-12-10")),
                               remaining_days=(pd.to_datetime(data.expiry)-b).dt.days,
                               index_annualized_pct=data.minute_end.dt.hour.astype(float))
            parts.append(bars)
        cls.all_raw = pd.concat(parts, ignore_index=True)
        cls.raw = cls.all_raw.query("product=='IM'").reset_index(drop=True)
        for _,group in cls.raw.groupby(cls.raw.trade_date.str[:7]):
            wb.research.save_month(cls.root,[group])
        cls.spans = {"训练":["2026-12-09","2026-12-10"], "验证":["2026-12-11","2026-12-14"]}

    def test_autonomous_cycle(self):
        from .. import buddy_cycle as cycle
        with TemporaryDirectory(dir=self.root) as tmp, patch.object(wb,"SPANS",self.spans), patch.multiple(
                wb.dividends,FIRST="2026-01-01",LAST="2026-12-31",VERSION="test",
                DISTRIBUTIONS=[("2026-12-01","2026-11-30","512100",.01)]), patch.object(
                wb,"prepare",wraps=wb.prepare) as prepare:
            root = Path(tmp)
            for _,group in self.raw.groupby(self.raw.trade_date.str[:7]):
                wb.research.save_month(root,[group])
            response = cycle.run(root,"start")
            self.assertEqual(response["已完成轮次"],0)
            for n in range(1,5):
                folder = Path(response["方案文件"])
                jobs = [dict(方向="窗口",代码=[f"enter = basis <= q(basis, {n+2}, {p})",
                                               "leave = basis >= q(basis, 10, 95)"]) for p in (20,25,30)]
                plan = dict(轮次=n,参照=response["可用参照"][0],分析="私有分析",假设="对照",候选=jobs)
                if n==2:
                    folder.write_text(json.dumps(dict(plan,参照=999)))
                    with self.assertRaisesRegex(ValueError,"参照"):
                        cycle.run(root,"submit")
                    jobs[2]["代码"] = ["import os"]
                folder.write_text(json.dumps(plan))
                if n==3:
                    with patch.object(wb,"run",side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                        cycle.run(root,"submit")
                    self.assertEqual(cycle.run(root,"start")["状态"],"续测")
                    folder.write_text("invalid")
                response = cycle.run(root,"submit")
                self.assertEqual(response["已完成轮次"],n)
                self.assertEqual(len(response["本轮前三"]),2 if n==2 else 3)
                self.assertNotIn("净值",str(response))
                self.assertTrue(Path(response["报告"]).is_file())
            self.assertEqual(response["状态"],"完成")
            text = Path(response["报告"]).read_text(encoding="utf8")
            self.assertIn("完成 4 轮，提交 12 套，完成回测 11 套",text)
            for token in ("私有分析","import os","basis",tmp):
                self.assertNotIn(token,text)
            self.assertEqual(cycle.run(root,"start")["报告"],response["报告"])
            self.assertEqual(cycle.run(root,"submit")["状态"],"完成")
            self.assertEqual([c.args[1] for c in prepare.call_args_list],["训练"]*4)
            self.assertEqual(len(cycle.ledger(root)["试验"]),13)
            self.assertEqual(cycle.run(root,"new")["已完成轮次"],0)
            obj = cycle.ledger(root)
            obj["验证名单"] = [1]
            wb.lab.save(wb.record(root),obj)
            with self.assertRaisesRegex(ValueError,"锁定"):
                cycle.run(root,"start")

    def test_front_driver(self):
        from threading import Event
        from ..lab import autonomous, screen
        stop = Event()
        calls = []
        def ask(config, prompt):
            calls.append(json.loads(prompt))
            for forbidden in ("验证","留出","策略名","净值","方案文件","私有分析","账户","费用滑点"):
                self.assertNotIn(forbidden,prompt)
            if len(calls)==1:
                return "invalid",10
            n = calls[-1]["轮次"]
            if n==1:
                stop.set()
            jobs = [dict(方向="窗口",代码=[f"enter = (regime != 9) & (basis <= {p+n})",
                                       "leave = basis >= 14"]) for p in (9,10,11)]
            return json.dumps(dict(分析="私有分析",假设="降低换手",候选=jobs)),20

        cfg = dict(模型="mock",推理="default",目标="测试",轮次=2,停滞轮数=0,分钟=10,调用上限=3,Token预算=100)
        with TemporaryDirectory(dir=self.root) as tmp, patch.object(wb,"SPANS",self.spans), patch.multiple(
                wb.dividends,FIRST="2026-01-01",LAST="2026-12-31",VERSION="test",
                DISTRIBUTIONS=[("2026-12-01","2026-11-30","512100",.01)]), patch.object(
                wb,"CALENDAR",{"2026-12-10":"2026-12-11","2026-12-11":"2026-12-14"}), patch.object(
                wb,"prepare",wraps=wb.prepare) as watched:
            root = Path(tmp)
            for _,group in self.all_raw.groupby(self.all_raw.trade_date.str[:7]):
                wb.research.save_month(root,[group])
            args = root,cfg,ask,stop,lambda *_:None
            first = autonomous.run(*args)
            self.assertIn("暂停",first["阶段"])
            stop.clear()
            result = autonomous.run(*args,resume=True)
            self.assertEqual((result["轮次"],result["调用"],result["tokens"]),(2,3,50))
            self.assertEqual({c.args[1] for c in watched.call_args_list},{"训练"})
            self.assertIn("训练内滚动前推",Path(result["报告"]).read_text(encoding="utf8"))
            self.assertTrue(calls[-1]["稳定性"])
            self.assertTrue(calls[-1]["上轮"])
            self.assertTrue(all(v.get("完整窗")==0 for v in calls[-1]["滚动择优"].values()))
            rows = wb.lab.load(screen.wb_path(root))["试验"]
            self.assertEqual(sum(t["模型"]=="mock" and "训练" in t for t in rows),32)
            self.assertFalse(any("验证" in t or "留出" in t for t in rows))

    def test_multi(self):
        from threading import Event
        from .. import buddy_cycle as cycle
        from ..lab import screen
        with patch.object(wb,"CALENDAR",{"2026-12-10":"2026-12-11","2026-12-11":"2026-12-14"}), TemporaryDirectory(dir=self.root) as tmp, patch.object(wb,"SPANS",self.spans), patch.multiple(
                wb.dividends,FIRST="2026-01-01",LAST="2026-12-31",VERSION="test",
                DISTRIBUTIONS=[("2026-12-01","2026-11-30","512100",.01)]):
            root = Path(tmp)
            for _,group in self.all_raw.groupby(self.all_raw.trade_date.str[:7]):
                wb.research.save_month(root,[group])
            sig = formula.generate(self.raw,*self.spans["训练"],"enter = basis <= -13\nleave = basis >= -10","IM",-1)
            self.assertIn(-1,sig.信号.values)
            result = cycle.run(root,"start",True)
            jobs = [dict(方向="窗口",代码=[f"enter = basis <= {p}","leave = basis >= 14"]) for p in (9,10,11)]
            Path(result["方案文件"]).write_text(json.dumps(dict(轮次=1,参照=0,分析="测试",假设="对照",候选=jobs)))
            result = cycle.run(root,"submit",True)
            self.assertEqual(len(result["组合结果"]),8)
            self.assertEqual(sum(g["完成"] for g in result["组合结果"]),24,result["本轮反馈"][:3])
            self.assertTrue(all("验证" not in t for t in cycle.ledger(root,True)["试验"]))
            self.assertTrue(result["历史模板"])
            self.assertEqual(len(result["持有基准"]),16,result["基准失败"])
            self.assertNotIn("组合历程",result)
            self.assertTrue(any(i.get("相对持有") for i in result["本轮反馈"]))
            parent = result["历史模板"][0]
            jobs[0] = dict(合约="01",继承=parent["编号"],修改={"enter":"confirm(basis <= 9, 5)"},方向="复合条件")
            Path(result["方案文件"]).write_text(json.dumps(dict(轮次=2,参照=result["可用参照"][0],
                分析="降低换手",假设="持续确认",候选=jobs)))
            with patch.object(wb,"prepare",wraps=wb.prepare) as watched:
                result = cycle.run(root,"submit",True)
                self.assertEqual(set(c.args[1] for c in watched.call_args_list),{"训练"})
            self.assertTrue(any(i["继承"]==parent["编号"] for i in result["本轮反馈"]))
            self.assertIn("验收摘要",Path(result["报告"]).read_text(encoding="utf8"))
            self.assertNotIn("共享底仓",Path(result["报告"]).read_text(encoding="utf8"))
            for n in (3,4):
                jobs[0]["继承"] = result["历史模板"][0]["编号"]
                jobs[0]["修改"]["enter"] = f"confirm(basis <= 9, {n+5})"
                Path(result["方案文件"]).write_text(json.dumps(dict(轮次=n,参照=result["可用参照"][0],
                    分析="私有分析",假设="确认分钟扰动",候选=jobs)))
                if n==3:
                    with patch.object(cycle.screen,"wb_run",side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                        cycle.run(root,"submit",True)
                    self.assertEqual(cycle.run(root,"start",True)["状态"],"续测")
                result = cycle.run(root,"submit",True)
            self.assertEqual(result["状态"],"完成")
            self.assertFalse(list(wb.lab.folder(root).glob("Pool-*.json")))
            self.assertEqual(len(cycle.ledger(root,True)["试验"]),120)
            self.assertNotIn("私有分析",Path(result["报告"]).read_text(encoding="utf8"))
            self.assertTrue(cycle.run(root,"new",True)["历史模板"])
            cfg = dict(品种="全部",方向="综合",起始="2026-12-07",结束="2026-12-14",轮次=2,分钟=10,
                       调用上限=2,模型="test",复核模型="",最少成交日=1,回撤上限=.05,**{"训练%":34,"验证%":33})
            def ask(model,prompt):
                self.assertIn("镜像",prompt)
                return json.dumps(dict(rules.DEFAULT,slots=["00"],days=1,side=1)),17
            stop = Event()
            stop.set()
            args = (root,cfg,wb.POLICY,wb.CFG,ask,lambda *_:None,stop)
            path = screen.api_run(*args)
            self.assertEqual(wb.lab.load(path)["状态"],"暂停")
            stop.clear()
            state = wb.lab.load(screen.api_run(*args,resume=path))
            self.assertNotIn("留出",state)
            self.assertEqual(len(state["轮报"]),2)
            self.assertEqual(sum(t["状态"]=="重复" for t in state["试验"]),8)
            self.assertEqual(sum("验证" in t for t in state["试验"]),16,state["试验"][0].get("原因"))

            self.assertIn("ETF",monitor.ranking(state))
            self.assertIn("全部",monitor.overview(state,1))
            with TemporaryDirectory(dir=self.root) as sub:
                sparse = Path(sub)
                for _,group in self.raw.groupby(self.raw.trade_date.str[:7]):
                    wb.research.save_month(sparse,[group])
                jobs[0] = dict(方向="窗口",代码=["enter = basis <= 9","leave = basis >= 14"])
                result = cycle.run(sparse,"start",True)
                Path(result["方案文件"]).write_text(json.dumps(dict(轮次=1,参照=0,分析="测试",假设="对照",候选=jobs)))
                result = cycle.run(sparse,"submit",True)
                self.assertEqual(sum(g["完成"] for g in result["组合结果"]),6)
                self.assertIn("行情缺失",Path(result["报告"]).read_text(encoding="utf8"))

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
        confirmed = generate("enter = confirm(basis > 0, 4)\nleave = basis < 0")
        for _,block in confirmed.groupby("日期"):
            self.assertTrue(block.信号.iloc[:3].isna().all())
            self.assertEqual(block.信号.iloc[3],1)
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
