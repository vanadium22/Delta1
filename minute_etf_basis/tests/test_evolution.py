from unittest import TestCase

import pandas as pd

from ..lab import evolution, shared


class Evolution(TestCase):
    def test_inheritance(self):
        parent = dict(脚本="private_name = basis < -2 # confidential\nenter = private_name\nleave = basis > 0")
        template = evolution.template(parent)
        self.assertEqual(template,dict(v1="basis < -2",enter="v1",leave="basis > 0"))
        revised = evolution.derive(dict(继承=7,修改={"enter":"confirm(v1, 8)"}),{7:parent})
        self.assertNotIn("private",revised)
        self.assertIn("confirm(v1, 8)",revised)
        for bad in [dict(继承=8),dict(继承=7,修改={"enter":"v1"}),dict(继承=7,修改={"basis":"0"})]:
            with self.assertRaises(ValueError):
                evolution.derive(bad,{7:parent})

    def test_shared_budget(self):
        def part(pnl,turn,used):
            return pd.DataFrame(dict(净损益=pnl,手续费=0.,印花税=0.,滑点成本=0.,占用=used,成交额=turn),
                                index=["2025-03-31","2025-04-01"])
        a,b = part([10,-10],200,600),part([-5,0],100,300)
        m = shared.aggregate([("IM",a),("IC",b)],1000.)
        self.assertAlmostEqual(m["收益"],1.005*.99-1)
        self.assertAlmostEqual(m["回撤"],.01)
        self.assertAlmostEqual(m["最高份额使用率"],.9)
        self.assertLess(m["一基点年化"],m["半基点年化"])
        self.assertLess(m["半基点年化"],m["年化收益"])
        self.assertEqual(len(m["季度累计"]),2)
        with self.assertRaises(ValueError):
            shared.aggregate([("IM",a),("IC",b.iloc[:1])],1000.)

    def test_conflict(self):
        def signal(values):
            return pd.DataFrame(dict(日期="2025-01-02",时间=range(4),期货="IM00",信号=values,
                                     目标仓位=[abs(x) if x is not None else None for x in values]))
        frame = shared.combine(signal([1,None,0,None]),signal([None,-1,None,0]))
        self.assertEqual(frame.信号.tolist(),[1,0,-1,0])
        self.assertEqual(frame.目标仓位.tolist(),[1,0,1,0])

    def test_old_record_and_equivalent_fills(self):
        first = dict(编号=1,品种="IM",方向值=1,策略名="first",脚本="enter=basis<0\nleave=basis>0",
                     训练=dict(成交日=5,年化收益=.05,收益=.1,回撤=.01,夏普=1,年化双腿成交额倍数=100))
        second = dict(first,编号=2,策略名="second",训练=dict(first["训练"],年化双腿成交额倍数=30))
        self.assertGreater(evolution.low_score(second),evolution.low_score(first))
        first.update(成交摘要="a",信号摘要="b")
        clone = dict(second,编号=3,继承=1,成交摘要="a",信号摘要="c")
        evolution.compare(clone,[first,second])
        self.assertEqual(clone["同成交"],1)
        self.assertNotIn("同信号",clone)
        self.assertEqual(clone["改变量"]["年化双腿成交额倍数"],-70)
        self.assertNotIn(3,evolution.shortlist({"试验":[first,second,clone]}))
