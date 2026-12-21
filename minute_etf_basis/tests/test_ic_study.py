from unittest import TestCase
from unittest.mock import patch
from tempfile import TemporaryDirectory
from pathlib import Path

import numpy as np
import pandas as pd

from ..app_settings import LOCAL_ARTIFACTS
from ..lab import ic_study as study
from ..test_validation import session


class Study(TestCase):
    def test_prefix_and_modes(self):
        parts = []
        for i in (9,10,11):
            bars = session(i,i-1)
            bars = bars[bars["product"]=="IC"].copy()
            bars["index_annualized_pct"] = -i
            parts.append(bars)
        data = pd.concat(parts,ignore_index=True)
        day = "2026-12-10"
        calendar = {day:"2026-12-11","2026-12-11":"2026-12-14"}
        for i in range(8):
            spec = study.Spec(i,window=1)
            base = study.frame(data,day,calendar,spec)
            prefix = study.frame(data.loc[data.trade_date.le(day)],day,calendar,spec)
            pd.testing.assert_frame_equal(prefix,base.iloc[:240])
            self.assertFalse(base.信号.eq(-1).any())
        edge = study.frame(data,day,calendar,study.Spec(1,window=1,mode="原始穿越"))
        self.assertEqual(edge.信号.notna().sum(),2)
        self.assertEqual(study.frame(data,day,calendar,study.Spec(1,window=1)).信号.notna().sum(),480)

    def test_training_only_resume(self):
        parent = LOCAL_ARTIFACTS/"validation"/"2026-12-21"/"minute_etf_basis"
        parent.mkdir(parents=True,exist_ok=True)
        days = list(pd.bdate_range("2023-01-03",periods=250).strftime("%Y-%m-%d"))
        raw = pd.DataFrame({"trade_date":days})
        sessions = [(d,{}, {}) for d in days]
        n = len(days)-120
        stats = pd.DataFrame([dict(额度累计收益率=.1,额度年化收益率=.1,额度最大回撤=.01,超额年化收益率=.01)])
        out = {"每日":pd.DataFrame(dict(额度收益率=np.repeat(.0001,n),最大占用=np.ones(n))),
               "绩效":stats,"组合":pd.DataFrame(dict(ETF份额使用率=[1.])),
               "成交":pd.DataFrame(dict(成交额=[1000.]))}
        with TemporaryDirectory(dir=parent) as folder, patch.object(study.wb,"prepare",
                return_value=(raw,((None,{},None),sessions),"test")) as prepare, patch.multiple(
                study.wb.dividends,FIRST="2020-01-01",LAST="2026-12-31",DISTRIBUTIONS=[1]), patch.object(
                study.lab,"audit"), patch.object(study,"frame"),patch.object(study,"simulate",return_value=out) as sim, patch("builtins.print"):
            root = Path(folder)
            study.run(root)
            prepare.assert_called_once_with(root,"训练","IC")
            count = sim.call_count
            self.assertGreater(count,len(list(study.coarse())))
            study.run(root)
            self.assertEqual(sim.call_count,count)
            brief = study.lab.load(root/"workbuddy/reports/IC-positive-v1.summary.json")
            self.assertEqual(len(brief["前推"]),3)
            self.assertTrue(all("日收益" not in row for row in brief["结果"]))
