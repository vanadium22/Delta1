"""Read-only performance view of completed, independent backtest segments."""
from math import isfinite, sqrt
from statistics import mean, stdev

from ..backtest import annualized
from ..utilization import draw_usage

PHASES = ("训练", "验证", "留出")
COLORS = ("#203750", "#12679e", "#087561", "#995310")
TINTS = ("#edf3f9", "#e6f2fc", "#e1f5ef", "#fff1dc")


def is_winner(state, trial):
    if state.get("锁定编号") is not None:
        return trial.get("编号") == state["锁定编号"]
    # Older single-rule records used the round as the key.
    n = state.get("锁定轮次")
    return n is not None and n == trial.get("轮次") and sum(
        t.get("轮次") == n for t in state["试验"]) == 1


def segments(state,trial):
    labels = ("训练前",)+PHASES if trial.get("训练前") else PHASES
    test = state.get("留出") if is_winner(state,trial) else None
    return labels, [trial.get(k) for k in labels[:-1]]+[test]


def overview(state, trial):
    labels,parts = segments(state,trial)
    cards, paths, returns = [], [], []
    value = peak = 1.
    dd = 0.
    dates = []
    complete = True
    for label, m in zip(labels, parts):
        if not m:
            cards.append({})
            paths.append([])
            continue
        nav = m.get("净值") or []
        days = m.get("交易日") or len(nav)
        span = m.get("日期") or state.get("区间", {}).get(label) or []
        interval = [span[0],span[-1]] if span else []
        cards.append(dict(交易日=days, 日期=interval, 年化收益=m.get("年化收益", annualized(m.get("收益"),days)),
                          收益=m.get("收益"), 夏普=m.get("夏普"), 回撤=m.get("回撤")))
        if (len(nav) != days or not nav or not all(isinstance(x,(float,int)) and isfinite(x) and x>0 for x in nav)
                or (dates and interval and dates[-1]>=interval[0])):
            complete = False
            paths.append([])
            continue
        dates.extend(interval)
        block = [value]+[value*x for x in nav]
        for before, after in zip(block,block[1:]):
            returns.append(after/before-1)
            peak = max(peak,after)
            dd = max(dd,1-after/peak)
        value = block[-1]
        paths.append(block)
    total = {}
    if returns and complete:
        vol = stdev(returns) if len(returns)>1 else 0.
        total = dict(交易日=len(returns), 日期=[dates[0],dates[-1]] if dates else [],
                     年化收益=annualized(value-1,len(returns)), 收益=value-1, 回撤=dd,
                     夏普=mean(returns)*sqrt(252)/vol if vol>1e-12 else None)
    if not complete:
        paths = [[] for _ in labels]
    return [total]+cards, paths


def pct(x):
    return "—" if x is None else f"{x:.2%}"


