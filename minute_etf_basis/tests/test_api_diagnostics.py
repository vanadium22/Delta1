import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from ..app_settings import LOCAL_ARTIFACTS
from ..lab import autonomous as driver, provider
from ..lab.performance import draw
from .. import benchmark


def history():
    result = dict(状态="生成下一轮",已完成轮次=1,研究进展=[],可用参照=[1],各组合基准=[],持有基准=[],
                  历史模板=[],本轮反馈=[],组合结果=[],当轮模板={},稳定性={},滚动择优={})
    for p in ("IF","IH","IC","IM"):
        for i in range(12):
            key = len(result["本轮反馈"])+1
            side = "卖ETF买期货" if i%2 else "买ETF卖期货"
            t = dict(编号=key,品种=p,方向=side,训练=dict(年化收益=.08,回撤=.02,平均份额使用率=.8,
                     基准年化收益率=.10,夏普=1.8,成交日=123,一基点年化=.07,贴水捕获率=.8,费用率=.003))
            if i<4:
                result["持有基准"].append(dict(t,基准=f"B{i+1}"))
            if i in (4,5):
                result["各组合基准"].append(t)
                result["组合结果"].append(dict(前三=[t]*3))
            result["历史模板"].append(dict(编号=key,品种=p,方向=side,低换手评分=.12,
                赋值=dict(enter="basis <= -10",leave="basis >= 2"),季度累计=[.02]*12))
            result["本轮反馈"].append(dict(编号=key,策略序号=str(i//2),品种=p,方向=side,状态="已训练",同成交=None,继承=None))
            result["稳定性"][str(key)] = dict(完整窗=6,正收益窗=4,胜B1窗=2,
                环境={k:dict(天=50,日均bp=1.5) for k in ("深贴水","浅贴水","近平","未知")},
                近期={str(k):dict(年化=.1,回撤=.02,夏普=1.4,利用率=.5) for k in (60,120,252)})
    return result


class Diagnostics(TestCase):
    def setUp(self):
        parent = LOCAL_ARTIFACTS/"validation"/"2026-12-18"/"minute_etf_basis"
        parent.mkdir(parents=True,exist_ok=True)
        temp = TemporaryDirectory(dir=parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cfg = dict(目标="低换手",模型="mock",推理="max",轮次=3,分钟=30,调用上限=4,停滞轮数=0,Token预算=0)

    def test_codes_and_sdk(self):
        for message,retry,reason in (("HTTP 403",False,"权限"),("HTTP 429",True,"限流"),
                  ("HTTP 400 context_length_exceeded",True,"上下文"),("HTTP 502",True,"网关"),
                  ("HTTP 401",False,"认证"),("timed out",True,"超时")):
            e = provider.failure(RuntimeError(message+" key=secret"))
            self.assertEqual(e.retry,retry)
            self.assertIn(reason,str(e))
            self.assertNotIn("secret",str(e))
        async def query(**kwargs):
            yield type("ErrorMessage",(),{"error":"HTTP 403 secret"})()
        opts = Mock()
        sdk = SimpleNamespace(__file__=__file__,query=query,CodeBuddyAgentOptions=opts)
        with patch.dict("sys.modules",{"codebuddy_agent_sdk":sdk}),patch.object(provider.sys,"platform","linux"):
            with self.assertRaisesRegex(provider.Failure,"403"):
                provider.request("secret","mock","max","{}",timeout=321)
        self.assertEqual(opts.call_args.kwargs["request_timeout_ms"],321000)
        self.assertEqual(opts.call_args.kwargs["tools"],[])

    def test_compact_retry(self):
        calls = []
        def ask(cfg,prompt):
            calls.append(prompt)
            self.assertEqual(cfg["请求秒数"],420)
            raise TimeoutError("secret")
        stop = Event()
        with patch.object(driver.cycle,"run",return_value=history()),patch.object(stop,"wait",return_value=False):
            s = driver.run(self.root,self.cfg,ask,stop,lambda *_:None)
        self.assertEqual(s["调用"],2)
        self.assertEqual(s["未报用量"],2)
        self.assertIn("超时",s["阶段"])
        self.assertNotIn("secret",str(s))
        self.assertLess(len(calls[1]),len(calls[0]))
        for prompt,cap in zip(calls,(20000,9500)):
            self.assertLessEqual(len(prompt),cap)
            info = json.loads(prompt)
            self.assertTrue(info["稳定性"])
            self.assertTrue(info["历史模板"])
            self.assertEqual(len(info["领先"]),8)

    def test_permission_stops(self):
        with patch.object(driver.cycle,"run",return_value=history()):
            s = driver.run(self.root,self.cfg,Mock(side_effect=RuntimeError("HTTP 401 key=secret")),
                           Event(),lambda *_:None)
        self.assertEqual(s["调用"],1)
        self.assertIn("401",s["阶段"])
        self.assertNotIn("secret",str(s))

    def test_display_only(self):
        days = ["2025-01-02","2025-01-03"]
        m = dict(日期=days,净值=[1.,1.01],交易日=2,收益=.01,年化收益=.5,回撤=0.,夏普=None)
        future = dict(m,日期=["2025-01-06","2025-01-07"])
        trial = dict(编号=2,训练=m,验证=future,留出=future)
        with patch.object(benchmark,"series",return_value=[(.01,"四档")]*2) as read:
            overlay = benchmark.historical(self.root,"IM",dict(训练=days,验证=future["日期"],留出=future["日期"]),trial)
        read.assert_called_once_with(self.root,"IM",days)
        self.assertNotIn("基准净值",m)
        self.assertNotIn("留出",overlay)
        self.assertNotIn("基准净值",overlay["验证"])
        shown = dict(trial,训练=dict(m,**overlay["训练"]))
        canvas = Mock()
        canvas.winfo_width.return_value = 850
        canvas.winfo_height.return_value = 420
        draw(canvas,dict(锁定编号=2),shown)
        self.assertEqual(sum(c.kwargs.get("fill")=="#803aa7" for c in canvas.create_line.call_args_list),1)
