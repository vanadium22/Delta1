import json
import numpy as np
import pandas as pd

SPEC = {
    "名称": "买基差分位阶梯", "说明": "指数减期货年化在前 N 日的分位，低分位分批买基差。",
    "品种": ["IF", "IH", "IC", "IM"], "行情": ["index_annualized_pct"], "预热": 1,
    "参数": {"计算合约": {"默认": "00"}, "允许交易合约": {"默认": "00"},
           "窗口": {"默认": 30, "最小": 1}, "阈值": {"默认": "20,15,10,5"},
           "比例": {"默认": "0.25,0.25,0.25,0.25"}, "重置分位": {"默认": 50.0, "最大": 100},
           "触发": {"默认": "每轮一次", "选项": ["每轮一次", "每日一次", "重新穿越", "目标仓位"]},
           "跨档": {"默认": "跳过中间", "选项": ["跳过中间", "一次补齐", "逐档"]},
           "跨日": {"默认": "保留", "选项": ["保留", "重置"]}}
}


def generate(market, config):
    p = config.params
    levels, sizes = [list(map(float, p[k].replace("，", ",").split(","))) for k in ("阈值", "比例")]
    if (len(config.calc) != 1 or len(config.allowed) != 1 or len(levels) != len(sizes)
            or not 0 <= min(levels) <= max(levels) < p["重置分位"] or levels != sorted(set(levels), reverse=True)
            or not all(0 < n <= 1 for n in sizes) or sum(sizes) > 1+1e-10):
        raise ValueError("需要单合约、递减阈值和一一对应的正比例，合计不超过 1")
    history, output, queue = [], [], []
    seen, prior, previous = set(), None, 0
    for day, rows in market.groupby("trade_date"):
        if prior != rows.anchor_date.iloc[0]:
            history.clear()
        prior = day
        values = -rows.index_annualized_pct.to_numpy(dtype=float)
        sample = np.sort(np.concatenate(history)) if len(history) == p["窗口"] else []
        history.append(values[np.isfinite(values)])
        history = history[-p["窗口"]:]
        if day < config.first:
            continue
        if p["触发"] == "每日一次" or p["跨日"] == "重置":
            seen.clear()
            queue.clear()
            previous = 0
        for t, value in zip(rows.minute_end.dt.strftime("%H:%M"), values):
            row = dict(日期=day, 时间=t, 期货=config.allowed[0], ETF=config.etf, 信号=np.nan)
            output.append(row)
            if not len(sample) or not np.isfinite(value):
                continue
            x = row["指标"] = 100*np.searchsorted(sample, value, side="right")/len(sample)
            depth = sum(x <= n for n in levels)
            if x >= p["重置分位"]:
                if seen or previous:
                    row.update(信号=0, 目标仓位=0., 原因="重置")
                seen.clear()
                queue.clear()
            elif p["触发"] == "目标仓位":
                row.update(信号=-1 if depth else 0, 目标仓位=sum(sizes[:depth]), 原因="阶梯目标")
            else:
                if p["触发"] == "重新穿越":
                    seen.intersection_update(range(depth))
                    queue = [item for item in queue if item[0] < depth]
                new = sorted(set(range(depth))-seen)
                seen.update(new)
                if new:
                    if p["跨档"] == "跳过中间":
                        new = new[-1:]
                    for i in new:
                        size = sum(sizes[j] for j in new) if p["跨档"] == "一次补齐" else sizes[i]
                        queue.append((i, f"{day}/{t}/{i+1}", size))
                        if p["跨档"] == "一次补齐":
                            break
                ready = [(key, qty) for i, key, qty in queue if i < depth]
                if ready:
                    row.update(信号=-1, 档位=ready[0][0], 本次比例=ready[0][1],
                               候选档位=json.dumps(ready), 原因="条件有效，按成交进度依次执行")
            previous = depth
    return pd.DataFrame(output)
