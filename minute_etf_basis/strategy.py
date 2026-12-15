"""Continuous front-month percentile signals and an offline, fill-driven simulation."""
from collections import deque
from dataclasses import dataclass, replace
from datetime import date, timedelta
import json

import numpy as np
import pandas as pd

from .app_settings import local_path, output_directory
from .backtest import Book, market_days, results
from .basis import PRODUCTS
from .decision import Policy, Position, decide
from .execution import Settings, schedule
from .liquidity import history_start, volume_profile
from .research import read_minutes
from .signals import COLUMNS, TIMES, normalize_signals


@dataclass(frozen=True)
class Strategy:
    product: str = "IF"
    spot: str = "index"
    window: int = 60
    entry: float = 15
    exit: float = 80

    def __post_init__(self):
        if self.product not in PRODUCTS or self.spot not in ("index", "etf"):
            raise ValueError("请核对组合和年化口径")
        if type(self.window) is not int or self.window < 1 or not 0 <= self.entry < self.exit <= 100:
            raise ValueError("请输入正整数窗口及递增的 0–100 分位")


def intentions(front, strategy):
    """Only one event on entering a zone. No knowledge of account size or positions."""
    s = strategy
    if not front.series.eq(s.product+"00").all():
        raise ValueError("信号仅接受对应品种的 00 连续序列")
    history = deque(maxlen=s.window)
    prior = None
    parts = []
    for day, rows in front.sort_values("minute_end").groupby("trade_date"):
        if len(rows) != len(TIMES) or tuple(rows.minute_end.dt.strftime("%H:%M")) != TIMES:
            raise ValueError(f"{day} 00 分钟网格不完整，请先补数")
        if prior != rows.anchor_date.iloc[0]:
            history.clear()
        values = rows[s.spot+"_annualized_pct"].to_numpy(dtype=float, na_value=np.nan)
        valid = np.isfinite(values)
        low = high = np.nan
        samples = np.concatenate(history) if len(history) == s.window else np.array([])
        if samples.size:
            low, high = np.percentile(samples, [s.entry, s.exit])
        flags = np.full(len(rows), np.nan)
        zone = None
        for i in np.flatnonzero(valid):
            value = values[i]
            current = 1 if value <= low and value < high else 0 if value >= high else None
            if current is not None and zone != current:
                flags[i] = current
            zone = current
        parts.append(pd.DataFrame({"日期": day, "时间": rows.minute_end.dt.strftime("%H:%M"),
                                   "期货": s.product+"00", "ETF": PRODUCTS[s.product][1][:6],
                                   "信号": flags, "年化%": values, "开仓线": low, "平仓线": high,
                                   "历史日数": len(history), "样本数": len(samples)}))
        history.append(values[valid])
        prior = day
    if not parts:
        raise ValueError("缺少 00 合约历史")
    return pd.concat(parts, ignore_index=True)


def next_sessions(root, front):
    path = local_path(root/".minute_etf_basis"/"next_session.json")
    try:
        calendar = json.loads(path.read_text(encoding="utf8"))
    except (FileNotFoundError, ValueError):
        calendar = {}
    calendar.update(dict(zip(front.anchor_date, front.trade_date)))
    return calendar


