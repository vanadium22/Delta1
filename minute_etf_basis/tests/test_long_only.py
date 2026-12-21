"""Directional control with matched, unchanged and widening discounts. No company data."""
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from ..app_settings import LOCAL_ARTIFACTS
from ..backtest import export_results
from ..decision import Policy
from ..execution import Settings
from ..lab import experiment, feedback, rules
from ..research import save_month
from ..strategy import run_intents
from ..test_validation import session
from ..plugins.runner import generate_plugin


def scenario(root, close, export=False):
    parts = []
    for day, prior in [(14,11),(15,14),(16,15),(17,16),(18,17)]:
        bars = session(day, prior)
        if day >= 16:
            front = bars.slot.eq("00")
            bars.loc[front,"future_close"] = close
            for key in ("index","etf"):
                bars.loc[front,key+"_basis_points"] = close-4000
                if day != 18:
                    bars.loc[front,key+"_annualized_pct"] = (close-4000)/4000*365/(18-day)*100
        parts.append(bars)
    save_month(root,parts)
    # Explicit fixture for the model response boundary. Never call an external model here.
    reply = '{"候选":[{"规则":{"factor":"当月持有","slots":["00"],"side":1,"days":1,"entry":85,"exit":50,"session":"全天","size":0.25,"sizing":"固定"}}]}'
    rule = feedback.decode_batch(reply, 1, 1, True, True)[0]["规则"]
    frame = generate_plugin(root,"08_自动研究规则","IF","2026-12-15","2026-12-18",rules.plugin_parameters(rule))
    policy = Policy(opportunity_minutes=None, initial_shares=1200000,initial_cash=4800000,open_minutes=1,close_minutes=1)
    result = run_intents(root, frame, policy, Settings())
    metrics = experiment.metrics(result)
    if export:
        print(close, export_results(result, root))
        print(result["成交"][["日期","分钟","实际标的","方向","数量","成交价"]].to_string(index=False))
        print({k:metrics[k] for k in ("净损益","费用滑点","收益","回撤","完整周期")})
    return metrics, result


class LongOnlyTests(TestCase):
    def test_control(self):
        parent = LOCAL_ARTIFACTS/"validation"/date.today().isoformat()/"minute_etf_basis"
        parent.mkdir(parents=True,exist_ok=True)
        for close in (4000,3990,3980):
            with self.subTest(close=close), TemporaryDirectory(dir=parent) as tmp:
                metrics, result = scenario(Path(tmp),close)
                self.assertEqual(metrics["开仓信号"],1)
                self.assertEqual(metrics["完整周期"],1)
                fills = result["成交"]
                self.assertEqual(set(fills.loc[fills.日期=="2026-12-15","方向"]),{"买开","卖出"})
                self.assertEqual(set(fills.loc[fills.日期=="2026-12-17","方向"]),{"卖平","买入"})
                self.assertEqual(result["组合"].iloc[-1].ETF偏离,0)
                self.assertEqual(sorted(fills.数量.tolist()),[1,1,300000,300000])
                self.assertAlmostEqual(metrics["净损益"]+metrics["费用滑点"],(close-3990)*300,places=5)

    def test_reject_wrong_direction(self):
        for rule in (rules.DEFAULT, dict(rules.DEFAULT,side=1)):
            item = feedback.decode_batch(json.dumps(rule),1,5,True,True)[0]
            self.assertEqual(item["状态"],"格式无效")
        state = dict(配置={"方向":feedback.LONG_ONLY,"最少成交日":3,"回撤上限":.05}, 最大窗口=5, 试验=[])
        self.assertIn("当月持有参数",experiment.prompt(state))


if __name__ == "__main__":
    for end in (4000,3990,3980):
        root = LOCAL_ARTIFACTS/"validation"/date.today().isoformat()/"minute_etf_basis"/"long-only"/str(end)
        scenario(root, end, export=True)
