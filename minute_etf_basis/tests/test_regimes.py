from unittest import TestCase

import numpy as np
import pandas as pd

from ..lab import regimes as g


class RegimeTests(TestCase):
    def test_prior_day_and_expiry(self):
        raw = pd.DataFrame(dict(series=["IM00"]*8,trade_date=list("abcdefgh"),
                                remaining_days=[10]*5+[2,6,5],
                                index_annualized_pct=[-15,-8,-3,2,3,-30,np.nan,-4]))
        self.assertEqual(list(g.classes(raw,"IM").values()),[9,-2,-1,0,1,2,9,9])
        before = g.classes(raw,"IM")["e"]
        raw.loc[4:,"index_annualized_pct"] = -100
        self.assertEqual(g.classes(raw,"IM")["e"],before)

    def test_forward_freeze(self):
        def row(i, late):
            r = np.r_[np.full(252,i*.0001),np.full(60,late),np.zeros(85)]
            return dict(品种="IM",基准=f"B{i}",训练=dict(日期=list(range(len(r))),净值=(1+r).cumprod().tolist()))
        rows = [row(i,0) for i in range(1,6)]
        first = g.walk(rows)["IM"]
        self.assertEqual((first["完整窗"],first["尾段天"]),(2,25))
        rows[-1] = row(5,-.005)
        now = g.walk(rows)["IM"]["明细"]
        self.assertEqual(now[0]["选择"],first["明细"][0]["选择"])
        self.assertEqual(now[0]["选择"],"B5")
        self.assertEqual(now[1]["选择"],"B4")
        self.assertLess(now[0]["累计"],0)
        m = rows[-1]["训练"]
        diag = g.evaluate(m,{},rows[0]["训练"])
        self.assertEqual(diag["完整窗"],2)
        self.assertEqual(diag["近期"]["60"]["回撤"],0)
        self.assertGreater(diag["近期"]["120"]["回撤"],0)
        self.assertEqual(diag["环境"]["未知"]["天"],397)
        self.assertIn("不足",g.walk(rows[:-1])["IM"])

    def test_short_history_and_initial_loss(self):
        d = g.evaluate(dict(日期=list(range(60)),净值=[.95]*60),{})
        self.assertEqual(d["完整窗"],0)
        self.assertEqual(set(d["近期"]),{"60"})
        self.assertEqual(d["近期"]["60"]["回撤"],.05)
        self.assertIsNone(d["胜B1窗"])
