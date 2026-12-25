"""Read-only human evaluation packages. No strategy code is executed on import."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

import pandas as pd

from .. import trade_review
from . import evaluation as ev, studio as api

FORMAT = "minute-etf-human-1"
PERIODS = ("开发", "训练剩余", "验证", "留出", "开发后", "全期")
MB = 1024 * 1024


def directory(root):
    return api.local_path(api.folder(root)/"packages")


def block(archive, name, limit, digest=None):
    info = archive.getinfo(name)
    if info.file_size > limit:
        raise ValueError("成果文件过大，请检查来源")
    content = archive.read(info)
    if digest and sha256(content).hexdigest() != digest:
        raise ValueError("成果校验失败，请重新复制原包")
    return content


def inside(archive, table):
    name = table + ".parquet"
    if name in archive.namelist():
        return pd.read_parquet(BytesIO(block(archive,name,128*MB)))
    columns = json.loads(block(archive,"columns.json",MB))[table]
    raw = block(archive,table+".jsonl",256*MB)
    return pd.DataFrame.from_records((json.loads(line) for line in raw.splitlines() if line),columns=columns)


def split_metrics(daily, spans, dev):
    """Compound strategy returns and annualize the additive far-month benchmark."""
    from ..backtest import annualized
    labels = daily.日期.map(lambda d:ev.phase(d,spans,dev))
    if not daily.日期.is_monotonic_increasing or not daily.日期.is_unique:
        raise ValueError("交易日有重复或顺序错误")
    result = {}
    for phase in PERIODS:
        if phase == "全期":
            d = daily
        elif phase == "开发后":
            d = daily[daily.日期 > dev[1]]
        else:
            d = daily[labels == phase]
        if d.empty:
            continue
        ret = d.额度收益率
        if ret.isna().any():
            raise ValueError("缺少额度收益")
        nav = (1+ret).cumprod()
        gain = annualized(float(nav.iloc[-1]-1),len(d)) if nav.min()>0 else None
        ref = d.理论贴水收益率
        base = annualized(float(ref.sum()),len(d)) if ref.notna().all() else None
        result[phase] = dict(first=d.日期.iloc[0],last=d.日期.iloc[-1],days=len(d),
            annual=gain,benchmark=base,excess=gain-base if None not in (gain,base) else None,
            drawdown=float((1-nav/nav.cummax().clip(lower=1)).max()),
            fees=float(d.手续费.sum()),usage=float(d.最大占用.mean()/d.额度本金.iloc[0]))
    return result


def local_spec(row):
    """Only load a known local pair with the frozen identity and original defaults."""
    from . import migration, play
    name, trader = row["n"],row["t"]
    if trader.startswith("legacy_"):
        recipe = migration.recipes().get(name+".py")
        if not recipe or "legacy_"+recipe["trading"]!=trader:
            raise ValueError("本机未找到原版组合")
        spec = migration.convert(name+".py")
    else:
        if trader not in play.TRADING or not re.fullmatch("[A-Za-z][A-Za-z0-9_]*",name):
            raise ValueError("本机未找到该组合")
        spec = play.spec_for(name,trader)
    if spec.sha!=row["sha"] or spec.values({})!=row["params"]:
        raise ValueError("本地源码或参数已变更，可在成果页查看原记录")
    return spec


class Package:
    def __init__(self,path):
        self.path = api.local_path(path)
        if self.path.stat().st_nlink != 1:
            raise ValueError("请选择本机普通成果包")
        with ZipFile(self.path) as z:
            names = z.namelist()
            if len(names)!=len(set(names)):
                raise ValueError("成果包有重复文件")
            index = json.loads(block(z,"index.json",32*MB))
            if index.get("format") != FORMAT:
                raise ValueError("不是分钟基差人工成果包")
            self.spans = index["spans"]
            self.checks = index["checks"]
            self.rows = index["rows"]
            if not self.rows or set(names) != {"index.json",*self.checks}:
                raise ValueError("目录为空或文件不齐")
            identifiers = set()
            combos = set()
            for row in self.rows:
                rid = row["record"]
                key = row["sha"],row["p"],row["m"]
                if (not re.fullmatch(r"\d{8}_\d{6}_[a-f0-9]{10}",rid) or
                        not re.fullmatch("[a-f0-9]{64}",row["sha"]) or
                        row["p"] not in ev.NAMES or row["m"] not in ev.MODES or
                        rid in identifiers or key in combos or
                        set(row["stats"])!=set(PERIODS)):
                    raise ValueError("成果编号、分段或组合不正确")
                for name in (rid+".zip",row["p"]+".parquet",row["sha"]+".txt"):
                    if name not in self.checks:
                        raise ValueError("缺少快照、行情图或源码")
                identifiers.add(rid)
                combos.add(key)
            if any(not re.fullmatch("[a-f0-9]{64}",value) for value in self.checks.values()):
                raise ValueError("缺少有效校验值")
        self.by_id = {r["record"]:r for r in self.rows}
        for r in self.rows:
            if not isinstance(r.get("devwin"),bool) or not isinstance(r.get("params"),dict):
                raise ValueError("开发标记或参数无效")
            if not all(isinstance(r.get(k),str) for k in ("name","n","t","first","last")):
                raise ValueError("缺少策略或日期")
            for phase in PERIODS:
                a = r["stats"][phase]
                if (a["days"]<=0 or a["first"]>a["last"] or
                        any(k not in a for k in ("annual","benchmark","excess","drawdown","usage","fees"))):
                    raise ValueError("分段绩效无效")
            if r["devwin"] != (r["stats"]["开发"]["excess"]>0):
                raise ValueError("开发标记不符")

    def read(self, archive, name):
        return block(archive,name,128*MB,self.checks[name])

    def verify(self,progress):
        with ZipFile(self.path) as z:
            for i,name in enumerate(self.checks):
                if i%40==0:
                    progress(f"核验成果包 {i}/{len(self.checks)}")
                self.read(z,name)

    def group(self,record):
        chosen = self.by_id[record]
        data,rows = {},{}
        with ZipFile(self.path) as z:
            source = self.read(z,chosen["sha"]+".txt").decode("utf8")
            if api.digest(source)!=chosen["sha"]:
                raise ValueError("策略版本不一致")
            for r in self.rows:
                if r["sha"] != chosen["sha"]:
                    continue
                p,m = r["p"],r["m"]
                with ZipFile(BytesIO(self.read(z,r["record"]+".zip"))) as inner:
                    daily = inside(inner,"每日")
                data[p,m] = Path(r["record"]),daily,self.spans
                rows[p] = dict(来源="冻结回放",参数=r["params"],开发=r["dev"])
        return rows,data,source

    def detail(self,record):
        row = self.by_id[record]
        with ZipFile(self.path) as z:
            with ZipFile(BytesIO(self.read(z,record+".zip"))) as inner:
                info = json.loads(block(inner,"info.json",MB))
                if any(info[k]!=row[k] for k in ("sha","record","params","p","m")):
                    raise ValueError("索引和回测快照不一致")
                out = {k:inside(inner,k) for k in json.loads(block(inner,"columns.json",MB))}
            raw = pd.read_parquet(BytesIO(self.read(z,row["p"]+".parquet")))
        review = trade_review.prepare(None,out,archived=raw)
        return out,review


def install(root, source, progress):
    """Never extract paths from the input archive or replace an existing library."""
    src = api.local_path(source)
    if not src.is_file() or src.stat().st_nlink!=1 or src.suffix.lower()!=".zip":
        raise ValueError("请选本机受信任的 ZIP 成果包")
    folder = directory(root)
    folder.mkdir(parents=True,exist_ok=True)
    progress("复制人工评价包")
    digest = sha256()
    with NamedTemporaryFile(dir=folder,delete=False,suffix=".part") as file:
        temp = Path(file.name)
    try:
        with src.open("rb") as data,temp.open("wb") as output:
            for b in iter(lambda:data.read(4*MB),b""):
                digest.update(b)
                output.write(b)
        candidate = Package(temp)
        candidate.verify(progress)
        target = api.local_path(folder/(digest.hexdigest()+".zip"))
        if target.exists():
            with target.open("rb") as stream:
                check = sha256()
                for b in iter(lambda:stream.read(4*MB),b""):
                    check.update(b)
            if check.digest()!=digest.digest():
                raise ValueError("本地同名成果包已损坏，请先移走该文件")
        else:
            temp.rename(target)
        return Package(target)
    finally:
        temp.unlink(missing_ok=True)
