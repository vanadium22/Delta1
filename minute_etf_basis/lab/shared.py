"""Read-only historical portfolio metrics and turnover report formatting."""
from math import sqrt
import pandas as pd
from ..backtest import annualized
from . import evolution


def combine(first,second):
    # Both strategies trade the same 00 contract. One shared book, flat on conflict.
    first,second = first.reset_index(drop=True),second.reset_index(drop=True)
    if not first[["日期","时间","期货"]].equals(second[["日期","时间","期货"]]):
        raise ValueError("双向分钟不一致")
    a,b = [s.目标仓位.ffill().fillna(0.) for s in (first,second)]
    active = a.gt(0) ^ b.gt(0)
    target = (a+b).where(active,0.)
    signed = (first.信号.ffill().fillna(0.)+second.信号.ffill().fillna(0.)).where(active,0.)
    trigger = first.信号.notna() | second.信号.notna()
    return first.drop(columns="原因",errors="ignore").assign(信号=signed.where(trigger),目标仓位=target.where(trigger))


def aggregate(parts,total):
    base = parts[0][1]
    if any(not d.index.equals(base.index) or d.isna().any().any() for _,d in parts):
        raise ValueError("组合日历或数据不完整")
    d = sum(d for _,d in parts)
    r = d.净损益/total
    nav = (1+r).cumprod()
    if nav.min()<=0:
        raise ValueError("组合净值非正")
    usage = d.占用/total
    traded = d.成交额>0
    active = usage[usage>0]
    vol = r.std()
    m = dict(交易日=len(d),日期=list(d.index),净值=nav.tolist(),收益=float(nav.iloc[-1]-1),
             年化收益=annualized(float(nav.iloc[-1]-1),len(d)),回撤=float((1-nav/nav.cummax().clip(lower=1)).max()),
             夏普=float(r.mean()/vol*sqrt(252)) if vol>1e-12 else None,
             年化双腿成交额倍数=float(d.成交额.sum()/total*252/len(d)),
             成交日=int(traded.sum()),费用率=float((d.手续费+d.印花税).sum()/total),
             滑点率=float(d.滑点成本.sum()/total),净损益=float(d.净损益.sum()),
             份额使用序列=usage.tolist(),平均份额使用率=float(usage.mean()),最高份额使用率=float(usage.max()),
             份额使用日占比=len(active)/len(d),使用日平均份额率=float(active.mean()) if len(active) else None,
             净损益贡献率={p:float(x.净损益.sum()/total) for p,x in parts},
             **evolution.stress(d.净损益,d.成交额,total),**evolution.periods(d.index,r))
    return m


def caption(weights):
    return "、".join(f"{p} #{s['编号']}"+(f"/#{s['反向编号']}" if "反向编号" in s else "")+
                    f" {s['比例']}%" for p,s in weights.items())


def sections(rounds, candidates):
    from .performance import pct
    lines = ["","## 共享底仓回放","",
             "总额度先按比例分配，各品种重新撮合并独立复算，逐日合并净损益。闲置额度不跨品种挪用。"
             "同品种相反意图同时有效时目标归零。比例和成员经过训练期选择，结果仅作样本内研究。"]
    if not rounds:
        lines = []
    for n,r in enumerate(rounds,1):
        m = r.get("组合绩效")
        if not m:
            lines.append(f"- 第 {n} 轮未生成组合，{r.get('组合异常','旧记录')}。")
            continue
        lines.append(f"- 第 {n} 轮 {caption(r['组合'])}。年化 {pct(m['年化收益'])}，回撤 {pct(m['回撤'])}，"
                     f"夏普 {round(m['夏普'],3) if m['夏普'] is not None else '—'}，日均份额使用 {pct(m['平均份额使用率'])}，"
                     f"年化双腿成交 {m['年化双腿成交额倍数']:.2f} 倍，增加半基点后年化 {pct(m['半基点年化'])}。")
        lines.append("  区间净损益占总额度 "+"、".join(k+" "+pct(v) for k,v in m["净损益贡献率"].items()))
        lines.append("  分年累计 "+"、".join(k+" "+pct(v) for k,v in m["年度累计"].items()))
    if not candidates:
        return lines
    unique = sorted((t for t in candidates if evolution.usable(t)),key=evolution.low_score,reverse=True)
    lines.extend(["","## 低换手与继承检验","",
                  "低换手评分领先编号（有成交，含待优化） "+"、".join(f"#{t['编号']}" for t in unique[:3])+"。",
                  "低换手评分为年化减回撤再减年化双腿成交倍数乘 0.00005，原排名不变。"
                  "压力列按实际每日成交额增加成本后复合，保持成交不变。首尾季度可能不完整。","",
                  "|编号|继承来源|同方向对照|年化变化|年换手变化|年换手|半基点年化|一基点年化|最差季|同信号|同成交|",
                  "|---|---|---|---|---|---|---|---|---|---|---|"])
    for t in candidates:
        m = t["训练"]
        change = t.get("改变量",{})
        turnover = change.get("年化双腿成交额倍数")
        lines.append(f"|{t['编号']}|{t.get('继承') or '—'}|{t.get('对照编号','—')}|{pct(change.get('年化收益'))}|"
                     f"{round(turnover,2) if turnover is not None else '—'}|{m['年化双腿成交额倍数']:.2f}|"
                     f"{pct(m.get('半基点年化'))}|{pct(m.get('一基点年化'))}|"
                     f"{pct(min(m.get('季度累计',{}).values(),default=None))}|{t.get('同信号','—')}|{t.get('同成交','—')}|")
    for t in unique[:3]:
        for key in ("年度累计","季度累计"):
            results = t["训练"].get(key,{})
            if results:
                lines.append(f"\n- #{t['编号']} {key} "+"、".join(k+" "+pct(v) for k,v in results.items()))
    return lines
