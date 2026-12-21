"""Bounded positive IC study, isolated from the production library and later samples."""
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .. import workbuddy as wb
from ..app_settings import Settings, DEFAULT_OUTPUT, output_directory, local_path
from ..signals import normalize_intents
from ..strategy import restrictions
from ..trading.simulate import simulate
from . import experiment as lab


GRID = dict(window=(5,10,15,20,30,45,60,90,120), entry=(1,5,10,15,20,25,30,40),
            exit=(40,50,60,70,80,90,95), confirm=(1,3,5,10,15), size=(.25,.5,1.))


@dataclass(frozen=True)
class Spec:
    family: int
    window: int = 45
    entry: int = 20
    exit: int = 90
    confirm: int = 1
    size: float = 1.
    mode: str = "成交确认"


def coarse():
    yield Spec(0)
    for mode in ("原始穿越","持续条件","成交确认"):
        yield Spec(1,mode=mode)
    for family in range(2,8):
        yield Spec(family)
    for w in GRID["window"]:
        if w != 45:
            yield Spec(1,window=w)


def variants(best):
    for name, values in GRID.items():
        for v in values:
            candidate = replace(best,**{name:v})
            if candidate.entry < candidate.exit and candidate != best:
                yield candidate


def frame(raw, first, calendar, spec):
    """Quantiles pool completed days only. Same-day confirmations reset by session."""
    blocks = []
    slots = ("00","01","02","03") if spec.family==7 else ("00",)
    for slot in slots:
        bars = raw.loc[raw.slot.eq(slot)].sort_values("minute_end").reset_index(drop=True)
        if not bars.groupby("trade_date").size().eq(240).all():
            raise ValueError("分钟不完整")
        days = bars.trade_date.unique()
        annual = bars.index_annualized_pct.to_numpy(dtype=float,na_value=np.nan).reshape(-1,240)
        points = bars.index_basis_points.to_numpy(dtype=float,na_value=np.nan).reshape(-1,240)
        expiry = bars.expiry.to_numpy()[::240]
        tenor = bars.remaining_days.to_numpy()[::240]
        targets = np.full_like(annual,np.nan)
        for i,day in enumerate(days):
            if day < first or i < spec.window:
                continue
            if spec.family==0:
                targets[i] = 1.
                continue
            history = np.arange(i-spec.window,i)
            if spec.family==4:
                group = np.digitize(tenor,[5,10,20])
                history = history[group[history]==group[i]]
            sample = annual[history]
            sample = sample[np.isfinite(sample)]
            if not len(sample):
                continue
            low, high, deep = np.percentile(sample,[spec.entry,spec.exit,spec.entry/2])
            v = annual[i]
            enter = v <= low
            if spec.family==2:
                short = annual[max(0,i-min(10,max(2,spec.window//3))):i]
                enter &= v <= np.nanpercentile(short,spec.entry)
            elif spec.family==3:
                enter &= points[i] <= np.nanpercentile(points[history],spec.entry)
            elif spec.family==6:
                enter &= np.r_[False, v[1:]>=v[:-1]]
            elif spec.family==7 and restrictions(calendar,day,expiry[i],wb.POLICY)[1]:
                enter[:] = False
            if spec.confirm>1:
                enter = pd.Series(enter).rolling(spec.confirm).sum().eq(spec.confirm).to_numpy()
            level = np.where(v<=deep,spec.size,spec.size/2) if spec.family==5 else spec.size
            targets[i] = np.where(v>=high,0.,np.where(enter,level,np.nan))
            targets[i,~np.isfinite(v)] = np.nan
        blocks.append((bars,targets))
    bars, levels = blocks[0]
    code = np.full(levels.shape,"IC00",dtype=object)
    if spec.family==7:
        # Choose the deepest eligible discount, close on unanimous valid exit.
        candidates = np.stack([v for _,v in blocks])
        quotes = np.stack([b.index_annualized_pct.to_numpy(dtype=float,na_value=np.nan).reshape(levels.shape)
                           for b,_ in blocks])
        pick = np.argmin(np.where(candidates>0,quotes,np.inf),axis=0)
        code = np.array(["IC"+s for s in slots])[pick]
        leave = ((candidates==0) | ~np.isfinite(quotes)).all(axis=0) & (candidates==0).any(axis=0)
        levels = np.where((candidates>0).any(axis=0),spec.size,np.where(leave,0.,np.nan))
    if spec.mode=="原始穿越":
        levels[:,1:] = np.where(levels[:,1:]==levels[:,:-1],np.nan,levels[:,1:])
    data = pd.DataFrame(dict(日期=bars.trade_date,时间=bars.minute_end.dt.strftime("%H:%M"),
                             期货=code.ravel(),ETF="510500",信号=np.sign(levels.ravel()),目标仓位=levels.ravel()))
    data = normalize_intents(data.loc[data.日期.ge(first)])
    data.attrs["触发模式"] = spec.mode
    return data


def score(values):
    nav = np.cumprod(1+np.asarray(values))
    drawdown = float((1-nav/np.maximum.accumulate(np.maximum(nav,1))).max())
    return float(nav[-1]-1)-drawdown


def run(root):
    path = local_path(root/"workbuddy"/"reports"/"IC-positive-v1.json")
    path.parent.mkdir(parents=True,exist_ok=True)
    if wb.record(root).exists() and "验证名单" in lab.load(wb.record(root)):
        raise ValueError("已有锁定名单，不能追加训练")
    a,b = wb.SPANS["训练"]
    if not wb.dividends.DISTRIBUTIONS or not wb.dividends.FIRST<=a<=b<=wb.dividends.LAST:
        raise ValueError("分红覆盖不足")
    raw,(history,sessions),digest = wb.prepare(root,"训练","IC")
    days = sorted(raw.trade_date.unique())
    if len(days)<240:
        raise ValueError("不足120日预热和120日研究")
    start = max(a,days[120])
    sessions = tuple(s for s in sessions if s[0]>=start)
    cut = int(len(sessions)*.6)
    sources = [Path(__file__),Path(wb.__file__),*(Path(wb.__file__).parent/k for k in (
        "opportunity.py","liquidity.py","execution.py","backtest.py","strategy.py","benchmark.py","trading/simulate.py","trading/portfolio.py"))]
    signature = [digest,wb.dividends.VERSION,start,b,sha256(b"".join(p.read_bytes() for p in sources)).hexdigest(),
                 asdict(wb.CFG),asdict(wb.POLICY)]
    state = lab.load(path) if path.exists() else dict(signature=signature,rows={})
    if signature!=state["signature"]:
        raise ValueError("快照已变化，保留原报告并停止")
    rows = state["rows"]
    policy = replace(wb.POLICY,follow="完全跟随",opportunity_minutes=10)
    def evaluate(spec,kind="常规"):
        key = json.dumps([asdict(spec),kind],ensure_ascii=False,sort_keys=True)
        if key not in rows:
            cfg = wb.CFG
            if kind=="压力":
                cfg = lab.stress_settings(cfg)
            elif kind=="理想":
                cfg = replace(cfg,instant=True,guaranteed=True,unlimited=True,etf_fee=0,open_fee=0,
                              close_fee=0,today_fee=0,etf_slip=0,future_slip=0)
            data = frame(raw,start,history[1],spec)
            out = simulate(root,data,b,policy,cfg,prepared=(history,sessions))
            lab.audit(out)
            d = out["每日"]
            returns = d.额度收益率.tolist()
            m = out["绩效"].iloc[0]
            rows[key] = dict(参数=asdict(spec),情景=kind,日收益=returns,开发评分=score(returns[:cut]),
                             开发占用日=int((d.最大占用.iloc[:cut]>0).sum()),累计=float(m.额度累计收益率),年化=float(m.额度年化收益率),
                             回撤=float(m.额度最大回撤),使用率=float(out["组合"].ETF份额使用率.mean()),
                             成交笔数=len(out["成交"]),换手=float(out["成交"].成交额.sum()/policy.initial_cash),
                             远月超额=float(m.超额年化收益率))
            lab.save(path,state)
            print(f"已完成 {len(rows)} 项 · S{spec.family} {kind}",flush=True)
        return rows[key]

    pool = list(coarse())
    for spec in pool:
        evaluate(spec)
    eligible = [v for v in pool if v.family and v.mode=="成交确认" and evaluate(v)["开发占用日"]]
    if not eligible:
        raise ValueError("开发段没有产生持仓，请核查行情、预热和执行限制")
    leader = max(eligible,key=lambda v:evaluate(v)["开发评分"])
    pool = list(dict.fromkeys(pool+list(variants(leader))))
    for spec in pool:
        evaluate(spec)
    folds = []
    edges = np.linspace(cut,len(sessions),4,dtype=int)
    for left,right in zip(edges,edges[1:]):
        winner = max(pool,key=lambda v:score(evaluate(v)["日收益"][:left]))
        def gain(spec):
            return float(np.prod(1+np.array(evaluate(spec)["日收益"][left:right]))-1)
        folds.append(dict(起始=sessions[left][0],结束=sessions[right-1][0],参数=asdict(winner),
                          收益=gain(winner),相对持有=gain(winner)-gain(Spec(0))))
    finalists = sorted(pool,key=lambda v:evaluate(v)["开发评分"],reverse=True)[:3]
    for spec in dict.fromkeys([Spec(0),*pool[1:4],*finalists]):
        for kind in ("理想","压力"):
            evaluate(spec,kind)
    brief = dict(训练=[start,b],开发截止=sessions[cut-1][0],前推=folds,
                 结果=[{k:v for k,v in m.items() if k!="日收益"} for m in rows.values()])
    summary = local_path(path.with_suffix(".summary.json"))
    lab.save(summary,brief)
    print("训练完成",len(rows),"项。汇总",summary)


if __name__=="__main__":
    root = output_directory(Settings().data.get("output_directory") or str(DEFAULT_OUTPUT))
    with wb._writer_lock(local_path(lab.folder(root)/"workbuddy")):
        run(root)
