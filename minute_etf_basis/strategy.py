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
from .decision import Policy, Position, balance, decide
from .execution import Settings
from .opportunity import Opportunities
from .liquidity import history_start, volume_profile
from .research import read_minutes
from .sessions import interval_info, resolve
from .signals import COLUMNS, TIMES, INTENT_COLUMNS, normalize_intents, normalize_signals


TRIGGERS = ("成交确认", "原始穿越", "持续条件")


@dataclass(frozen=True)
class Strategy:
    product: str = "IF"
    spot: str = "index"
    window: int = 60
    entry: float = 15
    exit: float = 80
    trigger: str = TRIGGERS[0]

    def __post_init__(self):
        if self.trigger not in TRIGGERS:
            raise ValueError("未知触发模式")
        if self.product not in PRODUCTS or self.spot not in ("index", "etf"):
            raise ValueError("请核对组合和年化口径")
        if type(self.window) is not int or self.window < 1 or not 0 <= self.entry < self.exit <= 100:
            raise ValueError("请输入正整数窗口及递增的 0–100 分位")


@dataclass(frozen=True)
class BatchStrategy:
    product: str
    window: int
    entry: float
    exit: float
    open_start: str
    open_end: str
    sell_entry: float = 85
    sell_exit: float = 20
    sell_stream: bool = False
    spot: str = "index"

    def __post_init__(self):
        if self.product not in PRODUCTS or self.spot != "index" or type(self.window) is not int or self.window < 1:
            raise ValueError("请核对组合和窗口")
        if not (0 <= self.entry < self.exit <= 100 and 0 <= self.sell_exit < self.sell_entry <= 100
                and self.entry < self.sell_entry):
            raise ValueError("分位须在 0–100，买开低于买平和卖开，卖平低于卖开")
        if self.open_start not in TIMES or self.open_end not in TIMES or self.open_end < max("09:32", self.open_start):
            raise ValueError("开仓时段须为交易分钟，首笔最早 09:32 执行")