def run_strategy(root, first, last, strategy=Strategy(), policy=Policy(), settings=None, *, progress=None):
    root = output_directory(root)
    first, last = date.fromisoformat(str(first)), date.fromisoformat(str(last))
    if first > last:
        raise ValueError("开始日不能晚于结束日")
    cfg = replace(settings or Settings(), quota=policy.initial_cash, share_unit=100)
    product = strategy.product
    etf = PRODUCTS[product][1][:6]
    if progress:
        progress("准备历史窗口")
    front = read_minutes(root, product, history_start(first, strategy.window), last, "00")
    if front.empty:
        raise ValueError("缺少组合行情")
    calendar = next_sessions(root, front)
    # For old partitions, only use a later session's calendar anchor, never its prices.
    try:
        following = read_minutes(root, product, last+timedelta(days=1), last+timedelta(days=35), "00",
                                 columns=["anchor_date", "trade_date"])
        calendar.update(dict(zip(following.anchor_date, following.trade_date)))
    except FileNotFoundError:
        pass
    front = volume_profile(front)
    if progress:
        progress("计算分位线")
    signals = intentions(front, strategy)
    signals = signals.loc[signals.日期.ge(str(first))].reset_index(drop=True)
    if signals.empty:
        raise ValueError("所选日期无本地交易日")
    by_day = dict(tuple(signals.groupby("日期")))
    bars_by_day = dict(tuple(front.groupby("trade_date")))
    book = Book(cfg)
    base = policy.initial_shares
    instructions, orders, audit, holdings = [], [], [], []
    for day, mapping, stream in market_days(root, [product], str(first), str(last)):
        if progress:
            progress(day)
        bars = bars_by_day[day]
        contract = mapping[product+"00"]
        expiry = bars.expiry.iloc[0]
        tomorrow = calendar.get(day)
        pre = tomorrow == expiry or (date.fromisoformat(expiry)-date.fromisoformat(day)).days == 1
        restricted = pre or day >= expiry
        profile = bars.expected.to_numpy()
        indices = bars.index_close.to_numpy()
        events = dict(zip(by_day[day].时间, by_day[day].信号))
        batches = []
        group_number = 0
        traded = 0
        first_fill = len(book.fills)

        def on_minute(t):
            nonlocal base, group_number, traded, first_fill
            price = stream[t][etf][0]
            if base is None and pd.notna(price) and price > 0:
                base = policy.base(price)
            for fill in book.fills[first_fill:]:
                if fill["实际标的"] == etf:
                    traded = 1 if fill["方向"] == "买入" else -1
            first_fill = len(book.fills)
            force = pre and t == "14:29"
            intent = events[t]
            if pd.isna(intent) and not force:
                return
            if base is None:
                audit.append({"日期": day, "时间": t, "信号": intent, "强平": force,
                              "实际合约": contract, "处理": "暂无有效 ETF 价格，无法初始化底仓"})
                return
            pending = [o for batch in batches for o in batch if o.filled < o.size
                       and (t < o.end or (cfg.fast and t < "14:57"))]
            pos = Position(base, base+book.net(etf), book.net(contract), traded, bool(pending))
            available = pos
            if force and pending:
                # The previous session of expiry allows only reductions. Reserve
                # outstanding close quantities so the forced order cannot double them.
                def reserved(code):
                    return sum(o.sign*(o.size-o.filled) for o in pending if o.code == code)
                available = replace(pos, shares=pos.shares+reserved(etf),
                                    futures=pos.futures+reserved(contract), pending=False)
            i = TIMES.index(t)
            group = f"{group_number+1:03d}"
            decision = decide(policy, available, day=day, minute=t, contract=contract, signal=intent,
                              index_price=indices[i], etf_price=price, profile=profile, group=group,
                              restricted=restricted, force=force)
            audit.append({"日期": day, "时间": t, "信号": intent, "强平": force,
                          "实际合约": contract, "期货手数": pos.futures, "ETF实仓": pos.shares,
                          "交易组": group if decision.rows else "",
                          "处理": ("扣除在途平仓量，" if force and pending else "") + decision.reason,
                          "预计分钟": (TIMES.index(decision.rows[0][6])-i) if decision.rows else 0})
            if decision.rows:
                group_number += 1
                frame = decision.orders()
                batches.extend(schedule(frame, mapping, cfg))
                instructions.extend(decision.rows)

        book.session(day, stream, batches, on_minute)
        if base is None:
            raise ValueError("首日无有效 ETF 价格，无法初始化底仓")
        orders.extend(o.record() for batch in batches for o in batch)
        actual = base+book.net(etf)
        if not 0 <= actual <= 2*base:
            raise ValueError("底仓越界，请检查交易决策")
        residual = bool(book.net(contract) or actual != base)
        holdings.append({"日期": day, "组合": product+"00 / "+etf, "实际合约": contract,
                         "期货手数": book.net(contract), "ETF底仓": base, "ETF实仓": actual,
                         "ETF偏离": actual-base, "临期禁开": restricted, "临期未清": restricted and residual,
                         "下个交易日": tomorrow or "无日历，按自然日检查",
                         **{k: book.daily[-1][k] for k in ("期货损益", "ETF损益", "净损益", "收盘敞口")}})
    data = pd.DataFrame(instructions, columns=COLUMNS)
    result = results(book, orders, normalize_signals(data) if len(data) else data)
    result["组合"] = pd.DataFrame(holdings)
    result["初步信号"] = signals[["日期", "时间", "期货", "ETF", "信号"]]
    result["分位"] = signals.drop_duplicates("日期")[["日期", "历史日数", "样本数", "开仓线", "平仓线"]]
    result["决策"] = pd.DataFrame(audit, columns="日期 时间 信号 强平 实际合约 期货手数 ETF实仓 交易组 处理 预计分钟".split())
    result["参数"] = pd.DataFrame([{
        "版本": "v1", "开始日": str(first), "结束日": str(last), "行数": len(data),
        "组数": len(data[["日期", "交易组"]].drop_duplicates()),
        "委托手数": data.loc[data.标的.ne(etf), "数量"].sum(),
        "委托份额": data.loc[data.标的.eq(etf), "数量"].sum(),
        **vars(cfg), **vars(policy), **vars(strategy),
    }])
    return result
