"""Tradeable independent carry controls. Reuse the same orders, risk and accounting."""
from dataclasses import replace

import numpy as np
import pandas as pd

from ..basis import PRODUCTS
from ..signals import TIMES
from ..strategy import restrictions

NAMES = {"B1":"00持续满仓","B2":"00仅贴水开仓持有","B3":"01持续满仓","B4":"四档择约满仓"}


def policy(base, code):
    return replace(base,follow="完全跟随") if code in ("B3","B4") else base


def signals(raw, product, first, last, code, calendar, base):
    slot = "01" if code=="B3" else "00"
    sample = raw.loc[raw.trade_date.between(first,last)]
    bars = sample.loc[sample.slot.eq(slot)].sort_values("minute_end").reset_index(drop=True)
    if bars.empty or bars.minute_end.dt.strftime("%H:%M").tolist()!=list(TIMES)*bars.trade_date.nunique():
        raise ValueError("持有基准分钟不完整")
    # One opportunity per 10 trading minutes. No discretionary sell-to-close.
    bars = bars.iloc[::10].reset_index(drop=True)
    chosen = bars.slot.copy()
    if code=="B4":
        opening = sample.loc[sample.minute_end.dt.strftime("%H:%M").eq(TIMES[0])].copy()
        eligible = [not restrictions(calendar,t.trade_date,t.expiry,base)[1] for t in opening.itertuples()]
        options = opening.loc[eligible].dropna(subset=["index_annualized_pct"])
        best = options.sort_values(["index_annualized_pct","slot"]).drop_duplicates("trade_date")
        chosen = bars.trade_date.map(best.set_index("trade_date").slot)
    ok = chosen.notna()
    if code=="B2":
        ok &= bars.index_basis_points.lt(0).fillna(False)
    series = product+chosen.fillna(slot)
    frame = pd.DataFrame({"日期":bars.trade_date,"时间":bars.minute_end.dt.strftime("%H:%M"),
                          "期货":series,"ETF":PRODUCTS[product][1][:6],"信号":np.where(ok,1.,np.nan),
                          "允许交易合约":series})
    # Add only up to the existing ETF / lot cap. Never trim a held 00 on price drift.
    frame["目标仓位" if code in ("B3","B4") else "本次比例"] = np.where(ok,1.,np.nan)
    return frame


def theoretical(raw,first,last):
    """Ideal index convergence on completed observed 00 cycles only. No simulated fills."""
    from ..backtest import annualized
    x = raw.loc[raw.slot.eq("00") & raw.trade_date.between(first,last)].sort_values("minute_end")
    completed = x.loc[x.expiry.le(last)]
    firsts = completed.drop_duplicates("contract")
    if firsts.empty or firsts.index_basis_points.isna().any() or not firsts.index_close.gt(0).all():
        return None
    r = -firsts.index_basis_points/firsts.index_close
    days = completed.trade_date.nunique()
    return dict(合约数=len(r),贴水数=int((r>0).sum()),交易日=int(days),
                理论年化=annualized(float((1+r).prod()-1),days))


def incremental(t, rows):
    """Relative performance, not a causal attribution to timing alone."""
    if "训练" not in t or t.get("方向值")!=1:
        return {}
    m = t["训练"]
    result = {}
    for ref in rows:
        code = ref.get("基准")
        if not code or "训练" not in ref or ref["品种"]!=t["品种"]:
            continue
        b = ref["训练"]
        if b["日期"]!=m["日期"] or not b["成交日"]:
            continue
        result[code] = {k:m[k]-b[k] for k in ("年化收益","回撤","平均份额使用率","年化双腿成交额倍数",
                                                   "费用率","半基点年化","红利差额率")
                        if m.get(k) is not None and b.get(k) is not None}
        if code=="B1" and b.get("平均份额使用率") and m.get("平均份额使用率") is not None:
            from ..backtest import annualized
            ratio = m["平均份额使用率"]/b["平均份额使用率"]
            nav = np.asarray([1.,*b["净值"]])
            if 0<ratio<=1 and (nav>0).all():
                scaled = annualized(float(np.prod(1+ratio*np.diff(nav)/nav[:-1])-1),len(nav)-1)
                if scaled is not None and "年化收益" in result[code]:
                    result[code].update(等使用率持有年化=scaled,规模差额=scaled-b["年化收益"],
                                        等使用率后差额=m["年化收益"]-scaled)
    return result


