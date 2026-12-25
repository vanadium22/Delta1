"""Only synthetic returns here. The reader must not execute or optimize a package."""
from hashlib import sha256
from io import BytesIO
import json
from unittest import TestCase
from zipfile import ZipFile

import pandas as pd

from ..lab import play, results as lib
from .. import test_validation


class HumanPackage(TestCase):
    setUp = test_validation.Audit.setUp

    def sample(self):
        return pd.DataFrame(dict(日期=["2023-05-22","2024-10-30","2025-10-17","2026-05-14"],
            额度收益率=[.001,-.001,.002,-.002],理论贴水收益率=[.0001]*4,
            手续费=[1.]*4,最大占用=[50.]*4,额度本金=[100.]*4))

    def build(self,*,corrupt=False,duplicate=False,unsafe=False):
        daily = self.sample()
        dev = ["2023-05-22","2024-10-29"]
        stats = lib.split_metrics(daily,lib.api.wb.SPANS,dev)
        source = b"raise RuntimeError('Do not execute package content')"
        code = sha256(source).hexdigest()
        rid = "20261225_093000_1234567890"
        inner = BytesIO()
        with ZipFile(inner,"w") as z:
            z.writestr("每日.parquet",daily.to_parquet(index=False))
        files = {rid+".zip":inner.getvalue(),"IH.parquet":b"test",code+".txt":source}
        row = dict(record=rid,p="IH",n="example",m="窗口日内",t="fixed",sha=code,params={},
                   devwin=True,dev=dev,first=dev[0],last="2026-05-14",name="示例",stats=stats)
        checks = {n:sha256(v).hexdigest() for n,v in files.items()}
        if corrupt:
            files["IH.parquet"] = b"corrupted"
        if unsafe:
            files["../outside"] = b"forbidden"
        path = self.root/"example.zip"
        with ZipFile(path,"w") as z:
            z.writestr("index.json",json.dumps(dict(format=lib.FORMAT,spans=lib.api.wb.SPANS,
                         checks=checks,rows=[row,row] if duplicate else [row])))
            for name,data in files.items():
                z.writestr(name,data)
        return path

    def test_splits(self):
        d = self.sample()
        dev = ["2023-05-22","2024-10-29"]
        x = lib.split_metrics(d,lib.api.wb.SPANS,dev)
        self.assertEqual([x[k]["days"] for k in lib.PERIODS],[1,1,1,1,3,4])
        self.assertAlmostEqual(x["全期"]["benchmark"],(1+.0004)**63-1)
        self.assertAlmostEqual(x["开发后"]["annual"],(.999*1.002*.998)**84-1)
        self.assertAlmostEqual(x["留出"]["drawdown"],.002)
        d.loc[3,"理论贴水收益率"] = None
        self.assertIsNone(lib.split_metrics(d,lib.api.wb.SPANS,dev)["留出"]["excess"])
        with self.assertRaises(ValueError):
            lib.split_metrics(d.iloc[::-1],lib.api.wb.SPANS,dev)

    def test_import(self):
        src = self.build()
        p = lib.install(self.root,src,lambda _:None)
        self.assertEqual(p.path,lib.install(self.root,src,lambda _:None).path)
        self.assertEqual(len(list(lib.directory(self.root).glob("*.zip"))),1)
        self.assertEqual(list(lib.api.records(self.root)),[])
        rows,data,source = p.group(p.rows[0]["record"])
        self.assertIn("IH",rows)
        self.assertIn("RuntimeError",source)
        pd.testing.assert_frame_equal(data["IH","窗口日内"][1],self.sample())
        self.assertFalse((lib.api.folder(self.root)/"human").exists())

    def test_damage(self):
        for arg in ("duplicate","unsafe","corrupt"):
            with self.assertRaises(ValueError):
                lib.install(self.root,self.build(**{arg:True}),lambda _:None)
            self.assertEqual(list(lib.directory(self.root).iterdir()),[])
            self.assertFalse((self.root/"outside").exists())

    def test_local_only(self):
        spec = play.spec_for("starter","fixed")
        row = dict(n="starter",t="fixed",sha=spec.sha,params=spec.values({}))
        self.assertEqual(lib.local_spec(row).sha,spec.sha)
        for update in (dict(sha="0"*64),dict(params={}),dict(n="../starter")):
            with self.assertRaises(ValueError):
                lib.local_spec(row|update)