def intentions(front, strategy):
    """Only one event on entering a zone. No knowledge of account size or positions."""
    s = strategy
    staged = isinstance(s, BatchStrategy)
    if not front.series.eq(s.product+"00").all():
        raise ValueError("信号仅接受对应品种的 00 连续序列")
    selling = staged and s.sell_stream
    levels = (s.sell_entry, s.sell_exit) if selling else (s.entry, s.exit)
    history = deque(maxlen=s.window)
    prior = None
    parts = []
    for day, rows in front.sort_values("minute_end").groupby("trade_date"):
        if len(rows) != len(TIMES) or tuple(rows.minute_end.dt.strftime("%H:%M")) != TIMES:
            raise ValueError(f"{day} 00 分钟网格不完整，请先补数")
        if prior != rows.anchor_date.iloc[0]:
            history.clear()
        values = rows[s.spot+"_annualized_pct"].to_numpy(dtype=float, na_value=np.nan)
        if staged:
            values = -values  # Ledger convention: spot minus future.
        valid = np.isfinite(values)
        entry_line = exit_line = np.nan
        samples = np.concatenate(history) if len(history) == s.window else np.array([])
        if samples.size:
            entry_line, exit_line = np.percentile(samples, levels)
        flags = np.full(len(rows), np.nan)
        condition = flags.copy()
        rank = flags.copy()
        if samples.size:
            rank[valid] = np.searchsorted(np.sort(samples), values[valid], side="right")*100/len(samples)
        zone = None
        for i in np.flatnonzero(valid):
            value = values[i]
            opening = value >= entry_line if selling else value <= entry_line
            closing = value <= exit_line if selling else value >= exit_line
            if staged and (i+1 == len(TIMES) or not s.open_start <= TIMES[i+1] <= s.open_end):
                opening = False
            current = None
            if closing:
                current = 0
            elif opening:
                current = -1 if staged and not selling else 1
            if current is not None:
                condition[i] = current
            if current is not None and zone != current:
                flags[i] = current
            zone = current
        parts.append(pd.DataFrame({"日期": day, "时间": rows.minute_end.dt.strftime("%H:%M"),
                                   "期货": s.product+"00", "ETF": PRODUCTS[s.product][1][:6],
                                   "信号": flags, "条件": condition, "当前分位%": rank, "年化%": values, "开仓线": entry_line, "平仓线": exit_line,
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


def session_calendar(root, front, product, last):
    calendar = next_sessions(root, front)
    # For old partitions, only use a later session's calendar anchor, never its prices.
    try:
        following = read_minutes(root, product, last+timedelta(days=1), last+timedelta(days=35), "00",
                                 columns=["anchor_date", "trade_date"])
        calendar.update(dict(zip(following.anchor_date, following.trade_date)))
    except FileNotFoundError:
        pass
    return calendar


def restrictions(calendar, day, expiry, policy):
    """Walk confirmed session links only. Expiry is itself a known trading day."""
    if day > expiry:
        raise ValueError(f"{day} 的 00 映射已过期，到期日 {expiry}，请检查合约表")
    cursor, distance = day, 0
    while cursor < expiry and distance < policy.no_open_days:
        following = calendar.get(cursor)
        if not following:
            if date.fromisoformat(cursor) + timedelta(days=1) != date.fromisoformat(expiry):
                return False, True, "日历不足"
            following = expiry
        if not cursor < following <= expiry:
            raise ValueError(f"{cursor} 下一交易日 {following} 与到期日 {expiry} 冲突，请检查映射和日历")
        cursor = following
        distance += 1
    if cursor != expiry:
        return False, False, "正常"
    return 0 < distance <= policy.force_days, True, f"T-{distance}" if distance else "到期日"


def force_minute(policy):
    return TIMES[TIMES.index(policy.force_time)-1]


def generate(root, first, last, strategy):
    requested = first, last
    first, last = date.fromisoformat(first), date.fromisoformat(last)
    if first > last:
        raise ValueError("开始日不能晚于结束日")
    front = read_minutes(output_directory(root), strategy.product, history_start(first, strategy.window), last, "00")
    first, last = resolve(front, first, last, strategy.product, strategy.window)
    frame = intentions(front, strategy)
    frame = frame.loc[frame.日期.ge(str(first))].reset_index(drop=True)
    if frame.empty:
        raise ValueError("所选日期无本地交易日")
    frame.attrs.update(interval_info(*requested, first, last))
    if isinstance(strategy, Strategy):
        frame.attrs["分位配置"] = vars(strategy).copy()
    return frame[INTENT_COLUMNS], thresholds(frame)


def thresholds(frame):
    return frame.drop_duplicates("日期")[["日期", "历史日数", "样本数", "开仓线", "平仓线"]]


def attach_conditions(signals, front, config):
    # Only known producers carry the trigger configuration. Never forward-fill arbitrary CSV events.
    info = intentions(front, config)
    if signals.attrs.get("反向分位"):
        info["条件"] = info.条件.map({0: -1, 1: 0})
    data = signals.merge(info.drop(columns=["信号","期货","ETF"]),on=["日期","时间"],
                         how="left",validate="one_to_one")
    data.attrs = {k:v for k,v in signals.attrs.items() if k!="分位配置"}
    data.attrs.update(触发模式=config.trigger,窗口=config.window,低分位=config.entry,
                      高分位=config.exit,分位口径=config.spot)
    return data


def run_intents(root, data, policy=Policy(), settings=None, *, through=None, progress=None, sell_signals=None):
    signals = normalize_intents(data)
    last = through or signals.日期.iloc[-1]
    if last < signals.日期.iloc[-1]:
        raise ValueError("估值结束日早于末条初步信号")
    if through and through != signals.日期.iloc[-1]:
        product = signals.期货.iloc[0][:2]
        start = signals.日期.iloc[-1]
        _, last = resolve(read_minutes(root, product, start, through, "00"), start, through, product)
    if (len(signals.columns) > 5 or not signals.期货.str.endswith("00").all()
            or any(getattr(policy, k) != getattr(Policy(), k) for k in
                   ("follow", "roll", "reversal", "long_limit", "short_limit", "forbid_mixed",
                    "min_net", "cooldown", "daily_count", "daily_ratio"))):
        from .trading.simulate import simulate
        if sell_signals is not None:
            raise ValueError("旧版双侧脚本请沿用原交易参数或改用新版阶梯脚本")
        if "分位配置" in signals.attrs:
            config = Strategy(**signals.attrs["分位配置"])
            front = read_minutes(root,config.product,history_start(date.fromisoformat(signals.日期.iloc[0]),
                                 config.window), last, "00")
            signals = attach_conditions(signals,front,config)
        return simulate(root, signals, last, policy, settings, progress)
    result = run_strategy(root, signals.日期.iloc[0], last, None, policy, settings,
                          progress=progress, imported=signals, sell_signals=sell_signals)
    if "日期调整" in signals.attrs:
        period = interval_info(signals.attrs["请求起始日"], signals.attrs["请求结束日"],
                               signals.日期.iloc[0], signals.日期.iloc[-1])
        result["参数"] = result["参数"].assign(**period)
    return result


def run_strategy(root, first, last, strategy=Strategy(), policy=Policy(), settings=None, *, progress=None, imported=None, sell_signals=None):
    root = output_directory(root)
    first, last = date.fromisoformat(str(first)), date.fromisoformat(str(last))
    if first > last:
        raise ValueError("开始日不能晚于结束日")
    cfg = replace(settings or Settings(), quota=policy.initial_cash, share_unit=100, open_cutoff=policy.open_end)
    if cfg.full_position:
        policy = replace(policy, batch_by_base=True, fraction=1., reduce=1., lots=None)
    product = strategy.product if imported is None else imported.期货.iloc[0][:2]
    etf = PRODUCTS[product][1][:6]
    if progress:
        progress("准备历史窗口")
    config = strategy if isinstance(strategy, Strategy) else None
    if imported is not None and "分位配置" in imported.attrs:
        config = Strategy(**imported.attrs["分位配置"])
    window = strategy.window if imported is None else config.window if config else 30
    front = read_minutes(root, product, history_start(first, max(window, policy.volume_days)), last, "00")
    if front.empty:
        raise ValueError("缺少组合行情")
    requested = first, last
    if imported is None:
        a, b = resolve(front, first, last, product, strategy.window)
        first, last = date.fromisoformat(a), date.fromisoformat(b)
    calendar = session_calendar(root, front, product, last)
    windows = []
    front = volume_profile(front, policy.volume_days)
    if imported is None:
        if progress:
            progress("计算分位线")
        if isinstance(strategy, BatchStrategy):
            policy = replace(policy, batch_by_base=True, open_start=strategy.open_start, open_end=strategy.open_end)
            cfg = replace(cfg, open_cutoff=policy.open_end)
            signals = intentions(front, replace(strategy, sell_stream=False))
            other = intentions(front, replace(strategy, sell_stream=True))
            sell_signals = other.loc[other.日期.ge(str(first)), INTENT_COLUMNS]
        else:
            signals = intentions(front, strategy)
    else:
        missing = (set(imported.日期) | {str(last)}) - set(front.trade_date)
        if missing:
            raise ValueError("初步信号或估值日缺行情 " + ", ".join(sorted(missing)))
        signals = imported
        if config:
            signals = attach_conditions(imported,front,config)
    signals = signals.loc[signals.日期.ge(str(first))].reset_index(drop=True)
    if signals.empty:
        raise ValueError("所选日期无本地交易日")
    if sell_signals is not None:
        sell_signals = normalize_intents(sell_signals)
        if not sell_signals[INTENT_COLUMNS[:-1]].equals(signals[INTENT_COLUMNS[:-1]]):
            raise ValueError("买卖信号分钟或组合不匹配")
        signals["卖侧"] = sell_signals.信号
    by_day = dict(tuple(signals.groupby("日期")))
    resolved = dict.fromkeys(zip(signals.日期, signals.时间), np.nan) if sell_signals is not None else None
    bars_by_day = dict(tuple(front.groupby("trade_date")))
    book = Book(cfg)
    base = policy.initial_shares
    instructions, orders, audit, holdings = [], [], [], []
    for day, mapping, stream in market_days(root, [product], str(first), str(last)):
        if progress:
            progress(day)
        bars = bars_by_day[day]
        contract = mapping[product+"00"]
        if bars.contract.str.removesuffix(".CFE").ne(contract).any() or bars.expiry.nunique() != 1:
            raise ValueError(f"{day} {product}00 实际合约或到期日不一致，请检查行情映射")
        if holdings and holdings[-1]["实际合约"] != contract:
            previous = holdings[-1]
            if previous["期货手数"] or previous["ETF偏离"]:
                raise ValueError(f"{day} 00 已切换为 {contract}，上日 {previous['实际合约']} "
                                 f"仍有 {previous['期货手数']} 手、ETF 偏离 {previous['ETF偏离']} 份，"
                                 "请复核换月映射和未成交订单")
        expiry = bars.expiry.iloc[0]
        pre, restricted, stage = restrictions(calendar, day, expiry, policy)
        trigger = policy.force_time if cfg.instant else force_minute(policy)
        opportunity = Opportunities(policy, bars, windows)
        profile = bars.expected.to_numpy()
        indices = bars.index_close.to_numpy()
        if tuple(bars.minute_end.dt.strftime("%H:%M")) != TIMES:
            raise ValueError(f"{day} 分钟行情不完整")
        events = dict(zip(by_day[day].时间, by_day[day].信号)) if day in by_day else {}
        mode = config.trigger if config else "原始穿越"
        conditions = dict(zip(by_day[day].时间,by_day[day].条件)) if config and day in by_day else {}
        target = None
        dual = sell_signals is not None and day in by_day
        if dual:
            sell = dict(zip(by_day[day].时间, by_day[day].卖侧))
        watch, opening, held = [], 0, 0
        batches = []
        group_number = 0
        traded = 0
        first_fill = len(book.fills)

        def continue_expiry(previous=None):
            """Schedule carried risk before 09:31, then retry only expired remainders."""
            nonlocal group_number
            if base is None or not (book.net(contract) or book.net(etf)):
                return
            if opportunity.busy(previous, False):
                return
            if previous is not None and any(
                    o.filled < o.size and (previous < o.end or (cfg.fast and previous < o.fast_end))
                    for batch in batches for o in batch):
                return
            pos = Position(base, base+book.net(etf), book.net(contract), traded)
            group = f"{group_number+1:03d}"
            plan = decide(policy, pos, day=day, minute=previous, contract=contract, signal=0,
                          index_price=None, etf_price=None, profile=profile, group=group, force=True)
            plan = opportunity.limit(plan, stream[previous][etf][0] if previous else None)
            if plan.rows:
                group_number += 1
                batches.extend(opportunity.schedule(plan.orders(), mapping, cfg))
                instructions.extend(plan.rows)
                audit.append({"日期": day, "时间": previous or "盘前", "信号": np.nan, "强平": True,
                              "实际合约": contract, "期货手数": pos.futures, "ETF实仓": pos.shares,
                              "交易组": group, "处理": "到期续平，"+plan.reason,
                              "预计分钟": TIMES.index(plan.rows[0][6])-TIMES.index(plan.rows[0][5])+1})

        def on_minute(t):
            nonlocal base, group_number, traded, first_fill
            nonlocal watch, opening, held, target
            price = stream[t][etf][0]
            if base is None and pd.notna(price) and price > 0:
                base = policy.base(price)
            for fill in book.fills[first_fill:]:
                if fill["实际标的"] == etf:
                    traded = 1 if fill["方向"] == "买入" else -1
            first_fill = len(book.fills)
            if day == expiry:
                if t != TIMES[-1]:
                    continue_expiry(t)
                return
            force = pre and (t == trigger or policy.opportunity_minutes is not None and t > trigger and bool(book.net(contract) or book.net(etf)))
            edge = events.get(t, np.nan)
            intent = edge if mode == "原始穿越" else conditions.get(t, np.nan)
            if pd.isna(intent) or pd.notna(edge):
                target = None
            if force:
                target = None
            if mode == "成交确认" and target is not None and not force:
                if book.net(contract) == target and (target or not book.net(etf)):
                    intent = np.nan
            if watch and all(o.filled == o.size for o in watch):
                watch = []
            if dual:
                other = sell.get(t, np.nan)
                net = book.net(contract) or -book.net(etf)
                side = held if watch else np.sign(net)
                if not side:
                    intent = -1 if intent == -1 else 1 if other == 1 else np.nan
                elif side > 0:
                    intent = -1 if watch and opening and intent == -1 else other
                elif watch and opening and other == 1:
                    intent = 1
                resolved[day, t] = intent
            if pd.isna(intent) and not force and not watch:
                return
            if base is None:
                audit.append({"日期": day, "时间": t, "信号": intent, "强平": force,
                              "实际合约": contract, "处理": "暂无有效 ETF 价格，无法初始化底仓"})
                return
            pending = [o for batch in batches for o in batch if not o.cancelled_at and o.filled < o.size
                       and (t < o.end or (cfg.fast and t < o.fast_end))]
            pos = Position(base, base+book.net(etf), book.net(contract), traded, bool(pending))
            cancelled = ""
            if force:
                watch = []
            if watch:
                active = any(o in pending for o in watch)
                changed = pd.notna(intent) and (intent != opening if opening else intent == held)
                if mode != "原始穿越" and pd.isna(conditions.get(t, np.nan)) and not force:
                    changed = True
                if active and not changed and mode != "原始穿越" and not force:
                    return
                if not active or (changed and not force):
                    if active:
                        cancelled = "信号变化撤单"
                        for o in watch:
                            if o.filled < o.size:
                                o.cancelled_at, o.reason = t, cancelled
                        pending = [o for o in pending if not o.cancelled_at]
                        pos = replace(pos, pending=bool(pending))
                    elif any(o.filled for o in watch) and not force and not (
                            mode != "原始穿越" and cfg.sync and pd.notna(intent) and not changed):
                        cancelled = "窗口结束"
                    watch = []
            if pd.isna(intent) and not force and not cancelled:
                return
            if not cancelled and opportunity.busy(t, cfg.instant):
                return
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
            if cancelled:
                decision = balance(policy, pos, day, t, contract, indices[i], price, group, restricted)
                reason = cancelled+"，"+decision.reason
            else:
                if mode == "成交确认" and not force and pd.isna(edge):
                    if (intent == 0 and not pos.futures and pos.shares == base) or restricted and intent and not pos.futures:
                        return
                decision = decide(policy, available, day=day, minute=t, contract=contract, signal=intent,
                                  index_price=indices[i], etf_price=price, profile=profile, group=group,
                                  restricted=restricted, force=force, instant=cfg.instant,
                                  target_lots=target if mode == "成交确认" else None)
                if mode == "成交确认" and not force and target is None and decision.rows:
                    target = pos.futures + sum(r[4] if r[3].startswith("买") else -r[4]
                                               for r in decision.rows if r[2] == contract)
                decision = opportunity.limit(decision, price)
                reason = decision.reason
            if stage == "日历不足" and reason == "临期禁止开仓或加仓":
                reason = "日历不足，暂停开仓或加仓"
            if mode == "成交确认" and not decision.rows and not force and pd.isna(edge) and audit and (
                    audit[-1]["日期"] == day and audit[-1]["处理"] == reason):
                return
            audit.append({"日期": day, "时间": t, "信号": intent, "强平": force,
                          "实际合约": contract, "期货手数": pos.futures, "ETF实仓": pos.shares,
                          "交易组": group if decision.rows else "",
                          "处理": ("扣除在途平仓量，" if force and pending else "") + reason,
                          "预计分钟": (TIMES.index(decision.rows[0][6])-TIMES.index(decision.rows[0][5])+1) if decision.rows else 0})
            if decision.rows:
                group_number += 1
                frame = decision.orders()
                scheduled = opportunity.schedule(frame, mapping, cfg)
                batches.extend(scheduled)
                if not force and not cancelled:
                    watch = [o for batch in scheduled for o in batch]
                    opening = int(intent) if any(o.side.endswith("开") for o in watch) else 0
                    held = opening or np.sign(pos.futures or base-pos.shares)
                instructions.extend(decision.rows)

        if day == expiry:
            continue_expiry()
        book.session(day, stream, batches, on_minute)
        if base is None:
            raise ValueError("首日无有效 ETF 价格，无法初始化底仓")
        day_orders = [o.record() for batch in batches for o in batch]
        orders.extend(day_orders)
        futures = [o for o in day_orders if o["实际标的"] == contract]
        actual = base+book.net(etf)
        lower, upper = policy.bounds(base)
        if not lower <= actual <= upper:
            raise ValueError("底仓越界，请检查交易决策")
        residual = bool(book.net(contract) or actual != base)
        if day == expiry and residual:
            code, unit = (contract, "手") if book.net(contract) else (etf, "份")
            last_order = next((o for o in reversed(orders) if o["实际标的"] == code), None)
            detail = (f"最近 {code} 单 {last_order['组键']} {last_order['方向']} "
                      f"成交 {last_order['成交']}/{last_order['数量']} {unit} {last_order['末次限制']}".strip()
                      if last_order else "无委托")
            raise ValueError(f"{day} 15:00 {contract} 到期未清，期货 {book.net(contract)} 手，"
                             f"ETF 偏离 {actual-base} 份。{detail}。请核对强平、同步及成交量，停止跨月估值。")
        holdings.append({"日期": day, "组合": product+"00 / "+etf, "实际合约": contract,
                         "到期日": expiry, "临期阶段": stage,
                         "期货手数": book.net(contract), "ETF底仓": base, "ETF实仓": actual,
                         "ETF偏离": actual-base, "ETF份额使用率": abs(actual-base)/base if base else None, "零头寸": not residual,
                         "当日开仓手数": sum(o["成交"] for o in futures if o["方向"].endswith("开")),
                         "当日平仓手数": sum(o["成交"] for o in futures if o["方向"].endswith("平")),
                         "当日撤余手数": sum(o["撤销"] for o in futures),
                         "撤余原因": "、".join(dict.fromkeys(o["末次限制"] for o in day_orders if o["撤销"])),
                         "临期禁开": restricted, "临期未清": pre and residual,
                         "下个交易日": calendar.get(day) or "无日历",
                         **{k: book.daily[-1][k] for k in ("期货损益", "ETF损益", "分红损益", "净损益", "收盘敞口")}})
    data = pd.DataFrame(instructions, columns=COLUMNS)
    result = results(book, orders, normalize_signals(data) if len(data) else data)
    result["机会窗口"] = pd.DataFrame(windows)
    result["组合"] = pd.DataFrame(holdings)
    if resolved is not None:
        signals["信号"] = [resolved[d, t] for d, t in zip(signals.日期, signals.时间)]
    result["初步信号"] = signals[INTENT_COLUMNS]
    if imported is None or config:
        result["分位"] = thresholds(signals)
    result["决策"] = pd.DataFrame(audit, columns="日期 时间 信号 强平 实际合约 期货手数 ETF实仓 交易组 处理 预计分钟".split())
    result["参数"] = pd.DataFrame([{
        "版本": "v1", "开始日": str(first), "结束日": str(last), "行数": len(data),
        **interval_info(*requested, first, last),
        "组数": len(data[["日期", "交易组"]].drop_duplicates()),
        "委托手数": data.loc[data.标的.ne(etf), "数量"].sum(),
        "委托份额": data.loc[data.标的.eq(etf), "数量"].sum(),
        **vars(cfg), **vars(policy), **(vars(strategy) if imported is None else {"product": product, "来源": "初步信号"}),
    }])
    if config:
        result["参数"] = result["参数"].assign(触发模式=config.trigger, 窗口=config.window,
                                              低分位=config.entry, 高分位=config.exit, 分位口径=config.spot)
        review = signals[["日期","时间","信号","条件","年化%","当前分位%","开仓线","平仓线"]].rename(
            columns={"信号":"穿越信号"})
        result["分位复核"] = review
        result["决策"] = result["决策"].merge(review,how="left",on=["日期","时间"])
    from .benchmark import attach
    return attach(root,product,result)


SNAPSHOT = "实际合约 ETF底仓 ETF实仓 期货手数 日内方向 在途".split()


def snapshot(frame):
    """Adapter boundary for a confirmed single-contract inventory snapshot."""
    if list(frame.columns) != SNAPSHOT or len(frame) != 1:
        raise ValueError("请按持仓模板提供一行快照")
    contract, base, shares, lots, traded, pending = frame.iloc[0]
    if str(pending) not in ("0", "1"):
        raise ValueError("在途只允许 0 或 1")
    pos = Position(int(str(base)), int(str(shares)), int(str(lots)), int(str(traded)), bool(int(pending)))
    return str(contract).strip().upper().removesuffix(".CFE"), pos


def decide_at(root, row, policy, contract, position, instant=False):
    root = output_directory(root)
    day, t, product = row.日期, row.时间, row.期货[:2]
    target = date.fromisoformat(day)
    front = read_minutes(root, product, history_start(target, policy.volume_days), target, "00")
    bars = volume_profile(front, policy.volume_days)
    bars = bars.loc[bars.trade_date.eq(day)]
    if tuple(bars.minute_end.dt.strftime("%H:%M")) != TIMES:
        raise ValueError(f"{day} 缺少完整 00 行情")
    actual = bars.contract.iloc[0].removesuffix(".CFE")
    if actual != contract or bars.contract.nunique() != 1:
        raise ValueError(f"持仓合约与当日 00 不符，请核对 {actual}")
    calendar = session_calendar(root, front, product, target)
    pre, restricted, stage = restrictions(calendar, day, bars.expiry.iloc[0], policy)
    bar = bars.iloc[TIMES.index(t)]
    decision = decide(policy, position, day=day, minute=t, contract=actual, signal=row.信号,
                  index_price=bar.index_close, etf_price=bar.etf_close, profile=bars.expected.to_numpy(),
                  group="001", restricted=restricted, instant=instant,
                  force=stage == "到期日" or (pre and t == (policy.force_time if instant else force_minute(policy))))
    decision = Opportunities(policy, bars, []).limit(decision, bar.etf_close)
    if stage == "日历不足":
        return replace(decision, reason="日历不足，暂停新增仓位，请补齐后续交易日。" + decision.reason)
    return decision
