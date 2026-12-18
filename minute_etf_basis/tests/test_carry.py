import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import pandas as pd

from .. import buddy_cycle as cycle, workbuddy as wb
from ..app_settings import LOCAL_ARTIFACTS
from ..lab import carry, formula
from ..signals import TIMES
from ..test_validation import session


class Carry(TestCase):
    def setUp(self):
        self.raw = session(10,9).query("product=='IM'").copy()
        self.d = "2026-12-10"
        self.calendar = {self.d:"2026-12-11","2026-12-11":"2026-12-14"}

    def test_persistent(self):
        self.raw["index_basis_points"] = 1.
        self.raw.loc[self.raw.minute_end.dt.strftime("%H:%M")==TIMES[10],"index_basis_points"] = -1.
        def get(k):
            return carry.signals(self.raw,"IM",self.d,self.d,k,self.calendar,wb.POLICY)
        a,b = get("B1"),get("B2")
        self.assertEqual(a.信号.sum(),24)
        self.assertEqual(b.信号.sum(),1)
        self.assertTrue(b.信号.isna().iloc[2])
        self.assertTrue(a.本次比例.eq(1).all())
        self.assertTrue(get("B3").期货.eq("IM01").all())
        self.raw["index_annualized_pct"] = self.raw.slot.map({"00":1,"01":0,"02":-5,"03":1})
        self.raw.loc[self.raw.minute_end.dt.strftime("%H:%M")!=TIMES[0],"index_annualized_pct"] *= -1
        self.assertTrue(get("B4").期货.eq("IM02").all())
        self.assertIsNone(carry.theoretical(self.raw,self.d,self.d))

    def test_slots(self):
        code = "enter = clock > 932\nleave = clock > 1400"
        for slot in ("00","01","02","03"):
            x = formula.generate(self.raw,self.d,self.d,code,"IM",-1,slot)
            self.assertTrue(x.期货.eq("IM"+slot).all())
            self.assertIn(-1,x.信号.values)
        self.assertNotEqual(wb.digest(dict(脚本=code)),wb.digest(dict(脚本=code,合约="01")))
        self.assertEqual(wb.digest(dict(脚本=code)),wb.digest(dict(脚本=code,合约="00")))

    def test_difference(self):
        m = dict(日期=["d"],成交日=1,平均份额使用率=1.,年化收益=.1,净值=[1.0004])
        ref = dict(基准="B1",品种="IM",训练=m)
        t = dict(品种="IM",方向值=1,训练=dict(m,平均份额使用率=.5,年化收益=.08))
        x = carry.incremental(t,[ref])["B1"]
        self.assertAlmostEqual(x["规模差额"]+x["等使用率后差额"],-.02)
        self.assertFalse(carry.incremental(dict(t,方向值=-1),[ref]))
        self.assertFalse(carry.incremental(dict(t,品种="IF"),[ref]))

    def test_stopping_and_legacy(self):
        old = dict(轮报=[{}]*4)
        self.assertTrue(cycle.finished(old))
        c = dict(轮报=[],轮次上限=8,停滞停止=2)
        for n in (1,2):
            r = dict(编号=[])
            c["轮报"].append(r)
            cycle.keep_progress(c,{"试验":[]},r,{})
            self.assertEqual(cycle.finished(c),n==2)
        self.assertIn("切换",r["进展"]["下一步"])

    def test_plan(self):
        directory = LOCAL_ARTIFACTS/"validation"/"2026-12-18"/"minute_etf_basis"
        directory.mkdir(parents=True,exist_ok=True)
        with TemporaryDirectory(dir=directory) as tmp:
            path = Path(tmp)/"round1.json"
            jobs = [dict(方向="窗口",合约=s,代码=["enter = basis < 0","leave = basis > 1"]) for s in ("00","01","02")]
            plan = dict(候选=jobs,轮次=1,轮次上限=8,参照=0,分析="不足",假设="换约",模式="新策略")
            path.write_text(json.dumps(plan))
            self.assertEqual(cycle.read_plan(path,1,[0],{},{} )["轮次上限"],8)
            for update in ({"组合":[]},{"轮次上限":21},{"停滞停止":-2}):
                path.write_text(json.dumps(plan|update))
                with self.assertRaises(ValueError):
                    cycle.read_plan(path,1,[0],{},{} )
