from dataclasses import replace
from unittest import TestCase, mock

import numpy as np
import pandas as pd

from .. import test_validation as fixture
from ..research import save_month
from ..signals import normalize_intents
from ..lab import carry3 as c
from ..lab.discount import Rule, Market, Signals


class Carry(TestCase):
    setUp = fixture.Audit.setUp

    def test_stock_account(self):
        save_month(self.root,[fixture.session(10,9),fixture.session(11,10)])
        data = normalize_intents(fixture.flags((10,"09:32",1),(10,"09:34",0),(10,"09:36",1),
                             (10,"09:38",0),(10,"09:40",1),(11,"09:32",1)).assign(
                                目标仓位=[.75,0.,1.,0.,1.,1.]))
        for mode in ("理想日内","理想单向"):
            p,cfg,allow = c.environment(mode)
            out = c.simulate(self.root,data,"2026-12-11",replace(p,initial_shares=1200000),
                             cfg,intraday=allow,long_only=True)
            c.lab.audit(out)
            self.assertEqual(c.check_inventory(out,"510300",allow),int(allow))
            fills = out["成交"]
            sales = fills.loc[fills.方向=="卖出"]
            if allow:
                self.assertEqual(sales.数量.tolist(),[900000,300000,1200000])
                self.assertEqual(sales.分钟.tolist(),["09:32","09:36","09:32"])
                self.assertEqual(out["组合"].ETF实仓.tolist(),[1200000,0])
            else:
                self.assertFalse(fills.方向.eq("买入").any())
            self.assertFalse(fills.方向.eq("卖开").any())
        with self.assertRaisesRegex(ValueError,"反向"):
            c.simulate(self.root,fixture.flags((10,"10:00",-1)),"2026-12-10",p,cfg,long_only=True)

    def test_conditions(self):
        for mode in c.MODES:
            p,cfg,allow = c.environment(mode)
            ideal = "理想" in mode
            self.assertEqual(allow,"日内" in mode)
            self.assertEqual((cfg.instant,cfg.guaranteed,cfg.unlimited,p.ignore_opportunity),(ideal,)*4)
            self.assertFalse(cfg.full_position or cfg.etf_slip or cfg.future_slip)
            self.assertEqual(cfg.etf_fee==0,ideal)
            self.assertEqual((p.opportunity_minutes,p.volume_days),(10,30))

    def test_causal_and_attribution(self):
        parts = []
        for i in range(5,11):
            s = fixture.session(i,i-1)
            s = s.loc[s["product"]=="IC"].copy()
            s["etf_annualized_pct"] = -5 if i<10 else -10
            s["etf_basis_points"] = -20 if i<10 else -40
            parts.append(s)
        raw = pd.concat(parts,ignore_index=True)
        p,cfg,_ = c.environment("窗口日内")
        day = "2026-12-10"
        calendar = {day:"2026-12-11","2026-12-11":"2026-12-14"}
        a = Market(raw,calendar,p)
        raw.loc[(raw.trade_date==day)&(raw.minute_end.dt.hour>=11),
                ["etf_annualized_pct","etf_basis_points"]] = 100
        b = Market(raw,calendar,p)
        for f in range(10):
            rule = Rule(f,days=5)
            left,right = [Signals(m,rule,cfg)(day,2,{},[]) for m in (a,b)]
            self.assertEqual(left,right)
            self.assertEqual(left[0]["信号"],1)
        s = Signals(a,Rule(4,days=5),cfg)
        i = a.offset[day]
        code = a.codes[-1][0]
        a.tenor[i,0],a.tenor[i+1,0] = 10,3
        a.points[i+1,0] = -12
        f = dict(实际标的=code,方向="买开",数量=2,分钟="09:31")
        self.assertEqual(s(day,1,{code:2},[f])[0]["目标仓位"],0)
        s.settle(day,[dict(f,方向="卖平",分钟="09:32")])
        self.assertAlmostEqual(s.natural,28*2*200)
        self.assertAlmostEqual(s.extra,0)
        s2 = Signals(a,Rule(4,days=5),cfg)
        a.points[i+1,0] = np.nan
        s2.settle(day,[dict(f,方向="买开",分钟="09:31")])
        s2.settle(day,[dict(f,方向="卖平",分钟="09:32")])
        self.assertEqual((s2.natural,s2.extra,s2.unattributed),(0,0,2))

    def test_matrix_and_resume(self):
        days = list(pd.bdate_range("2024-01-04",periods=150).strftime("%Y-%m-%d"))
        def prepare(root,product):
            return product,(None,[(d,{},None) for d in days]),product
        def evaluate(root,product,prepared,rule,mode):
            winner = 1+c.UNIVERSE.index(product)+c.MODES.index(mode)
            return dict(规则=c.asdict(rule),开发占用日=10,开发评分=-abs(rule.family-winner),
                        后段收益=-rule.family)
        with mock.patch.object(c,"prepare",side_effect=prepare),mock.patch.object(
                c,"evaluate",side_effect=evaluate) as ev,mock.patch("builtins.print"),mock.patch.multiple(
                c.wb.dividends,FIRST="2020-01-01",LAST="2026-12-31",DISTRIBUTIONS=[1]):
            feedback = c.run(self.root)
            self.assertNotIn("后段",str(feedback))
            self.assertNotIn("分年收益",str(feedback))
            path = next((self.root/"workbuddy/strategies").glob("carry3-*.json"))
            c.lab.save(path,{"IM/窗口日内":[dict(family=3,entry="ratio",exit="time")]})
            report = c.run(self.root,"finish")
            self.assertEqual(len(report["分组"]),12)
            self.assertTrue(all(len(v)==5 for v in report["交叉测试"].values()))
            self.assertEqual(report["分组"]["IM/理想单向"]["优胜规则"]["family"],6)
            count = ev.call_count
            self.assertEqual(c.run(self.root,"finish"),report)
            self.assertEqual(count,ev.call_count)
            c.lab.save(path,{})
            with self.assertRaisesRegex(ValueError,"冻结"):
                c.run(self.root,"finish")

    def test_added_rules_do_not_displace_first_round_trials(self):
        def rank(rule):
            return dict(规则=c.asdict(rule),开发占用日=6,开发评分=10*(rule.entry=="ratio")+int(rule.family==3),
                        后段收益=0.)
        first = c.search(rank,[])
        second = c.search(rank,[dict(family=7,entry="ratio")])
        self.assertTrue({c.key(Rule(**r["规则"])) for r in first["排名"]} <=
                        {c.key(Rule(**r["规则"])) for r in second["排名"]})
        self.assertEqual(second["优胜规则"]["entry"],"ratio")

    def test_reject_later_data(self):
        data = pd.DataFrame({"trade_date":["2025-10-17"]})
        with mock.patch.object(c.wb,"prepare",return_value=(data,((None,{},None),()),"x")) as prepare:
            with self.assertRaisesRegex(ValueError,"训练边界"):
                c.prepare(self.root,"IF")
            prepare.assert_called_once_with(self.root,"训练","IF")
