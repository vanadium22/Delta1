"""Verify the two independent strategy paths without running an optimizer."""
from dataclasses import replace
import json
from unittest import TestCase
import pandas as pd

from . import test_studio
from .. import dividends
from ..lab import environment_ui, manual, migration, pair_ui, studio as api


class Migration(TestCase):
    setUp = test_studio.Studio.setUp
    setup_data = test_studio.Studio.setup_data

    def test_recipes(self):
        names = migration.recipes()
        self.assertEqual(len(names),28)
        self.assertNotIn("directions.py",names)
        self.assertEqual(set(pair_ui.catalog("portfolio").values()),{api.SOURCES/n for n in names})
        for name in names:
            with self.subTest(name=name):
                old = manual.inspect(manual.source_file(api.SOURCES/name))
                new = migration.convert(name)
                self.assertEqual(old.meta["products"],new.meta["products"])
                self.assertEqual(old.meta["warmup"],new.meta["warmup"])
                self.assertEqual(old.params,{k.split("_",1)[1]:v for k,v in new.params.items()})
                self.assertEqual(old.sha,new.meta["original"])
                signal,trading = migration.files(name).values()
                self.assertNotIn("Target(",manual.source_file(signal))
                self.assertIn("Target(",manual.source_file(trading))
                self.assertTrue(new.build({}).renew_each_bar)

    def test_execution_equivalence(self):
        data,ideal = self.setup_data()
        p,cfg,intraday = api.carry3.environment("窗口日内")
        p = replace(p,initial_shares=6000000,volume_days=2)
        window = api.sample(self.root,"IF",p,5,False),(p,cfg,intraday)
        for name in migration.recipes():
            if name.startswith("basisalpha_") or name=="confirm_carry_v1.py":
                continue
            old = manual.inspect(manual.source_file(api.SOURCES/name))
            new = migration.convert(name)
            # Retain genuine parameter declarations and provide 90 days of synthetic warmup.
            for sample,env in [(data,ideal),window]:
                from copy import copy
                import numpy as np
                m = copy(sample.market)
                m.offset = {d:i+85*240 for d,i in m.offset.items()}
                for field in m.fields:
                    a = getattr(m,field)
                    setattr(m,field,np.concatenate([np.tile(a[:240],(85,1)),a]))
                m.days = [str(j) for j in range(85)]+list(m.days)
                m.codes = [m.codes[0]]*85+list(m.codes)
                m.allowed = np.vstack([np.tile(m.allowed[0],(85,1)),m.allowed])
                from functools import lru_cache
                m.lines = lru_cache(maxsize=36)(m._lines)
                sample = replace(sample,market=m)
                for params in ([{},{"family":6},{"family":5},{"family":7}] if name=="carry.py" else [{}]):
                    with self.subTest(name=name,ideal=env[1].instant,params=params):
                        a = api.execute(self.root,old,params,sample,env)
                        b = api.execute(self.root,new,{"signal_"+k:v for k,v in params.items()},sample,env)
                        for k in "策略判断 初步信号 订单 指令 成交 组合 每日 持仓 绩效".split():
                            pd.testing.assert_frame_equal(a[k],b[k],check_exact=True)

    def test_custom_snapshot(self):
        self.setup_data()
        template = test_studio.spec("template")
        base = api.carry3.environment("窗口日内")
        env = environment_ui.configure(base,dict(initial_cash="5000",volume_days="2",etf_fee="0.6",
            etf_limit="35",open_minutes="7",ignore_opportunity=False))
        self.assertEqual(env[0].initial_cash,50000000)
        self.assertEqual(env[1].etf_limit,.35)
        self.assertEqual(env[1].etf_fee,.00006)
        with self.assertRaises(ValueError):
            environment_ui.configure(base,dict(volume_days="0"))
        path = self.root/"etf_dividends.json"
        path.write_text(json.dumps(dict(first="2026-12-01",last="2026-12-31",
            events=[["2026-12-11","2026-12-10","510300",.05]])),encoding="utf8")
        folder,(out,_) = manual.run(self.root,template,dict(days=5),"IF",environment_ui.CUSTOM,
            "全部历史","","",lambda _:None,environment=env)
        self.assertEqual(api.load(folder/"manifest.json")["dividends"],dividends.for_root(self.root).VERSION)
        self.assertEqual(api.load(folder/"execution.json")["policy"]["volume_days"],2)
        archived,(curves,fills) = api.restore(folder)
        self.assertTrue(curves)
        self.assertIn("ETF年化基差%",fills)
        self.assertIn("指数基差点",archived["成交"])
        self.assertTrue(all("etf_basis_points" in v for v in curves.values()))
        path.write_text("{}",encoding="utf8")
        with self.assertRaises((KeyError,ValueError)):
            dividends.for_root(self.root)
