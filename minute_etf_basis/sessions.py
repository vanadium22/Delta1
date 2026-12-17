"""Resolve a requested closed interval without silently bridging missing sessions."""
from datetime import date

from .diagnostics import log
from .signals import TIMES


def interval_info(first, last, actual_first, actual_last):
    """Keep the original request visible even when reusing cached signals."""
    start, end = str(first), str(last)
    changes = []
    if start != str(actual_first):
        changes.append(f"起始日 {start} 顺延至 {actual_first}")
    if end != str(actual_last):
        changes.append(f"结束日 {end} 回退至 {actual_last}")
    return dict(请求起始日=start, 请求结束日=end, 实际起始日=str(actual_first),
                实际结束日=str(actual_last), 日期调整="，".join(changes))


def resolve(front, first, last, product, warmup=0):
    start, end = (date.fromisoformat(str(d)).isoformat() for d in (first, last))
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
        raise ValueError(f"{product} {start} 至 {end} 区间无交易日或无本地行情。"
                         "如全为休息日，请扩大日期范围；否则请查看行情范围或补数。")
    info = interval_info(start, end, selected[0], selected[-1])
    if info["日期调整"]:
        log("行情", "按区间内已有行情对齐", 品种=product, **info)
    previous = None
    for day, rows in front[front.trade_date.between(start, end)].groupby("trade_date"):
        anchor = rows.anchor_date.iloc[0]
        if previous is None and isinstance(anchor, str) and days[0] < start <= anchor:
            log("行情", "首个可见交易日之前缺行情", 日期=day, 缺失=anchor)
            raise ValueError(f"{product} 交易日链不连续，{day} 的前一交易日 {anchor} 在请求区间内缺行情，请补数")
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
