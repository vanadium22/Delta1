from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch
import zipfile

import pandas as pd

from .. import diagnostics
from ..app_settings import LOCAL_ARTIFACTS, Settings as Local
from ..decision import Policy
from ..execution import Settings
from ..lab import experiment, provider, rules
from ..plugins.runner import generate_plugin
from ..research import coverage, save_month
from ..sessions import resolve
from ..strategy import Strategy, generate, run_intents, run_strategy
from ..strategy_runner import run_saved, saved_intents
from ..test_validation import session


class LabTests(TestCase):
    @classmethod
    def setUpClass(cls):
        base = LOCAL_ARTIFACTS/"validation"/date.today().isoformat()/"minute_etf_basis"
        base.mkdir(parents=True, exist_ok=True)
        temp = TemporaryDirectory(dir=base)
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        parts = []
        for n, d in enumerate([7,8,9,10,11,14,15,16,17,18]):
            x = session(d, 4 if n == 0 else (11 if d == 14 else d-1))
            x["index_annualized_pct"] = n
            x.loc[x.minute_end.dt.hour.ge(10), "future_close"] = 3950.
            parts.append(x)
        cls.raw = pd.concat(parts)
        save_month(cls.root, parts)
        cls.config = dict(起始="2026-12-08", 结束="2026-12-15", 品种="IF", 轮次=2,
                          模型="test", 复核模型="review", 方向="综合", 调用上限=4, 分钟=10,
                          最少成交日=1, 回撤上限=.10, **{"训练%":34, "验证%":33})
        cls.rule = dict(rules.DEFAULT, days=1, slots=["01"])
        cls.policy = Policy(opportunity_minutes=None, initial_shares=1200000, open_minutes=1, close_minutes=1)

    def test_library_continuous(self):
        from ..lab.replay import replay
        from copy import deepcopy
        state = dict(交易=vars(self.policy),撮合=vars(Settings()),
                     区间={"训练":["2026-12-08","2026-12-10"],"验证":["2026-12-11","2026-12-14"]})
        original = deepcopy(state)
        parts,_ = replay(self.root,state,dict(规则=self.rule),"IF")
        self.assertEqual(state,original)
        self.assertEqual([m["交易日"] for m in parts.values()],[3,2,4])
        self.assertEqual(parts["留出"]["日期"][-1],"2026-12-18")
        self.assertTrue(all(len(m["基准净值"])==m["交易日"] for m in parts.values()))
        from ..lab import performance
        from unittest.mock import Mock
        state["区间"]["训练"][0]="2026-12-09"
        parts,_ = replay(self.root,state,dict(脚本="enter = basis < 0\nleave = basis > 0",方向值=1),"IF")
        self.assertEqual(parts["训练前"]["交易日"],2)
        canvas = Mock()
        canvas.winfo_width.return_value,canvas.winfo_height.return_value = 860,360
        performance.draw(canvas,dict(锁定编号=1,留出=parts["留出"],连续=True),dict(parts,编号=1))
        self.assertEqual(canvas.create_oval.call_count,4)

    def test_weekend_boundaries(self):
        self.assertIn("2026-12-07 至 2026-12-18", coverage(self.root, "IF"))
        args = self.root, "2026-12-06", "2026-12-13"
        cfg = Strategy(window=1)
        a, _ = generate(*args, cfg)
        b, _, _ = saved_intents(self.root, "01_指数低分位开多", *args[1:], cfg)
        c = generate_plugin(self.root, "05_单合约模板", "IF", *args[1:], {})
        for frame in (a, b, c):
            self.assertEqual((frame.日期.min(), frame.日期.max(), len(frame)), ("2026-12-07","2026-12-11",1200))
        wide = generate_plugin(self.root, "05_单合约模板", "IF", "2026-11-01", "2026-12-31", {})
        self.assertEqual((wide.日期.min(), wide.日期.max()), ("2026-12-07","2026-12-18"))

    def test_missing(self):
        front = self.raw.query("product == 'IF' and slot == '00'")
        for broken in (front.drop(front.index[0]), front.loc[front.trade_date.ne("2026-12-09")]):
            with self.assertRaises(ValueError):
                resolve(broken, "2026-12-07", "2026-12-11", "IF")
        with self.assertRaises(ValueError):
            resolve(front, "2026-12-12", "2026-12-13", "IF")

    def test_closed_start_full_replay(self):
        start, last, actual = "2026-12-12", "2026-12-15", "2026-12-14"
        cfg = Strategy(window=1)
        original = run_strategy(self.root, start, last, cfg, self.policy)
        old = run_saved(self.root, "01_指数低分位开多", start, last, cfg, self.policy, Settings())
        plugin = generate_plugin(self.root, "05_单合约模板", "IF", start, last, {})
        new = run_intents(self.root, plugin, self.policy)
        for out in (original, old, new):
            params = out["参数"].iloc[0]
            self.assertEqual(params.请求起始日, start)
            self.assertEqual(params.实际起始日, actual)
            self.assertIn("顺延", params.日期调整)
            self.assertEqual(out["每日"].日期.tolist(), [actual, last])
        again = generate_plugin(self.root, "05_单合约模板", "IF", actual, last, {})
        self.assertTrue(again.attrs["已复用"])
        self.assertEqual(again.attrs["日期调整"], "")
        pd.testing.assert_frame_equal(plugin.fillna({"原因": ""}), again.fillna({"原因": ""}))

    def test_missing_first_session_after_weekend(self):
        front = self.raw.query("product == 'IF' and slot == '00' and trade_date != '2026-12-14'")
        with self.assertRaisesRegex(ValueError, "2026-12-14"):
            resolve(front, "2026-12-12", "2026-12-15", "IF")

    def test_long_break_and_single_session(self):
        front = self.raw.query("product == 'IF' and slot == '00' and trade_date == '2026-12-14'").copy()
        front["anchor_date"] = "2026-12-04"
        self.assertEqual(resolve(front, "2026-12-07", "2026-12-14", "IF"), ("2026-12-14",)*2)

    def test_research_closed_start(self):
        config = dict(self.config, 起始="2026-12-12", 结束="2026-12-21", 轮次=1)
        messages = []
        stop = Event()
        stop.set()
        with TemporaryDirectory(dir=self.root) as folder:
            save_month(Path(folder), [self.raw, session(21, 18)])
            path = experiment.run(Path(folder), config, self.policy, Settings(), None,
                                  lambda _, msg: messages.append(msg), stop)
            self.assertEqual(experiment.load(path)["区间"]["训练"][0], "2026-12-14")
            self.assertIn("顺延", messages[0])

    def test_experiment(self):
        prompts = []
        def ask(m, question):
            prompts.append((m, question))
            sizes = [.25] if m == "test" else [.5, .6, .7]
            return json.dumps({"候选":[{"规则":dict(self.rule, size=x), "假设":"回归"} for x in sizes]}), 73
        path = experiment.run(self.root, self.config, self.policy, Settings(), ask, lambda *_: None, Event())
        result = experiment.load(path)
        self.assertEqual([p[0] for p in prompts], ["test","review"])
        self.assertNotIn('"验证"', prompts[-1][1])
        self.assertNotIn("留出", prompts[-1][1])
        self.assertNotIn("2026", prompts[-1][1])
        self.assertEqual(result["tokens"], 146)
        self.assertTrue(all(len(r["排名"]) == 3 for r in result["轮报"]))
        self.assertIn("历史前三", prompts[-1][1])
        self.assertIn("年化收益", prompts[-1][1])
        report = path.with_suffix(".md").read_text(encoding="utf8")
        for label in ("训练年化", "验证年化", "留出　年化", "压力　年化", "验证累计收益"):
            self.assertIn(label, report)
        self.assertIn("滑点率", prompts[-1][1])
        self.assertNotIn("净损益", prompts[-1][1])
        self.assertEqual(result["前缀检查"], "一致")
        self.assertEqual(result["试验"][result["锁定编号"]-1]["状态"], "候选")
        self.assertEqual(result["状态"], "通过筛选", result["试验"])
        self.assertTrue((Path(result["导出"])/"指令.csv").is_file())
        self.assertTrue(path.with_suffix(".md").exists())
        self.assertIn("半仓", result["对照"])
        self.assertLess(result["压力"]["收益"], result["留出"]["收益"])
        with self.assertRaises(ValueError):
            experiment.run(self.root, self.config, self.policy, Settings(), ask, lambda *_: None, Event(), path)

    def test_stop_resume(self):
        stop = Event()
        stop.set()
        ask = lambda *_: ('{"code":"bad"}', 10)
        path = experiment.run(self.root, self.config, self.policy, Settings(), ask, lambda *_: None, stop)
        self.assertEqual(experiment.load(path)["状态"], "暂停")
        stop.clear()
        experiment.run(self.root, self.config, self.policy, Settings(), ask, lambda *_: None, stop, path)
        state = experiment.load(path)
        self.assertEqual(state["调用"], 4)
        self.assertEqual(state["试验"][2]["状态"], "格式无效")
        self.assertEqual(state["轮报"][0]["统计"]["有效"], 2)
        self.assertEqual(state["轮报"][1]["统计"]["有效"], 0)

    def test_template_replay(self):
        keys = ["日期", "时间", "期货", "信号", "目标仓位"]
        actual = generate_plugin(self.root, "08_自动研究规则", "IF", "2026-12-08", "2026-12-11",
                                 rules.plugin_parameters(self.rule))
        expected = rules.signals(self.raw.query("product=='IF'"), "IF", "2026-12-08", "2026-12-11", self.rule)
        pd.testing.assert_frame_equal(actual[keys], expected[keys])

    def test_isolation(self):
        market = self.raw.query("product == 'IF'").copy()
        a = rules.signals(market, "IF", "2026-12-08", "2026-12-11", self.rule)
        market.loc[market.trade_date.ge("2026-12-10"), "index_annualized_pct"] = -200
        b = rules.signals(market, "IF", "2026-12-08", "2026-12-11", self.rule)
        pd.testing.assert_frame_equal(a.iloc[:480], b.iloc[:480])
        self.assertFalse(a.equals(b))
        for rule in (dict(self.rule, size=2), dict(self.rule, slots=["04"]), dict(self.rule, code="pass")):
            with self.assertRaises(ValueError):
                rules.validate(rule)

    def test_diagnostics(self):
        secret = "not-a-real-credential"
        diagnostics.log("test","failure", error=ValueError(secret))
        path = self.root/"diag.zip"
        diagnostics.export(path, diagnostics.read("test", "ERROR"))
        with zipfile.ZipFile(path) as z:
            self.assertNotIn(secret.encode(), z.read("events.json"))
            self.assertEqual(set(z.namelist()), {"events.json", "APP_RELEASE.json"})

    def test_nav_gap_is_not_date_gap(self):
        day = dict(anchor_date="2026-12-04", complete=False, reference={"IF":{"etf_unit_nav":None}},
                   valid_basis_rows={"index_basis_points":3840, "etf_basis_points":0})
        report = diagnostics.inspect_indexes([{"days":{"2026-12-07":day}}])
        self.assertEqual(report["日期断点"], [])
        self.assertEqual(report["指数基差有效行"], 3840)
        self.assertIn("IF", report["缺净值或无记录"]["2026-12-07"])

    def test_failed_key_not_persisted(self):
        cfg = Local(self.root/"keys")
        with patch.object(provider, "request", side_effect=RuntimeError):
            self.assertRaises(RuntimeError, provider.connect, cfg, "bad-key")
        self.assertFalse(provider.key_file(cfg).exists())

    def test_key_round_trip(self):
        cfg = Local(self.root/"test-account")
        fake = "unusable-test-password"
        with patch.object(provider, "request", return_value={"test":["default"]}) as sdk:
            provider.connect(cfg, fake)
            provider.connect(cfg, "")
            sdk.assert_called_with(fake)
        self.assertNotIn(fake, provider.key_file(cfg).read_text(encoding="utf8"))
        self.assertNotIn(fake, json.dumps(cfg.read()))

    def test_prevent_repeat_holdout(self):
        cfg = dict(self.config, 起点=self.rule, 已看至="2026-12-14")
        with self.assertRaisesRegex(ValueError, "重叠"):
            experiment.run(self.root, cfg, self.policy, Settings(), None, lambda *_: None, Event())

    def test_no_candidate_on_zero_fills(self):
        cfg = dict(self.config, 调用上限=1)
        self.policy = Policy(initial_shares=100)
        ask = lambda *_: (json.dumps(dict(self.rule, size=.001)), None)
        path = experiment.run(self.root, cfg, self.policy, Settings(), ask, lambda *_: None, Event())
        state = experiment.load(path)
        self.assertEqual(state["状态"], "无候选")
        self.assertEqual(state["调用"], 1)
        self.assertNotIn("留出", state)
        self.assertEqual(state["轮报"][0]["统计"]["无成交"], 3)
        self.assertGreater(state["试验"][0]["训练"]["开仓信号"], 0)
        self.assertIn("有信号无指令", state["试验"][0]["原因"])

    def test_all_rejected_and_replenishment(self):
        from ..lab.monitor import overview, ranking
        cfg = dict(self.config, 最少成交日=3, 轮次=1, 调用上限=2)
        replies = iter([[self.rule]*3, [dict(self.rule, size=.5)]])
        def ask(*_):
            return json.dumps(next(replies)), 100
        path = experiment.run(self.root, cfg, self.policy, Settings(), ask, lambda *_:None, Event())
        s = experiment.load(path)
        self.assertEqual(s["状态"], "无候选")
        self.assertEqual(s["调用"], 1)
        self.assertEqual(len(s["排行榜"]), 3)
        self.assertEqual(s["轮报"][0]["统计"]["重复"], 2)
        self.assertIn("成交日不足", s["试验"][0]["原因"])
        self.assertNotIn("留出", s)
        self.assertIn("有效 3", overview(s, 1))
        self.assertIn("验证排名", ranking(s))
        self.assertIn("卖开期货", provider.system_prompt())

    def test_pause_after_response(self):
        cfg = dict(self.config, 最少成交日=3, 轮次=1, 调用上限=1)
        stop = Event()
        def ask(*_):
            stop.set()
            return json.dumps(self.rule), 37
        path = experiment.run(self.root, cfg, self.policy, Settings(), ask, lambda *_:None, stop)
        s = experiment.load(path)
        self.assertEqual(s["状态"], "暂停")
        self.assertEqual(len(s["当前"]["待测"]), 1)
        stop.clear()
        experiment.run(self.root, cfg, self.policy, Settings(), None, lambda *_:None, stop, path)
        s = experiment.load(path)
        self.assertEqual((s["调用"],s["tokens"],len(s["试验"])),(1,37,3))

    def test_retry_budget_feedback(self):
        cfg = dict(self.config, 最少成交日=3, 轮次=1, 调用上限=3)
        replies = iter([TimeoutError(), json.dumps(dict(self.rule,slots=["00"])), json.dumps(self.rule)])
        def ask(*_):
            response = next(replies)
            if isinstance(response,Exception):
                raise response
            return response, 200
        stop = Event()
        with patch.object(stop, "wait", return_value=False):
            path = experiment.run(self.root, cfg, self.policy, Settings(), ask, lambda *_:None, stop)
        s = experiment.load(path)
        self.assertEqual((s["调用"],s["tokens"],s["未报用量"]),(3,400,1))
        self.assertIn("超时", s["轮报"][0]["提醒"])
        self.assertEqual(len(s["排行榜"]),3)
        self.assertTrue(any("等待重试" in l for l in s["日志"]))
        before = experiment.prompt(s)
        for trial in s["试验"]:
            if "训练" in trial:
                trial.update(验证={"收益":99999},状态="未通过",原因="private")
        self.assertEqual(before,experiment.prompt(s))
        s["留出"] = {"收益":"private"}
        s["试验"][-1]["训练"]["未知"] = "private"
        s["试验"][-1]["依据"] = {"假设":"private"}
        self.assertNotIn("private", experiment.prompt(s))

    def test_token_cap(self):
        cfg = dict(self.config, 最少成交日=3, Token预算=10)
        path = experiment.run(self.root, cfg, self.policy, Settings(), lambda *_:("bad",11), lambda *_:None, Event())
        s = experiment.load(path)
        self.assertEqual(s["调用"],1)
        self.assertIn("仅2套", s["轮报"][0]["提醒"])

    def test_feature_prefix(self):
        market = self.raw.query("product == 'IF'").copy()
        for factor in rules.OPTIONS["factor"]:
            if factor == "初步信号00":
                continue  # Requires 30 full sessions. Tested on its own grid.
            rule = rules.HOLD if factor == "当月持有" else dict(self.rule, factor=factor, slots=["00","01"])
            baseline = rules.signals(market,"IF","2026-12-08","2026-12-09",rule)
            changed = market.copy()
            changed.loc[changed.minute_end.ge("2026-12-08 13:01"),["index_annualized_pct","etf_annualized_pct",
                         "index_basis_points","etf_basis_points"]] = -500.
            actual = rules.signals(changed,"IF","2026-12-08","2026-12-09",rule)
            pd.testing.assert_frame_equal(actual.iloc[:120],baseline.iloc[:120])

    def test_dividend_upgrade(self):
        stop = Event()
        stop.set()
        cfg = dict(self.config, 最少成交日=3, 调用上限=1)
        path = experiment.run(self.root, cfg, self.policy, Settings(), None, lambda *_:None, stop)
        old = experiment.load(path)
        self.assertTrue(old["撮合"]["sync"])
        old["撮合"]["sync"] = False
        del old["分红版本"], old["撮合"]["twap_at_close"]
        old.update(调用=1, 试验=[dict(编号=1, 轮次=1, 规则=self.rule, 状态="模拟异常", 模型="test")])
        experiment.finish_round(old, 1, "单向", "旧任务")
        experiment.save(path, old)
        stop.clear()
        experiment.run(self.root, cfg, self.policy, Settings(), None, lambda *_:None, stop, path)
        new = experiment.load(path)
        self.assertEqual(experiment.load(path.with_suffix(".pre-dividend.bak")), old)
        self.assertFalse(new["撮合"]["sync"])
        self.assertEqual(new["调用"], 1)
        self.assertIn("分红损益", new["试验"][0]["验证"])
        self.assertNotIn("留出", new)
        self.assertEqual(new["排行榜"], [1])

    def test_v1_resume_and_preserve(self):
        stop = Event()
        stop.set()
        cfg = dict(self.config, 最少成交日=3, 调用上限=2)
        path = experiment.run(self.root, cfg, self.policy, Settings(), None, lambda *_:None, stop)
        old = experiment.load(path)
        for key in ("版本", "旧执行口径", "轮报"):
            del old[key]
        old.update(配置=cfg, 调用=1, tokens=77,
                   试验=[dict(轮次=1, 状态="格式无效", 模型="test")])
        experiment.save(path, old)
        stop.clear()
        experiment.run(self.root, cfg, self.policy, Settings(), lambda *_:(json.dumps(self.rule),11),
                       lambda *_:None, stop, path)
        new = experiment.load(path)
        self.assertEqual(experiment.load(path.with_suffix(".v1.bak")), old)
        self.assertTrue(new["旧执行口径"])
        self.assertEqual((new["调用"],new["tokens"],len(new["轮报"])),(2,88,2))
        self.assertEqual(new["试验"][1]["轮次"],2)

    def test_switch_then_stop_on_duplicate(self):
        cfg = dict(self.config, 最少成交日=3, 停滞轮数=3, 轮次=6, 调用上限=6)
        path = experiment.run(self.root, cfg, self.policy, Settings(), lambda *_:(json.dumps(self.rule),1),
                              lambda *_:None, Event())
        s = experiment.load(path)
        self.assertEqual(len(s["轮报"]),4)
        self.assertNotEqual(s["轮报"][-1]["方向"],cfg["方向"])
        self.assertIn("提前停止",s)

    def test_reuse_frozen_sample_blocked(self):
        with TemporaryDirectory(dir=self.root) as temp:
            root = Path(temp)
            save_month(root, [self.raw])
            cfg = dict(self.config, 轮次=1, 调用上限=1)
            def run():
                return experiment.load(experiment.run(root, cfg, self.policy, Settings(),
                    lambda *_:(json.dumps(self.rule),1), lambda *_:None, Event()))
            self.assertIn("留出",run())
            blocked = run()
            self.assertEqual(blocked["状态"],"留出已使用")
            self.assertNotIn("留出",blocked)

    def test_model_down(self):
        cfg = dict(self.config, 轮次=1, 调用上限=2, 最少成交日=3)
        stop = Event()
        def unavailable(*_):
            raise RuntimeError("secret")
        with patch.object(stop,"wait",return_value=False):
            path = experiment.run(self.root, cfg, self.policy, Settings(), unavailable, lambda *_:None, stop)
        s = experiment.load(path)
        self.assertNotIn("secret",str(s))
        self.assertEqual((s["调用"],len(s["排行榜"])),(2,2))
        self.assertIn("模型异常",s["轮报"][0]["提醒"])

    def test_research_side_to_actual_fills(self):
        market = self.raw.query("product == 'IF'").copy()
        for side, expected in ((-1, {"买入","卖开"}), (1, {"卖出","买开"})):
            sample = market.copy()
            sample["index_annualized_pct"] *= -side
            intent = rules.signals(sample,"IF","2026-12-08","2026-12-09",dict(self.rule,side=side))
            self.assertEqual(intent.信号.dropna().iloc[0],side)
            out = run_intents(self.root, intent, self.policy, Settings())
            self.assertTrue(expected.issubset(set(out["成交"].方向)))
            experiment.audit(out)

    def test_long_only_round_reject_then_recover(self):
        cfg = dict(self.config, 方向="只卖ETF买期货", 轮次=1, 调用上限=2, 最少成交日=3)
        replies = iter([[self.rule], [rules.HOLD,dict(self.rule,side=1)]])
        def ask(*_):
            return json.dumps(next(replies)), 10
        path = experiment.run(self.root,cfg,self.policy,Settings(),ask,lambda *_:None,Event())
        state = experiment.load(path)
        self.assertEqual(state["试验"][1]["原因"],"违反研究方向")
        self.assertTrue(all(t["规则"]["side"] == 1 for t in state["试验"] if "规则" in t))
        hold = state["试验"][2]
        self.assertEqual(hold["来源"],"模型")
        self.assertEqual(hold["规则"],rules.HOLD)
        self.assertEqual(hold["验证"]["开仓信号"],1)
        self.assertEqual(state["轮报"][0]["统计"]["有效"],3)

    def test_annual_display_preserves_rank_and_old_records(self):
        from ..backtest import annualized
        from ..lab.feedback import annual, annual_text, rank
        from ..lab.monitor import history_lines
        self.assertAlmostEqual(annualized(.1,126),.21)
        self.assertAlmostEqual(annualized(-.19,504),-.1)
        self.assertEqual(annualized(0,10),0)
        self.assertIsNone(annualized(.1,0))
        self.assertIsNone(annualized(-1,5))
        self.assertEqual(annual_text({}),"—")
        a = dict(收益=.10, 回撤=.06, 交易日=126, 成交日=3)
        b = dict(收益=.06, 回撤=.01, 交易日=126)
        self.assertAlmostEqual(annual(a),.21)
        rows = [dict(验证=a), dict(验证=b)]
        self.assertEqual(rank(rows)[0]["验证"],b)
        curve = history_lines(dict(试验=rows, 轮报=[dict(历史收益=.10, 历史评分=.05)]))
        self.assertAlmostEqual(curve["历史年化"][0],.21)
        self.assertEqual(curve["历史评分"],[.05])
        self.assertNotIn("年化收益",a)

    def test_annual_backtest_both_denominators(self):
        intent = rules.signals(self.raw.query("product=='IF'"),"IF","2026-12-08","2026-12-09",self.rule)
        out = run_intents(self.root,intent,self.policy,Settings())
        stats = out["绩效"].iloc[0]
        for name in ("额度","实际"):
            expected = out["每日"][name+"净值"].iloc[-1]**126-1
            self.assertAlmostEqual(stats[name+"年化收益率"], expected)
        metrics = experiment.metrics(out)
        self.assertEqual(metrics["年化收益"],stats.额度年化收益率)
        self.assertEqual(metrics["峰值口径年化收益"],stats.实际年化收益率)
        sent = experiment.public_feedback(dict(状态="候选", 训练=metrics, 验证=metrics, 留出=metrics))
        self.assertNotIn("验证",sent)
        self.assertNotIn("留出",sent)
        self.assertAlmostEqual(sent["训练"]["年化收益"],metrics["年化收益"],places=6)