def acceptance(cycle,refs,top):
    from .performance import pct
    lines = ["","## 验收摘要","",
             f"已完成 {len(cycle['轮报'])}/{cycle.get('轮次上限',4)} 轮。{cycle.get('结束原因','')}。仅训练，未做样本外验收。",
             "每个品种独立用足一份额度。B0 假设已到期的当月合约从样本首次观察价完全收敛，忽略费用、分红和期末未到期合约。"
             "B1 持续补仓至上限，B2 只在指数贴水时开仓或补仓，两者均持有至临期风控退出。B3 跟随次月，B4 每日首分钟选择可开仓档中指数年化最低者。",
             "", "|标的|B0 理论年化|B1 年化 / 回撤|B2 年化|B3 年化|B4 年化|B5 择时年化|",
             "|---|---|---|---|---|---|---|"]
    for p in PRODUCTS:
        index = {r.get("基准","B5"):r for r in refs if r.get("品种")==p and r.get("方向值")==1}
        theoretical_result = index.get("B1",{}).get("理论收敛") or {}
        cells = [p,pct(theoretical_result.get("理论年化"))]
        for k in (*NAMES,"B5"):
            m = index.get(k,{}).get("训练",{})
            cells.append(pct(m.get("年化收益"))+(" / "+pct(m.get("回撤")) if k=="B1" else ""))
        lines.append("|"+"|".join(cells)+"|")
    lines += ["","### 主动策略相对同品种 B1 的变化","",
              "按原评分选每个品种有成交的正向领先方案，含待优化结果。以下差额同时受仓位、择时、选约和执行影响，不能单独归因于择时。"]
    for p in PRODUCTS:
        best = next((t for t in top if t.get("品种")==p and not t.get("同成交")
                     and t.get("方向值")==1 and t["训练"]["成交日"]),None)
        change = incremental(best,refs).get("B1") if best else None
        if not change or "年化收益" not in change:
            lines.append(f"- {p} 缺少可比结果。")
            continue
        fields = "，".join(f"{label} {change[k]*100:+.2f} 个百分点" for label,k in
                         (("年化","年化收益"),("回撤","回撤"),("日均份额使用","平均份额使用率"),
                          ("额外半基点后年化","半基点年化")) if k in change)
        lines.append(f"- {p} #{best['编号']} {fields}，年化双腿成交倍数变化 {change['年化双腿成交额倍数']:+.2f}。")
        if "等使用率后差额" in change:
            lines.append(f"  将 B1 每日收益按平均使用率等比缩小，估算规模影响 {100*change['规模差额']:+.2f} 个百分点，"
                         f"剩余差额 {100*change['等使用率后差额']:+.2f} 个百分点。仅事后分解，未重算成交。")
    for n,r in enumerate(cycle["轮报"],1):
        status = r.get("进展")
        if status:
            lines.append(f"- 第 {n} 轮 {status['模式']}，刷新低换手评分的方向为"
                         f"{'、'.join(status['改善方向']) or '无'}。{status['下一步']}。")
    lines += ["","### 优先复核名单",""]
    selected = [t for t in top if t["训练"]["成交日"] and not t.get("同成交") and not t.get("原因")][:5]
    if not selected:
        lines.append("没有独立且达标的有成交候选，保留原基准。")
    for t in selected:
        m = t["训练"]
        side = "卖ETF买期货" if t["方向值"]==1 else "买ETF卖期货"
        lines.append(f"- #{t['编号']} {t['品种']}{t.get('合约','00')} {side}，年化 {pct(m['年化收益'])}，"
                     f"回撤 {pct(m['回撤'])}，增加半基点后 {pct(m.get('半基点年化'))}。")
    lines.append("")
    return lines
