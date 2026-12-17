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
        cls.policy = Policy(initial_shares=1200000, open_minutes=1, close_minutes=1)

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
            return json.dumps(dict(self.rule, size=.25 if m=="test" else .5)), 73
        path = experiment.run(self.root, self.config, self.policy, Settings(), ask, lambda *_: None, Event())
        result = experiment.load(path)
        self.assertEqual([p[0] for p in prompts], ["test","review"])
        self.assertIn("验证", prompts[-1][1])
        self.assertNotIn("留出", prompts[-1][1])
        self.assertNotIn("2026", prompts[-1][1])
        self.assertEqual(result["tokens"], 146)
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
        self.assertEqual(state["状态"], "无有效试验")
        self.assertEqual(state["调用"], 2)
        self.assertEqual(state["试验"][0]["状态"], "格式无效")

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
        ask = lambda *_: (json.dumps(dict(self.rule, size=.001)), None)
        path = experiment.run(self.root, cfg, self.policy, Settings(), ask, lambda *_: None, Event())
        state = experiment.load(path)
        self.assertEqual(state["状态"], "无候选")
        self.assertEqual(state["调用"], 1)
        self.assertNotIn("留出", state)
