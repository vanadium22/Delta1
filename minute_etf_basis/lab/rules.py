"""Declarative research strategies. No model-provided code, paths or expressions."""
import json
import math

import numpy as np
import pandas as pd

from ..basis import PRODUCTS
from ..signals import TIMES

DEFAULT = dict(factor="指数", slots=["00", "01"], side=-1, days=5, entry=85, exit=50,
               session="全天", size=.25, sizing="固定")
HOLD = dict(DEFAULT, factor="当月持有", slots=["00"], side=1, days=1)
FRONT = dict(DEFAULT, factor="初步信号00", slots=["00"], side=1, days=30, entry=75, exit=10)
OPTIONS = {"factor": ["指数", "ETF", "期限差", "指数点差", "ETF点差", "速度回归", "速度趋势", "均线偏离", "当月持有", "初步信号00"], "side": [-1, 1], "session": ["全天", "上午", "下午"],
           "sizing": ["固定", "阶梯", "波动降仓"]}
SLOTS = ("00", "01", "02", "03")


def plugin_parameters(rule):
    validate(rule)
    codes = ",".join(rule["slots"])
    return dict(计算合约=codes, 允许交易合约=codes, 因子=rule["factor"], 方向=rule["side"],
                窗口=rule["days"], 开仓分位=rule["entry"], 退出分位=rule["exit"],
                时段=rule["session"], 目标比例=rule["size"], 仓位=rule["sizing"])


def validate(spec):
    if not isinstance(spec, dict) or spec.keys() != DEFAULT.keys():
        raise ValueError("策略字段与规范不一致")
    if any(spec[k] not in values for k, values in OPTIONS.items()) or type(spec["side"]) is not int:
        raise ValueError("因子、方向、时段或仓位模式无效")
    slots = spec["slots"]
    if (not isinstance(slots, list) or not 1 <= len(slots) <= 4 or any(s not in SLOTS for s in slots)
            or len(slots) != len(set(slots)) or spec["factor"] == "期限差" and len(slots) < 2):
        raise ValueError("交易档位无效")
    if type(spec["days"]) is not int or not 1 <= spec["days"] <= 60:
        raise ValueError("历史窗口须为 1 至 60 个交易日")
    for k in ("entry", "exit", "size"):
        if type(spec[k]) not in (int, float) or not math.isfinite(spec[k]):
            raise ValueError("阈值或仓位数值无效")
    if not 0 <= spec["exit"] < spec["entry"] <= 100 or not 0 < spec["size"] <= 1:
        raise ValueError("阈值或仓位越界")
    if spec["factor"] == "当月持有" and spec != dict(HOLD, size=spec["size"]):
        raise ValueError("当月持有仅允许改变目标比例")
    if spec["factor"] == "初步信号00" and spec != dict(FRONT, size=spec["size"], side=spec["side"]):
        raise ValueError("初步信号00 采用30日指数年化25/90，方向调整后填75/10，固定仓位")
    return spec


def decode(text):
    text = text.strip()
    if text.startswith("```"):
        text = text.partition("\n")[2].removesuffix("```").strip()
    if len(text) > 4096:
        raise ValueError("策略描述过长")
    return validate(json.loads(text))


def features(market, end, factor, slots):
    col = {"ETF": "etf_annualized_pct", "ETF点差": "etf_basis_points",
           "指数点差": "index_basis_points"}.get(factor, "index_annualized_pct")
    bars = market.loc[market.trade_date.le(end) & market.slot.isin(slots)]
    values = bars.pivot(index="minute_end", columns="slot", values=col).sort_index()[list(slots)]
    if factor == "期限差":
        values = values.sub(values.mean(axis=1, skipna=False), axis=0)
    if factor in ("速度回归", "速度趋势", "均线偏离"):
        sessions = values.groupby([values.index.date, values.index.hour >= 12])
        if factor == "均线偏离":
            values = values - sessions.transform(lambda x: x.shift().rolling(20).mean())
        else:
            values = sessions.diff(5) * (-1 if factor == "速度趋势" else 1)
    return values


