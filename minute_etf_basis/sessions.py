"""Resolve a requested closed interval without silently bridging missing sessions."""
from datetime import date

from .diagnostics import log
from .signals import TIMES


def resolve(front, first, last, product, warmup=0):
    start, end = str(first), str(last)
    date.fromisoformat(start)
    date.fromisoformat(end)
    if start > end:
        raise ValueError("起始日不能晚于结束日")
    days = sorted(front.trade_date.unique())
    selected = [d for d in days if start <= d <= end]
    details = dict(品种=product, 请求区间=[start, end], 读取范围=[days[0], days[-1]] if days else [],
                   实际区间=[selected[0], selected[-1]] if selected else [], 交易日数=len(selected),
                   预热要求=warmup, 已有历史=sum(1 for d in days if d < start))
    log("行情", "日期核对", **details)
    if "etf_unit_nav" in front:
        missing = front.loc[front.etf_unit_nav.isna() & front.trade_date.between(start, end), "trade_date"].unique()
        if len(missing):
            log("行情", "缺单位净值，ETF 折算基差留空，指数口径独立检查", 品种=product, 日期=sorted(missing))
    if details["已有历史"] < warmup:
        log("行情", "预热不足，前段可能无信号", 要求=warmup, 实有=details["已有历史"])
    if not selected:
        raise ValueError(f"{product} {start} 至 {end} 区间无交易日，请检查品种、行情目录及日期")
    previous = None
    for day, rows in front[front.trade_date.between(start, end)].groupby("trade_date"):
        anchor = rows.anchor_date.iloc[0]
        if rows.anchor_date.nunique() != 1 or (previous and anchor != previous):
            log("行情", "交易日链缺口", 日期=day, 应有前日=anchor, 前一日=previous)
            raise ValueError(f"{product} 交易日链不连续，{day} 前一交易日应为 {anchor}，请补齐行情")
        labels = rows.minute_end.dt.strftime("%H:%M")
        if len(rows) != 240 or set(labels) != set(TIMES):
            missing = sorted(set(TIMES)-set(labels))
            log("行情", "分钟网格缺失或重复", 日期=day, 行数=len(rows), 缺失=missing[:10])
            raise ValueError(f"{product} {day} 分钟网格异常，实际 {len(rows)}/240，缺失 {missing[:5]}")
        previous = day
    return selected[0], selected[-1]
