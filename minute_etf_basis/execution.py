"""Per-minute scheduling, shared volume and optional paired execution."""
from collections import defaultdict
from dataclasses import dataclass, fields
from math import gcd, isfinite

import pandas as pd

from .signals import ETF, TIMES
from .liquidity import participation_cap

MULTIPLIER = {"IF": 300, "IH": 300, "IC": 200, "IM": 200}


@dataclass(frozen=True)
class Settings:
    quota: float = 100_000_000
    etf_limit: float = .33
    sync: bool = True
    fast: bool = False
    fast_rate: float = .30
    etf_fee: float = .00004
    open_fee: float = .000023
    close_fee: float = .000023
    today_fee: float = .00023
    etf_slip: float = .0001
    future_slip: float = .0001
    etf_tax: float = 0
    future_tax: float = 0
    share_unit: int = 1
    open_cutoff: str = "15:00"
    roll_mode: str = "独立"
    twap_at_close: bool = False

    unlimited: bool = False
    guaranteed: bool = False
    instant: bool = False
    full_position: bool = False

    def slippage(self, spot, algo, fast=False):
        if self.twap_at_close and algo == "TWAP" and not fast:
            return 0.
        return self.etf_slip if spot else self.future_slip

    def __post_init__(self):
        for field in fields(self):
            value = getattr(self, field.name)
            if field.name == "roll_mode":
                if value not in ("同步", "独立", "先平后开", "先开后平"):
                    raise ValueError("换月方式无效")
            elif field.name == "open_cutoff":
                if value not in TIMES:
                    raise ValueError("开仓截止须为交易分钟")
            elif field.name in ("fast", "sync", "twap_at_close", "unlimited", "guaranteed", "instant", "full_position"):
                if type(value) is not bool:
                    raise ValueError("开关须为布尔值")
            elif field.name == "quota":
                if not isfinite(value) or value <= 0:
                    raise ValueError("底仓金额须大于零")
            elif field.name == "share_unit":
                if type(value) is not int or value < 1:
                    raise ValueError("ETF 拆单单位须为正整数")
            elif not 0 <= value <= 1 or (field.name.endswith("_slip") and value == 1):
                raise ValueError(f"{field.name} 比例超出范围")