def draw(canvas, state, trial):
    canvas.delete("all")
    cards, paths = overview(state,trial)
    w = max(750,canvas.winfo_width())
    h = max(322,canvas.winfo_height())
    gray, ink = "#627182", "#19344b"

    def text(x,y,s,color=ink,size=12,anchor="w",bold=False):
        canvas.create_text(x,y,text=s,fill=color,anchor=anchor,
                           font=("Microsoft YaHei UI",-size,"bold" if bold else "normal"))

    labels,parts = segments(state,trial)
    colors = (COLORS[0],*COLORS) if len(parts)==4 else COLORS
    tints = (TINTS[0],*TINTS) if len(parts)==4 else TINTS
    covered = " + ".join(k for k,c in zip(labels,cards[1:]) if c)
    text(12,15,"额度净值   /   "+(covered or "暂无已完成阶段"),size=14,bold=True)
    text(w-12,15,"连续持仓 · 分段归一" if state.get("连续") else "各段独立起仓 · 不含压力测试",gray,anchor="e")
    overlay = {}
    offset = 0.
    for i,(part,block) in enumerate(zip(parts,paths),1):
        if not block:
            continue
        nav = part.get("基准净值") or []
        if len(nav)!=len(block)-1:
            offset = 0.
            continue
        overlay[i] = [1+offset]+[v+offset for v in nav]
        offset += nav[-1]-1
    joined = len(overlay)==sum(bool(b) for b in paths)
    if overlay:
        label = "紫虚线 · 03 贴水" if state.get("连续") and joined else "紫虚线 · 历史基准" if joined else "紫虚线 · 仅有基准的阶段"
        if any(p and p.get("补算说明","").startswith("按当前") for p in parts):
            label += "（补算）"
        text(w*.49,15,label,"#803aa7",12,"center")
    elif covered:
        text(w*.49,15,"正在补算基准" if any(p and p.get("补算说明")=="正在补算基准" for p in parts)
             else "基准缺失 · 详见统计页",gray,12,"center")
    values = [v for phase in paths+list(overlay.values()) for v in phase]
    top, bottom = 52,h-176-min(120,max(65,(h-210)*.36))
    if h < 410:
        bottom = h-180
    if values:
        low, high = min(values),max(values)
        pad = max(.001,(high-low)*.08)
        low, high = low-pad, high+pad
        def y(v):
            return top+(high-v)/(high-low)*(bottom-top)
        width = w-72
        reserve = min(125,width*.16)
        available = width-reserve*paths.count([])
        x = 59
        blocks = []
        for i,block in enumerate(paths,1):
            length = available*(len(block)-1)/cards[0]["交易日"] if block else reserve
            canvas.create_rectangle(x,32,x+length,bottom,fill=tints[i] if block else "#eef0f3",outline="white")
            title = labels[i-1]
            if length>34 and not (block and i not in overlay and length>98):
                text(x+length/2,42,title,colors[i] if block else gray,12,"center",True)
            if block and i not in overlay and length>98:
                text(x+length/2,42,title+" · 无基准",gray,12,"center",True)
            if not block:
                text(x+length/2,(top+bottom)/2,"暂无数据" if title=="留出" else "未完成",gray,12,"center")
            else:
                blocks.append((i,x,length,block))
            x += length
        for _,x,_,_ in blocks[1:]:
            canvas.create_line(x,32,x,bottom,fill="#91a5b6",dash=(3,3))
        for level in (low,(low+high)/2,high):
            text(53,y(level),f"{level:.3f}",gray,11,"e")
            canvas.create_line(59,y(level),w-13,y(level),fill="#cbd6df",dash=(3,4))
        for i,x,length,block in blocks:
            points = [(x+j*length/(len(block)-1),y(v)) for j,v in enumerate(block)]
            if i in overlay:
                curve = [(x+j*length/(len(block)-1),y(v)) for j,v in enumerate(overlay[i])]
                canvas.create_line(*curve,fill="#803aa7",width=2,dash=(5,3))
            canvas.create_line(*points,fill=colors[i],width=2)
            a,b = points[-1]
            canvas.create_oval(a-3,b-3,a+3,b+3,fill=colors[i],outline="white")
        usage = []
        for i,x,length,block in blocks:
            seq = parts[i-1].get("份额使用序列") or []
            usage.append((x,length,seq if len(seq)==len(block)-1 else []))
        if h >= 410:
            draw_usage(canvas,usage,59,w-13,bottom+29,h-176)
    else:
        text(w/2,(top+bottom)/2,"缺少完整有效的逐日净值，暂不合并" if covered else "暂无净值",gray,13,"center")

    # Keep four cards. Pre-training contributes to the total only.
    cards = [cards[0],*cards[-3:]]
    parts = parts[-3:]
    for i,(label,m) in enumerate(zip(("总体",)+PHASES,cards)):
        x, right, y0 = i*w/4+4,(i+1)*w/4-4,h-162
        color = COLORS[i] if m else gray
        canvas.create_rectangle(x,y0,right,h-3,fill="white" if m else "#edf0f3",outline="#dce3eb")
        canvas.create_rectangle(x,y0,right,y0+3,fill=color,outline="")
        text(x+10,y0+18,label,color,14,bold=True)
        if not m:
            msg = ("暂无汇总","未完成","未完成","暂无数据")[i]
            text((x+right)/2,y0+81,msg,gray,14,"center")
            continue
        text(right-10,y0+18,f"{m['交易日']} 交易日",gray,12,"e")
        text(x+10,y0+39," 至 ".join(m["日期"]) or "日期未知",gray,11)
        sharpe = m["夏普"]
        metrics = [("年化收益",pct(m["年化收益"])),("绝对收益率",pct(m["收益"])),
                   ("Sharpe","—" if sharpe is None else f"{sharpe:.2f}"),("最大回撤",pct(m["回撤"]))]
        if overlay:
            base = (annualized(offset,m["交易日"]) if joined else None) if i==0 else parts[i-1].get("基准年化收益率")
            metrics.append(("基准年化",pct(base)))
            metrics.append(("超额年化",pct(m["年化收益"]-base if base is not None and m["年化收益"] is not None else None)))
        for j,(name,val) in enumerate(metrics):
            yy = y0+58+j*(18 if overlay else 25)
            text(x+10,yy,name,gray)
            text(right-10,yy,val,color if not j else ink,17 if not j else 13,"e",not j)
