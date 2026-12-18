"""Causal training diagnostics. All return series use the original daily quota NAV."""
import numpy as np

LABELS = {-2:"深贴水", -1:"较深贴水", 0:"浅贴水", 1:"近平", 2:"升水", 9:"未知"}


def classes(raw, product):
    front = raw.loc[raw.series.eq(product+"00")]
    daily = front.index_annualized_pct.where(front.remaining_days.gt(2)).groupby(front.trade_date).median()
    previous = daily.shift()
    if "anchor_date" in front:
        anchor = front.groupby("trade_date").anchor_date.first()
        previous = previous.where(anchor.eq(daily.index.to_series().shift()))
    prev = previous.to_numpy(dtype=float, na_value=np.nan)
    codes = np.select([~np.isfinite(prev), prev<=-15, prev<=-8, prev<=-3, prev<3],
                      [9,-2,-1,0,1], default=2)
    return dict(zip(daily.index, codes.tolist()))


def returns(m):
    nav = np.r_[1., m["净值"]]
    if len(nav)!=len(m["日期"])+1 or not np.all(np.isfinite(nav) & (nav>0)):
        return None
    return nav[1:]/nav[:-1]-1


def stats(r):
    nav = np.r_[1., (1+r).cumprod()]
    dd = 1-nav/np.maximum.accumulate(nav)
    return dict(天=len(r),累计=round(float(nav[-1]-1),7),年化=round(float(nav[-1]**(252/len(r))-1),7),
                回撤=round(float(dd.max()),7),
                夏普=round(float(r.mean()/r.std(ddof=1)*np.sqrt(252)),3) if r.std(ddof=1)>1e-12 else None)


def windows(n):
    return range(252,n-59,60)


def evaluate(m, codes, base=None):
    r = returns(m)
    if r is None:
        return {"不足":"净值不可用"}
    b = returns(base) if base and base["日期"]==m["日期"] else None
    usage = m.get("份额使用序列",[])
    labels = np.array([codes.get(d,9) for d in m["日期"]])
    recent, groups, forward = {}, {}, []
    for n in (60,120,252):
        if len(r)>=n:
            v = recent[str(n)] = stats(r[-n:])
            if len(usage)==len(r):
                v["利用率"] = round(float(np.mean(usage[-n:])),4)
            curve = m.get("基准净值") or []
            if len(curve)==len(r):
                from ..backtest import annualized
                # The benchmark adds simple interest, so reset by subtraction at the window start.
                value = annualized(curve[-1]-(curve[-n-1] if len(curve)>n else 1.),n)
                if value is not None:
                    v["理论贴水年化"] = round(value,7)
                    v["超额年化"] = round(v["年化"]-value,7)
            if b is not None:
                v["超B1年化差"] = round(v["年化"]-stats(b[-n:])["年化"],7)
    for key,name in LABELS.items():
        mask = labels==key
        if mask.any():
            v = groups[name] = dict(天=int(mask.sum()),日均bp=round(float(r[mask].mean()*1e4),3))
            if b is not None:
                v["超B1日均bp"] = round(float((r-b)[mask].mean()*1e4),3)
    for i in windows(len(r)):
        test = stats(r[i:i+60])
        test["前252年化"] = stats(r[i-252:i])["年化"]
        if b is not None:
            test["超B1累计差"] = round(test["累计"]-stats(b[i:i+60])["累计"],7)
        forward.append(test)
    return dict(近期=recent,环境=groups,前推=forward,完整窗=len(forward),
                正收益窗=sum(v["累计"]>0 for v in forward),
                胜B1窗=sum(v["超B1累计差"]>0 for v in forward) if b is not None else None)


def walk(rows):
    """Select only between predefined controls, never between hindsight-generated scripts."""
    products = {}
    for t in rows:
        if "训练" not in t:
            continue
        code = t.get("基准")
        if t.get("规则",{}).get("factor")=="初步信号00" and t.get("方向值")==1:
            code = "B5"
        if code in ("B1","B2","B3","B4","B5"):
            products.setdefault(t["品种"],{}).setdefault(code,t["训练"])
    result = {}
    for p,pool in products.items():
        if "B1" not in pool:
            continue
        dates = pool["B1"]["日期"]
        series = {k:returns(m) for k,m in pool.items() if m["日期"]==dates}
        if len(series)!=5 or any(v is None for v in series.values()):
            result[p] = {"不足":"五条对照缺失或日期净值不可比"}
            continue
        tests = []
        for i in windows(len(dates)):
            fit = {k:stats(v[i-252:i]) for k,v in series.items()}
            pick = max(sorted(fit),key=lambda k:fit[k]["累计"]-fit[k]["回撤"])
            test = stats(series[pick][i:i+60])
            tests.append(dict(起始日序=i+1,选择=pick,前252年化=fit[pick]["年化"],**test,
                              超B1累计差=round(test["累计"]-stats(series["B1"][i:i+60])["累计"],7)))
        result[p] = dict(完整窗=len(tests),尾段天=max(0,len(dates)-252-60*len(tests)),明细=tests)
    return result


def compact(t):
    d = t.get("稳定性",{})
    result = {k:v for k,v in d.items() if k!="前推"}
    if d.get("前推"):
        result["最差窗累计"] = min(v["累计"] for v in d["前推"])
    return result


def describe(t):
    d = compact(t)
    if not d:
        return []
    recent = "，".join(f"{n}日 年化{v['年化']:.2%} 回撤{v['回撤']:.2%}" for n,v in d.get("近期",{}).items())
    groups = "，".join(f"{k}{v['天']}日 {v['日均bp']:+.2f}" for k,v in d.get("环境",{}).items())
    return [recent or "近期窗口不足或净值不可用", "按昨日环境分组，日均收益 bp　"+groups,
            f"训练内前推 {d.get('完整窗',0)} 窗，盈利 {d.get('正收益窗',0)} 窗，超过 B1 {d.get('胜B1窗') if d.get('胜B1窗') is not None else '—'} 窗"]


def sections(rows, top):
    lines = ["","## 训练内滚动前推与近期表现","",
             "固定 B1–B5 仅按此前252日累计减回撤择优，锁定后60日。沿用各自历史持仓，不拼接换仓净值。候选规则可能已看过训练全段，仅作稳定性诊断。"]
    for p,w in walk(rows).items():
        lines.append(f"- {p} "+w.get("不足",f"完整窗 {w.get('完整窗')}，尾段 {w.get('尾段天')} 日不参与前推"))
        for v in w.get("明细",[]):
            lines.append(f"  - 第{v['起始日序']}日起 {v['选择']}，前252日年化 {v['前252年化']:.2%}，后60日年化 {v['年化']:.2%}，回撤 {v['回撤']:.2%}，累计较B1 {v['超B1累计差']:+.2%}")
    for t in top:
        if t.get("稳定性"):
            lines.append(f"- #{t['编号']} "+ "。".join(describe(t)))
    return lines
