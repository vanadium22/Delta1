from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd

from .. import benchmark as bm
from ..app_settings import LOCAL_ARTIFACTS
from ..lab import performance, feedback
from ..test_validation import session


class Benchmark(TestCase):
    def test_slot_weight_expiry_missing_calendar(self):
        data = pd.DataFrame(dict(trade_date=["2026-12-14"]*5,anchor_date=["2026-12-11"]*5,
                                 slot=["00","00","01","02","03"],remaining_days=[4,4,32,90,180],
                                 index_annualized_pct=[-5.,-15.,-20.,10.,-20.]))
        def item():
            return bm.daily(data)["2026-12-14"]
        self.assertAlmostEqual(item()[0],.2*3/365)
        data.loc[:1,"remaining_days"] = 0
        data.loc[:1,"index_annualized_pct"] = np.nan
        self.assertIn("最远月03",item()[1])
        self.assertAlmostEqual(item()[0],.2*3/365)
        data.loc[2,"index_annualized_pct"] = np.nan
        self.assertAlmostEqual(item()[0],.2*3/365)
        data.loc[4,"index_annualized_pct"] = np.nan
        self.assertIsNone(item()[0])
        self.assertNotIn("基准净值",bm.compare([item()],.1,1))

    def test_additive_and_boundary(self):
        m = bm.compare([(.01,"四档")]*252,.12,.5)
        self.assertAlmostEqual(m["基准年化收益率"],2.52)
        self.assertAlmostEqual(m["超额年化收益率"],-2.4)
        self.assertAlmostEqual(m["单位仓位捕获率"],.24/2.52)
        self.assertIsNone(bm.compare([(-.01,"四档")],.12,1)["贴水捕获率"])
        self.assertIsNone(bm.compare([(.01,"四档")],.12,0)["单位仓位捕获率"])
        m.update(日期=["a","b"],净值=[1.0]*252,交易日=252,收益=0.,年化收益=0.,回撤=0.,夏普=None)
        self.assertEqual(len(bm.curves(m)),2)
        from ..lab.regimes import evaluate
        sample = dict(m,日期=list(range(252)))
        windows = evaluate(sample,{})["近期"]
        self.assertAlmostEqual(windows["60"]["理论贴水年化"],1.6**(252/60)-1,places=6)
        t = dict(编号=1,状态="已训练",训练=m)
        sent = feedback.public_feedback(dict(t,留出={"基准年化收益率":99}))
        self.assertNotIn("留出",sent)
        self.assertNotIn("基准净值",sent["训练"])
        self.assertAlmostEqual(sent["训练"]["基准年化收益率"],2.52)
        canvas = Mock()
        canvas.winfo_width.return_value = 880
        canvas.winfo_height.return_value = 450
        performance.draw(canvas,dict(锁定编号=2,留出=m),t)
        curves = [c for c in canvas.create_line.call_args_list if c.kwargs.get("fill")=="#803aa7"]
        self.assertEqual(len(curves),1)

    def test_increment_and_repair(self):
        parent = LOCAL_ARTIFACTS/"validation"/"2026-12-18"/"minute_etf_basis"
        parent.mkdir(parents=True,exist_ok=True)
        with TemporaryDirectory(dir=parent) as tmp, patch.object(bm,"daily",wraps=bm.daily) as aggregate:
            root = Path(tmp)
            a = session(10,9).assign(index_annualized_pct=-10.)
            b = session(11,10).assign(index_annualized_pct=-20.)
            days = ["2026-12-10","2026-12-11"]
            bm.research.save_month(root,[a])
            first = bm.series(root,"IM",days[:1])
            self.assertAlmostEqual(first[0][0],.1/365)
            bm.month.cache_clear()
            with patch.object(bm.research,"read_minutes",side_effect=AssertionError):
                self.assertEqual(bm.series(root,"IM",days[:1]),first)
            bm.research.save_month(root,[b])
            both = bm.series(root,"IM",days)
            self.assertAlmostEqual(both[1][0],.2/365)
            self.assertEqual(aggregate.call_args.args[0].trade_date.unique().tolist(),days[1:])
            bm.research.save_month(root,[a.assign(index_annualized_pct=5.)])
            fixed = bm.series(root,"IM",days)
            self.assertAlmostEqual(fixed[0][0],-.05/365)
            self.assertEqual(fixed[1],both[1])
            self.assertEqual(aggregate.call_args.args[0].trade_date.unique().tolist(),days[:1])
            self.assertEqual(aggregate.call_count,3)
