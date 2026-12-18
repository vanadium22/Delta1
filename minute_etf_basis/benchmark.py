"""Ex-post index discount comparator. Never an input to signals, execution or ranking."""
from datetime import date
from functools import lru_cache
from hashlib import sha256
from itertools import groupby
import json
from threading import RLock

import numpy as np
import pandas as pd

from .app_settings import _atomic_bytes, local_path, output_directory
from . import research
from .utilization import usage_stats

COLUMNS = ["trade_date","anchor_date","slot","minute_end","remaining_days","index_annualized_pct"]
FIELDS = ("基准累计收益率","基准年化收益率","超额年化收益率","贴水捕获率","单位仓位捕获率","基准三档日","基准缺失日")
LOCK = RLock()


def daily(frame):
    """Average minutes within each slot first. Only expiry permits dropping 00."""
    data = frame.copy()
    data["rate"] = data.index_annualized_pct.replace([np.inf,-np.inf],np.nan)
    grouped = data.groupby(["trade_date","slot"])
    means = grouped.rate.mean().unstack().reindex(columns=["00","01","02","03"])
    counts = grouped.rate.count().unstack().reindex(columns=means.columns).fillna(0)
    front = data.loc[data.slot.eq("00")]
    expiry = front.remaining_days.eq(0).groupby(front.trade_date).all().reindex(means.index,fill_value=False)
    anchors = data.groupby("trade_date").anchor_date
    prior = anchors.first()
    gaps = (pd.to_datetime(means.index.to_series())-pd.to_datetime(prior)).dt.days
    valid = (anchors.nunique()==1) & gaps.gt(0) & means.iloc[:,1:].notna().all(axis=1) & (expiry | means["00"].notna())
    means.loc[expiry,"00"] = np.nan
    rates = -means.mean(axis=1)/100
    partial = counts.iloc[:,1:].ne(240).any(axis=1) | (~expiry & counts["00"].ne(240))
    result = {}
    for d in means.index:
        if not valid[d]:
            result[d] = [None,"缺档或日期异常"]
        else:
            label = "到期三档" if expiry[d] else "四档"
            result[d] = [float(rates[d]*gaps[d]/365), label+("·分钟不全" if partial[d] else "")]
    return result


def stamp(path):
    info = path.stat()
    return [info.st_mtime_ns,info.st_size,info.st_ino]


@lru_cache(128)
def month(root,product,days,version):
    path = local_path(root/".minute_etf_basis"/"benchmark-v1"/product/(days[0][:7]+".json"))
    try:
        cache = json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
    except (ValueError,UnicodeError):
        cache = {}
    needed = [d for d in days if cache.get(d,{}).get("source")!=list(version)]
    if needed:
        raw = research.read_minutes(root,product,needed[0],needed[-1],columns=COLUMNS)
        if tuple(stamp(research._path(root,product,days[0][:7])))!=version:
            raise ValueError("计算基准期间行情发生变化，请重新回测")
        hashes = pd.util.hash_pandas_object(raw,index=False)
        changed = []
        for d,idx in raw.groupby("trade_date").indices.items():
            if d not in needed:
                continue
            digest = sha256(hashes.to_numpy()[idx].tobytes()).hexdigest()
            if cache.get(d,{}).get("hash")!=digest:
                cache[d] = dict(hash=digest)
                changed.append(d)
            cache[d]["source"] = list(version)
        if changed:
            for d,item in daily(raw.loc[raw.trade_date.isin(changed)]).items():
                cache[d]["value"] = item
        _atomic_bytes(path,json.dumps(cache,ensure_ascii=False,allow_nan=False).encode())
    return tuple(cache.get(d,{}).get("value",[None,"无行情"]) for d in days)


def series(root,product,dates):
    root = output_directory(root)
    if product not in research.PRODUCTS:
        raise ValueError("基准品种无效")
    items = []
    with LOCK:
        for key,group in groupby(dates,lambda d:date.fromisoformat(d).isoformat()[:7]):
            days = tuple(group)
            path = research._path(root,product,key)
            if not path.is_file():
                items.extend([[None,"无行情"]]*len(days))
            else:
                items.extend(month(root,product,days,tuple(stamp(path))))
    return items


