"""One initial capital budget. Reserve each ETF sleeve before the first order."""
from dataclasses import replace
from math import sqrt

import pandas as pd

from .. import workbuddy as wb
from ..backtest import annualized
from ..signals import normalize_intents
from . import evolution, screen


def allocation(items, rows):
    if not isinstance(items,list) or not 2<=len(items)<=4:
        raise ValueError("组合需要 2–4 个不同品种")
    result = {}
    for item in items:
        if not isinstance(item,dict):
            raise ValueError("组合格式错误")
        key,weight = item.get("编号"),item.get("比例")
        if type(key) is not int or key not in rows or not evolution.usable(rows[key]):
            raise ValueError("组合须引用有成交的历史训练编号")
        product = rows[key]["品种"]
        if product in result or type(weight) is not int or not 1<=weight<=99:
            raise ValueError("每品种只分配一次，比例须为整数百分数")
        result[product] = dict(编号=key,比例=weight)
        other = item.get("反向编号")
        if other is not None:
            if (type(other) is not int or other not in rows or not evolution.usable(rows[other])
                    or rows[other]["品种"]!=product or screen.direction(rows[key])!=-screen.direction(rows[other])):
                raise ValueError("反向须为同品种另一方向的有效训练编号")
            result[product]["反向编号"] = other
    if sum(i["比例"] for i in result.values())!=100:
        raise ValueError("总比例须等于100%")
    return result


def automatic(rows):
    best = {}
    for t in sorted((r for r in rows.values() if evolution.usable(r) and not r.get("原因")),
                    key=evolution.low_score,reverse=True):
        best.setdefault(t["品种"],t["编号"])
    if len(best)<2:
        return {}
    return allocation([dict(编号=k,比例=100//len(best)+int(j<100%len(best)))
                       for j,k in enumerate(best.values())],rows)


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


def replay(root, state, weights, rows):
    parts = []
    total = wb.POLICY.initial_cash
    a,b = wb.SPANS["训练"]
    for product,spec in weights.items():
        raw,prepared,digest = wb.prepare(root,"训练",product,state["区间"])
        if digest!=state["摘要"].get(product+"训练"):
            raise ValueError("行情摘要不一致")
        def frame(end):
            frames = []
            for k in ("编号","反向编号"):
                if k in spec:
                    t = rows[spec[k]]
                    if "脚本" in t:
                        data = wb.formula.generate(raw,a,end,t["脚本"],product,screen.direction(t))
                    else:
                        data = wb.rules.signals(raw.loc[raw.trade_date.le(end)],product,a,end,t["规则"])
                    frames.append(data)
            return combine(*frames) if len(frames)==2 else frames[0]
        signals = frame(b)
        if not frame(a).equals(signals.loc[signals.日期.eq(a)]):
            raise ValueError("组合前缀检查失败")
        cash = total*spec["比例"]/100
        policy = replace(wb.POLICY,initial_cash=cash,order_cash=cash)
        out = wb.lab.simulate(root,normalize_intents(signals),b,policy,wb.CFG,prepared=prepared)
        wb.lab.audit(out)
        d = out["每日"].set_index("日期")
        if not d.额度本金.eq(cash).all() or not d.index.is_unique:
            raise ValueError("分配额度或日期错误")
        part = d[["净损益","手续费","印花税","滑点成本","分红损益"]].copy()
        part["占用"] = out["组合"].set_index("日期").ETF份额使用率*cash
        part["成交额"] = out["成交"].groupby("日期").成交额.sum().reindex(d.index,fill_value=0).astype(float)
        parts.append((product,part))
        del raw,prepared,out
    return aggregate(parts,total)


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


def public(m):
    fields = ("交易日","收益","年化收益","回撤","夏普","年化双腿成交额倍数","成交日","费用率","滑点率",
              "平均份额使用率","最高份额使用率","份额使用日占比","使用日平均份额率","净损益贡献率",
              "半基点年化","一基点年化","年度累计","季度累计")
    return {k:m[k] for k in fields if k in m}



def caption(weights):
    return "、".join(f"{p} #{s['编号']}"+(f"/#{s['反向编号']}" if "反向编号" in s else "")+
                    f" {s['比例']}%" for p,s in weights.items())


def sections(rounds, candidates):
    from .performance import pct
    lines = ["","## 共享底仓回放","",
             "总额度先按比例分配，各品种重新撮合并独立复算，逐日合并净损益。闲置额度不跨品种挪用。"
             "同品种相反意图同时有效时目标归零。比例和成员经过训练期选择，结果仅作样本内研究。"]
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


def publish(root,cycle):
    # A separate, read-only task keeps portfolio rows out of the strategy parent pool.
    state = wb.initial()
    state["配置"].update(品种="共享资金",方向="组合",轮次=len(cycle["轮报"]))
    state["状态"] = "共享资金训练 · 未终检"
    state["区间"] = {"训练":wb.SPANS["训练"]}
    for n,r in enumerate(cycle["轮报"],1):
        if "组合绩效" in r:
            m = r["组合绩效"]
            reasons = wb.feedback.reasons(m,state["配置"])
            state["试验"].append(dict(编号=n,轮次=n,品种="共享资金",策略名=caption(r["组合"]),分配=r["组合"],
                                     状态="待优化" if reasons else "训练候选",原因="、".join(reasons),
                                     模型="WorkBuddy",来源="WorkBuddy",依据={"假设":cycle.get("目标","")},训练=m))
    if state["试验"]:
        path = wb.local_path(wb.lab.folder(root)/("Pool-"+cycle["任务"]+".json"))
        wb.save(path,state,state["状态"])
