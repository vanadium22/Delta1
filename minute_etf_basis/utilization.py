"""End-of-day ETF share usage, independent of P&L and order generation."""
from math import isfinite


def share_usage(base, deviation, lots, index, multiplier, price):
    """Actual net shares plus both sides of the offsetting futures inventory."""
    long = sum(n for n in lots if n > 0)
    short = sum(-n for n in lots if n < 0)
    paired = min(long,short)
    offset = 0.
    if paired:
        if not all(isfinite(v) and v>0 for v in (index,price)):
            return None
        offset = paired*index*multiplier/price
    return (abs(deviation)+2*offset)/base


def usage_stats(pos):
    if "ETF份额使用率" not in pos or pos.ETF份额使用率.isna().any() or pos.empty:
        return {}
    daily = pos.ETF份额使用率
    active = daily[daily>0]
    return dict(份额使用序列=daily.tolist(),平均份额使用率=float(daily.mean()),
                最高份额使用率=float(daily.max()),份额使用日占比=len(active)/len(daily),
                使用日平均份额率=float(active.mean()) if len(active) else None)


def draw_usage(canvas, blocks, left, right, top, bottom):
    """Use the same day boundaries as the NAV chart. Never fill missing data with zero."""
    points = [v for _,_,seq in blocks for v in seq]
    ink = "#234562"
    caption = "ETF 份额使用率 · 收盘多空合计"
    if points:
        caption += f"    日均 {sum(points)/len(points):.1%}   最高 {max(points):.1%}   使用日 {sum(v>0 for v in points)/len(points):.1%}"
    if any(not seq for _,_,seq in blocks):
        caption += "   缺记录段不计"
    canvas.create_text(left, top-12, text=caption, fill=ink, anchor="w",font=("Microsoft YaHei UI",-12))
    if not points:
        canvas.create_text((left+right)/2,(top+bottom)/2,text="无逐日份额记录，需重新回测",fill=ink)
        return
    peak = max(points)
    scale = 1 if peak<=1 else max(2,peak)
    for v in (0,scale/2,scale):
        y = bottom-(bottom-top)*v/scale
        canvas.create_text(left-6,y,text=f"{v:.0%}",anchor="e",fill=ink,font=("Arial",-10))
        canvas.create_line(left,y,right,y,fill="#cbd6df",dash=(3,4))
    for x,width,seq in blocks:
        if not seq:
            continue
        line = []
        for i,v in enumerate(seq):
            y = bottom-(bottom-top)*v/scale
            line.extend([(x+width*i/len(seq),y),(x+width*(i+1)/len(seq),y)])
        canvas.create_polygon((x,bottom),*line,(x+width,bottom),fill="#cfede7",outline="")
        canvas.create_line(*line,fill="#007c71",width=1.5)