def compare(items,annual,usage):
    from .backtest import annualized
    missing = sum(v is None for v,_ in items)
    result = dict(基准三档日=sum(label.startswith("到期三档") for _,label in items),基准缺失日=missing,
                  基准分钟不足日=sum("分钟不全" in label for _,label in items))
    if missing or not items:
        return result
    nav = 1+np.cumsum([v for v,_ in items])
    total = float(nav[-1]-1)
    base = annualized(total,len(items)) if nav.min()>0 else None
    actual = float(annual) if annual is not None and np.isfinite(annual) else None
    diff = actual-base if actual is not None and base is not None else None
    capture = actual/base if diff is not None and base>1e-12 else None
    result.update(基准净值=nav.tolist(),基准累计收益率=total,基准年化收益率=base,超额年化收益率=diff,
                  贴水捕获率=capture,单位仓位捕获率=capture/usage if capture is not None and usage and usage>0 else None)
    return result


def enrich(root,product,m):
    if "基准缺失日" not in m and m.get("日期"):
        m.update(compare(series(root,product,m["日期"]),m.get("年化收益"),m.get("平均份额使用率")))


def attach(root,product,out):
    d = out["每日"]
    stats = out["绩效"]
    items = series(root,product,d.日期)
    usage = usage_stats(out.get("组合",{})).get("平均份额使用率")
    m = compare(items,stats.额度年化收益率.iloc[0],usage)
    d["理论贴水收益率"],d["基准档位"] = zip(*items)
    if "基准净值" in m:
        d["基准净值"] = m.pop("基准净值")
    for key,value in m.items():
        stats[key] = value
    return out


def metrics(out):
    row = out["绩效"].iloc[0]
    m = {k:None if pd.isna(row[k]) else float(row[k]) for k in (*FIELDS,"基准分钟不足日") if k in row}
    if "基准净值" in out["每日"]:
        m["基准净值"] = out["每日"].基准净值.tolist()
    return m


def describe(m):
    if not m or "基准缺失日" not in m:
        return ""
    if m["基准缺失日"]:
        return f"基准缺失 {int(m['基准缺失日'])} 日，区间不可比"
    def pct(k):
        return "—" if m.get(k) is None else f"{m[k]:.2%}"
    return (f"理论贴水年化 {pct('基准年化收益率')}，超额年化 {pct('超额年化收益率')}，"
            f"捕获率 {pct('贴水捕获率')}，单位仓位捕获率 {pct('单位仓位捕获率')}，"
            f"到期三档 {int(m.get('基准三档日',0))} 日，分钟不足 {int(m.get('基准分钟不足日',0))} 日")


def curves(m):
    """Compact local Markdown plot. Shared sampling dates and vertical scale."""
    values = m.get("净值") or []
    base = m.get("基准净值") or []
    if not values or len(values)!=len(base):
        return []
    points = np.array([[1.,*values],[1.,*base]],dtype=float)
    if not np.isfinite(points).all():
        return []
    indices = np.linspace(0,len(base),min(48,len(base)+1),dtype=int)
    levels = np.rint((points[:,indices]-points.min())*7/max(1e-12,float(np.ptp(points))))
    return [f"  - {name}　`{''.join('▁▂▃▄▅▆▇█'[int(v)] for v in path)}`"
            for name,path in zip(("策略","基准"),levels)]


def historical(root,product,spans,trial):
    """Build display-only comparison from current local prices. Never replay a locked final period."""
    result = {}
    if product not in research.PRODUCTS:
        return result
    for phase in ("训练","验证"):
        m = trial.get(phase)
        if not m or m.get("基准净值"):
            continue
        dates = m.get("日期") or []
        span = spans.get(phase)
        cutoff = spans.get("留出")
        if (not span or not dates or len(dates)!=len(m.get("净值") or [])
                or dates!=sorted(set(dates)) or not span[0]<=dates[0]<=dates[-1]<=span[1]
                or (cutoff and dates[-1]>=cutoff[0])):
            result[phase] = dict(补算说明="缺少完整日期或超出原样本边界")
            continue
        try:
            values = compare(series(root,product,dates),m.get("年化收益"),m.get("平均份额使用率"))
            result[phase] = dict(values,补算说明="按当前本地行情补算，原记录未改写")
        except (OSError,ValueError,KeyError,TypeError):
            result[phase] = dict(补算说明="本地行情缺失或无法读取，请核对目录和分区")
    return result
