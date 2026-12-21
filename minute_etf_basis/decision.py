"""Pure portfolio decision logic. No account, broker, file or GUI dependencies."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP, ROUND_CEILING
from math import isfinite

import pandas as pd

from .basis import PRODUCTS
from .execution import MULTIPLIER
from .liquidity import estimate
from .signals import COLUMNS, TIMES, normalize_signals


@dataclass(frozen=True)
class Policy:
    initial_cash: float = 100_000_000
    initial_shares: int | None = None
    order_cash: float = 100_000_000
    lots: int | None = None
    fraction: float = 1.
    reduce: float = 1.
    add: bool = True
    forecast_rate: float = .33
    open_algo: str = "TWAP"
    close_algo: str = "TWAP"
    open_rate: float = .10
    close_rate: float = .10
    open_minutes: int = 10
    close_minutes: int = 10
    no_open_days: int = 2
    force_days: int = 1
    force_time: str = "14:30"
    min_ratio: float = 0.
    max_ratio: float = 2.
    balance_rate: float = .30
    batch_by_base: bool = False
    open_start: str = "09:32"
    open_end: str = "15:00"
    follow: str = "有限跟随"
    reversal: str = "按比例"
    roll: str = "同步"
    long_limit: float | None = None
    short_limit: float | None = None
    forbid_mixed: bool = False
    min_net: float | None = None
    cooldown: int = 0
    daily_count: int = 0
    daily_ratio: float = 0.
    opportunity_minutes: int | None = 10  # None only for replay of frozen pre-window policies
    volume_days: int = 30
    ignore_opportunity: bool = False

    def __post_init__(self):
        if self.opportunity_minutes is not None and (
                type(self.opportunity_minutes) is not int or not 1 <= self.opportunity_minutes <= 240):
            raise ValueError("交易机会窗口须为 1–240 个交易分钟")
        if type(self.volume_days) is not int or not 1 <= self.volume_days <= 3000:
            raise ValueError("同期历史窗口须为 1–3000 个交易日")
        if (self.follow not in ("完全跟随", "有限跟随", "完全不跟随")
                or self.reversal not in ("按比例", "先全平", "直接反转")
                or self.roll not in ("同步", "先平后开", "先开后平", "独立")):
            raise ValueError("未知持仓跟随、反向或换月模式")
        for value, bound in ((self.long_limit, 1-self.min_ratio), (self.short_limit, self.max_ratio-1)):
            if value is not None and not 0 <= value <= bound+1e-12:
                raise ValueError("期货额度只能收紧")
        if (any(type(v) is not int or v < 0 for v in (self.cooldown, self.daily_count))
                or not isfinite(self.daily_ratio) or self.daily_ratio < 0
                or self.min_net is not None and not isfinite(self.min_net)):
            raise ValueError("频率或成本门槛无效")
        if self.open_start not in TIMES or self.open_end not in TIMES or self.open_start > self.open_end:
            raise ValueError("开仓时段须为有序的交易分钟")
        if (type(self.no_open_days) is not int or type(self.force_days) is not int
                or not 1 <= self.force_days <= self.no_open_days):
            raise ValueError("提前交易日须为正整数，禁开天数不能小于强平天数")
        if self.force_time not in TIMES[1:]:
            raise ValueError("强平起始须为 09:32 至 15:00 的交易分钟，须留出前一决策分钟")
        if not (0 <= self.min_ratio <= 1 <= self.max_ratio and isfinite(self.max_ratio)):
            raise ValueError("ETF 持仓比例须满足 0 ≤ 最低 ≤ 100% ≤ 最高")
        if not 0 < self.balance_rate <= 1:
            raise ValueError("期货配平参与率须大于 0 且不超过 100%")
        if any(not isfinite(x) or x <= 0 for x in (self.initial_cash, self.order_cash)):
            raise ValueError("底仓和单次金额须大于零")
        if self.initial_shares is not None and (type(self.initial_shares) is not int
                or self.initial_shares <= 0):
            raise ValueError("初始底仓须为正整数份")
        if self.lots is not None and (type(self.lots) is not int or self.lots < 1):
            raise ValueError("固定手数须为正整数")
        if any(not 0 < n <= 1 for n in (self.fraction, self.reduce, self.forecast_rate)):
            raise ValueError("信号比例、减仓比例、预计参与率须大于 0 且不超过 100%")
        if not all(0 <= r <= 1 for r in (self.open_rate, self.close_rate)):
            raise ValueError("GPercent 参与率须为 0% 至 100%")
        if any(a not in ("TWAP", "GPercent") for a in (self.open_algo, self.close_algo)):
            raise ValueError("执行算法无效")
        if any(type(n) is not int or not 1 <= n <= 240 for n in (self.open_minutes, self.close_minutes)):
            raise ValueError("交易分钟数须在 1 至 240 之间")

    def bounds(self, base):
        lower = Decimal(base)*Decimal(str(self.min_ratio))
        return int(lower.to_integral_value(rounding=ROUND_CEILING)), int(Decimal(base)*Decimal(str(self.max_ratio)))

    def base(self, price):
        if self.initial_shares is not None:
            return self.initial_shares
        shares = round_shares(Decimal(str(self.initial_cash)) / Decimal(str(price)))
        if shares <= 0:
            raise ValueError("底仓金额不足 100 份")
        return shares


def round_shares(quantity):
    return int((Decimal(str(quantity)) / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))*100


@dataclass(frozen=True)
class Position:
    base: int
    shares: int  # Actual ETF inventory, including the original holding.
    futures: int  # Signed lots in the specified actual contract.
    traded: int = 0  # ETF direction today: +1 bought, -1 sold, 0 neither.
    pending: bool = False


@dataclass(frozen=True)
class Decision:
    rows: tuple = ()
    reason: str = ""

    def orders(self):
        data = pd.DataFrame(self.rows, columns=COLUMNS)
        return normalize_signals(data) if self.rows else data


def decide(policy, position, *, day, minute, contract, signal, index_price, etf_price,
           profile, group, restricted=False, force=False, instant=False, target_lots=None):
    """Evaluate after minute close. Supply a snapshot of confirmed fills and open orders."""
    p = position
    root = contract[:2]
    etf = PRODUCTS[root][1][:6]
    if not (0 <= p.shares and p.base > 0 and p.traded in (-1, 0, 1)
            and (p.shares-p.base) % 100 == 0):
        raise ValueError("ETF 实际持仓或日内方向异常")
    if force:
        signal = 0
    if pd.isna(signal):
        return Decision(reason="无信号")
    if signal not in (-1, 0, 1):
        raise ValueError("未知初步信号")
    # A pre-open risk order can use only carried quantities and historical volume.
    start = 0 if force and minute is None else TIMES.index(minute)+int(not instant)
    if start >= len(TIMES):
        return Decision(reason="当日已收盘")
    if p.pending:
        return Decision(reason="已有在途订单")
    deviation = p.shares-p.base
    direction = (1 if p.futures > 0 else -1) if p.futures else (
        -1 if deviation > 0 else 1 if deviation < 0 else 0)
    closing = signal == 0 or signal*direction < 0
    if closing:
        if not direction:
            return Decision(reason="已回到底仓")
        # A reverse signal can at most return to neutral, never cross it in one step.
        ratio = 1. if force else policy.reduce if signal == 0 else policy.fraction
        target = Decimal(abs(p.futures)) * Decimal(str(ratio))
        lots = max(1, int(target.to_integral_value(rounding=ROUND_HALF_UP))) if p.futures else 0
        if target_lots is not None:
            lots = min(abs(p.futures), abs(p.futures-target_lots))
        shares = (Decimal(abs(deviation) * lots) / abs(p.futures) if p.futures
                  else Decimal(abs(deviation)) * Decimal(str(ratio)))
        qty = min(abs(deviation), max(100, round_shares(shares))) if deviation else 0
        side = "卖平" if p.futures > 0 else "买平"
        move = -1 if deviation > 0 else 1 if deviation < 0 else direction
        algo, rate, minutes = policy.close_algo, policy.close_rate, policy.close_minutes
    else:
        if not policy.open_start <= TIMES[start] <= policy.open_end:
            return Decision(reason="不在开仓时段")
        if restricted:
            return Decision(reason="临期禁止开仓或加仓")
        if direction and not policy.add and target_lots is None:
            return Decision(reason="已有同向仓位")
        if any(pd.isna(v) or not 0 < v < float("inf") for v in (index_price, etf_price)):
            return Decision(reason="缺指数或 ETF 价格")
        move = -int(signal)
        lower, upper = policy.bounds(p.base)
        room = p.shares-lower if move < 0 else upper-p.shares
        limit = p.base-lower if move < 0 else upper-p.base
        if room <= 0:
            return Decision(reason="ETF 持仓比例限制，拦截反向或超限开仓")
        nominal = Decimal(str(index_price)) * MULTIPLIER[root]
        per_lot = nominal / Decimal(str(etf_price))
        if policy.batch_by_base:
            lots = int(Decimal(p.base) * Decimal(str(policy.fraction)) * Decimal(str(etf_price)) / nominal)
            if not lots:
                return Decision(reason="每批底仓份额不足一手")
        else:
            target = policy.lots or Decimal(str(policy.order_cash))/nominal
            lots = int(Decimal(target)*Decimal(str(policy.fraction)))
        # Both limits matter after independent partial fills.
        def capacity(shares):
            # Exactly halfway rounds upward and would exceed available shares.
            return int(((shares+50)/per_lot).to_integral_value(rounding=ROUND_CEILING))-1

        if target_lots is not None:
            lots = max(0, (target_lots-p.futures)*signal)
            lots = int(lots)
        lots = min(lots, capacity(room//100*100), capacity(limit//100*100)-abs(p.futures))
        if lots < 1:
            return Decision(reason="额度或可用底仓不足一手")
        qty = round_shares(per_lot*lots)
        if not 0 < qty <= room:
            return Decision(reason="ETF 可用份额不足")
        side = "买开" if signal == 1 else "卖开"
        algo, rate, minutes = policy.open_algo, policy.open_rate, policy.open_minutes
    if qty and p.traded and move != p.traded:
        return Decision(reason="ETF 日内反向，两腿作废")
    if algo == "TWAP":
        end, reason = estimate(profile, start, qty, policy.forecast_rate, minutes)
        rate = None
    else:
        end, reason = min(len(TIMES)-1, start+minutes-1), "GPercent"
    if instant:
        end, reason = start, "信号分钟成交"
    if not closing and TIMES[end] > policy.open_end:
        end = TIMES.index(policy.open_end)
        reason += "，截至开仓截止"
    rows = []
    for code, action, size in ((contract.removesuffix(".CFE"), side, lots),
                               (etf, "买入" if move > 0 else "卖出", qty)):
        if size:
            rows.append((day, group, code, action, size, TIMES[start], TIMES[end], algo, rate))
    return Decision(tuple(rows), reason)


def balance(policy, pos, day, minute, contract, index_price, price, group, restricted):
    """Hedge only the confirmed ETF deviation after cancelling unfilled quantities."""
    if any(pd.isna(x) or not 0 < x < float("inf") for x in (price, index_price)):
        return Decision(reason="缺价，无法配平")
    target = Decimal(pos.base-pos.shares)*Decimal(str(price)) / (
        Decimal(str(index_price))*MULTIPLIER[contract[:2]])
    lots = int(target.to_integral_value(rounding=ROUND_HALF_UP))
    if pos.futures*lots < 0:
        lots = 0
    delta = lots-pos.futures
    if not delta:
        return Decision(reason="已按整手配平")
    opening = abs(lots) > abs(pos.futures)
    if opening and restricted:
        return Decision(reason="禁开期间无法补开期货")
    if minute == TIMES[-1]:
        return Decision(reason="收盘未配平")
    side = ("买" if delta > 0 else "卖")+("开" if opening else "平")
    row = (day, group, contract, side, abs(delta), TIMES[TIMES.index(minute)+1],
           TIMES[-1], "GPercent", policy.balance_rate)
    return Decision((row,), "期货配平")