def front_signals(market, product, start, end, size, window=30, entry=25, exit_level=90, side=1):
    from ..strategy import Strategy, intentions
    front = market.loc[market.slot.eq("00") & market.trade_date.le(end)]
    if side == -1:
        front = front.assign(index_annualized_pct=-front.index_annualized_pct)
    series = intentions(front, Strategy(product, "index", window, entry, exit_level))
    frame = series.loc[series.日期.ge(start)].reset_index(drop=True)
    if frame.empty or frame.历史日数.min() < window:
        raise ValueError(f"初步信号00 需要{window}个完整交易日预热")
    frame["目标仓位"] = frame.信号 * size
    frame["允许交易合约"] = product+"00"
    frame["原因"] = frame.信号.map({1: f"指数年化低于等于{entry:g}分位", 0: f"指数年化高于等于{exit_level:g}分位"})
    if side == -1:
        frame["信号"] *= -1
        frame["原因"] = frame.信号.map({-1: "指数年化高分位买ETF卖期货", 0:"指数年化低分位退出"})
    return frame


def signals(market, product, start, end, spec, cache=None):
    validate(spec)
    if spec["factor"] == "初步信号00":
        return front_signals(market, product, start, end, spec["size"], side=spec["side"])
    if spec["factor"] == "当月持有":
        bars = market.loc[market.slot.eq("00") & market.trade_date.between(start, end)].sort_values("minute_end")
        times = bars.minute_end.dt.strftime("%H:%M")
        if bars.empty or any(tuple(group) != TIMES for _, group in times.groupby(bars.trade_date)):
            raise ValueError("当月行情分钟网格不完整")
        first = ~bars.contract.duplicated()
        return pd.DataFrame({"日期": bars.trade_date, "时间": times, "期货": product+"00",
                             "ETF": PRODUCTS[product][1][:6], "信号": np.where(first, 1., np.nan),
                             "目标仓位": np.where(first, spec["size"], np.nan), "指标": np.nan,
                             "原因": np.where(first, "当月首次卖ETF买期货", ""),
                             "允许交易合约": product+"00"}).reset_index(drop=True)
    args = end, spec["factor"], tuple(spec["slots"])
    values = (cache(*args) if cache else features(market, *args)) * -spec["side"]
    days = spec["days"]
    blocks = []
    history = []
    held = None
    target = 0.
    for day, frame in values.groupby(values.index.strftime("%Y-%m-%d")):
        if len(frame) != len(TIMES) or tuple(frame.index.strftime("%H:%M")) != TIMES:
            raise ValueError(f"{day} 分钟网格不完整")
        matrix = frame.to_numpy(dtype=float, na_value=np.nan)
        if day >= start:
            if len(history) < days:
                raise ValueError(f"{day} 需要 {days} 日预热，实际只有 {len(history)} 日")
            samples = np.concatenate(history)
            pct = np.full(matrix.shape, np.nan)
            for j in range(matrix.shape[1]):
                prior = samples[:, j]
                prior = np.sort(prior[np.isfinite(prior)])
                if len(prior):
                    pct[:, j] = 100*np.searchsorted(prior, matrix[:, j], side="right")/len(prior)
            pct[~np.isfinite(matrix)] = np.nan
            row_vol = np.nan_to_num(np.abs(np.diff(samples, axis=0)), nan=0.)
            cut = np.percentile(row_vol, 90, axis=0)
            for i, t in enumerate(TIMES):
                flag, level, reason = np.nan, np.nan, ""
                best = int(np.argmax(np.nan_to_num(pct[i], nan=-1)))
                chosen = best if held is None else held
                score = pct[i, chosen]
                permitted = spec["session"] in ("全天", "上午" if i < 120 else "下午")
                if held is not None and score <= spec["exit"]:
                    flag, level, reason = 0, 0., "分位回落"
                    held, target = None, 0.
                elif permitted and np.isfinite(score) and score >= spec["entry"] and i < 239:
                    size = spec["size"]
                    if spec["sizing"] == "阶梯" and score < (100+spec["entry"])/2:
                        size /= 2
                    if (spec["sizing"] == "波动降仓" and i and
                            abs(matrix[i, chosen]-matrix[i-1, chosen]) > cut[chosen]):
                        size /= 2
                    if held is None or target != size or i == 0 or i == 120:
                        held, target = chosen, size
                        flag, level, reason = spec["side"], size, spec["factor"]+"分位达标"
                blocks.append((day, t, product+frame.columns[chosen], PRODUCTS[product][1][:6],
                               flag, level, score, reason))
        history.append(matrix)
        history = history[-days:]
    result = pd.DataFrame(blocks, columns=["日期", "时间", "期货", "ETF", "信号", "目标仓位", "指标", "原因"])
    result["允许交易合约"] = ",".join(product+s for s in spec["slots"])
    return result