@dataclass
class Order:
    day: str
    group: str
    requested: str
    side: str
    size: int
    start: str
    end: str
    algo: str
    rate: float
    code: str
    unit: int
    filled: int = 0
    fast_filled: int = 0
    reason: str = ""
    cancelled_at: str = ""
    first_fill: str = ""
    last_fill: str = ""
    fill_minutes: int = 0
    fast_end: str = "14:57"

    @property
    def key(self):
        return f"{self.day}/{self.group}"

    @property
    def sign(self):
        return 1 if self.side.startswith("买") else -1

    def plan(self, t, bar, used, cfg):
        fast = t > self.end
        if self.cancelled_at or self.filled == self.size or t < self.start or (fast and (not cfg.fast or t > self.fast_end)):
            return 0
        if not bar or not pd.notna(bar[0]) or not 0 < bar[0] < float("inf"):
            self.reason = "缺价"
            return 0
        remaining = self.size - self.filled
        if cfg.guaranteed:
            return remaining
        if not cfg.instant and not fast and self.algo == "TWAP":
            n = TIMES.index(self.end) - TIMES.index(self.start) + 1
            elapsed = TIMES.index(t) - TIMES.index(self.start) + 1
            target = (self.size // self.unit * elapsed // n) * self.unit
            remaining = max(0, target - self.filled)
            rate = cfg.etf_limit if self.code in ETF else 1.
        else:
            rate = cfg.fast_rate if fast else self.rate if self.algo != "TWAP" else cfg.etf_limit if self.code in ETF else 1.
        if cfg.unlimited:
            return remaining
        volume = bar[1]
        if pd.isna(volume) or not 0 <= volume < float("inf"):
            self.reason = "缺量"
            return 0
        cap = max(0, participation_cap(volume, rate) - used)
        if cap < remaining:
            self.reason = "成交量限制"
        return min(remaining, cap // self.unit * self.unit)

    def record(self):
        return {"日期": self.day, "交易组": self.group, "组键": self.key, "标的": self.requested,
                "实际标的": self.code, "方向": self.side, "数量": self.size, "开始": self.start,
                "结束": self.end, "算法": self.algo, "参与率": self.rate, "成交": self.filled,
                "快速成交": self.fast_filled, "撤销": self.size-self.filled, "成交率": self.filled/self.size,
                "状态": "全成" if self.filled == self.size else "部成撤余" if self.filled else "未成撤单",
                "预计分钟": TIMES.index(self.end)-TIMES.index(self.start)+1,
                "首笔成交": self.first_fill, "末笔成交": self.last_fill, "成交分钟数": self.fill_minutes,
                "撤单分钟": self.cancelled_at, "末次限制": self.reason if self.filled < self.size else ""}


def schedule(frame, mapping, cfg):
    groups = defaultdict(list)
    seen = set()
    for row in frame.itertuples(index=False, name=None):
        code = mapping.get(row[2], row[2])
        if code not in ETF and code not in mapping.values():
            raise ValueError(f"{row[0]} 无实际合约 {code}，请核对映射")
        unit = cfg.share_unit if code in ETF else 1
        order = Order(*row, code, unit)
        if cfg.instant:
            order.end = order.fast_end = order.start
        if order.size % unit:
            raise ValueError(f"{order.key} 数量须为拆单单位的整数倍")
        if (order.key, code) in seen:
            raise ValueError(f"{order.key} 同组存在重复实际标的 {code}")
        seen.add((order.key, code))
        groups[order.key].append(order)
    batches = []
    for key, orders in groups.items():
        etfs = [o for o in orders if o.code in ETF]
        futures = [o for o in orders if o.code not in ETF]
        if any(o.side.endswith("开") for o in futures):
            for order in orders:
                order.fast_end = min(order.fast_end, cfg.open_cutoff)
        roll = (not cfg.instant and cfg.roll_mode != "独立" and len({o.code[:2] for o in futures}) == 1
                and {o.side[-1] for o in futures} == {"开", "平"} and len({o.sign for o in futures}) == 2)
        if roll:
            futures.sort(key=lambda o: o.side.endswith("开") == (cfg.roll_mode != "先开后平"))
            batches.append(futures + etfs)
        elif cfg.sync and etfs and futures:
            if len(etfs) != 1 or any(ETF[etfs[0].code] != o.code[:2] for o in futures):
                raise ValueError(f"{key} 同步组须由同品种期货与一条 ETF 指令组成")
            batches.append(futures + etfs)
        else:
            batches.extend([o] for o in orders)
    return batches


def execute(batches, book, t, bars, cfg, used=None):
    if used is None:
        used = defaultdict(int)
    for orders in batches:
        amounts = []
        for order in orders:
            qty = order.plan(t, bars.get(order.code), used[order.code], cfg)
            if order.side.endswith("平"):
                available = book.available(order)
                if available < qty:
                    order.reason = "可平持仓不足"
                    qty = available
            amounts.append(qty)
        if (not cfg.guaranteed and len(orders) >= 2 and orders[1].code not in ETF and cfg.roll_mode in ("先平后开", "先开后平")
                and {o.side[-1] for o in orders if o.code not in ETF} == {"开", "平"}):
            if any(o.filled < o.size and o.side[-1] == orders[0].side[-1] for o in orders):
                amounts = [qty if o.side[-1] == orders[0].side[-1] else 0 for o, qty in zip(orders, amounts)]
        elif len(orders) > 2:
            # Advance the group only to a common executable whole-unit fraction.
            steps = gcd(*(o.size//o.unit for o in orders))
            count = min(qty//(o.size//steps) for qty, o in zip(amounts, orders))
            amounts = [count*(o.size//steps) for o in orders]
        elif len(orders) == 2:
            future, etf = orders
            # Largest cumulative whole-lot target supported by both legs.
            lots = min(future.filled + amounts[0], (etf.filled + amounts[1]) * future.size // etf.size)
            units = etf.size // etf.unit
            shares = ((lots * units + future.size - 1) // future.size) * etf.unit
            paired = [lots - future.filled, shares - etf.filled]
            if min(paired) <= 0:
                paired = [0, 0]
            for order, planned, actual in zip(orders, amounts, paired):
                if planned > actual:
                    order.reason = "同步进度限制"
            amounts = paired
        for order, qty in zip(orders, amounts):
            if qty:
                book.fill(order, t, bars[order.code][0], qty)
                book.capture_peak(bars)
                order.first_fill = order.first_fill or t
                order.last_fill = t
                order.fill_minutes += 1
                order.filled += qty
                if t > order.end:
                    order.fast_filled += qty
                used[order.code] += qty
