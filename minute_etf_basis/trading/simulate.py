"""Shared point-in-time and minute replay adapters."""
from dataclasses import replace
from datetime import date

import pandas as pd

from ..utilization import share_usage
from ..backtest import Book, market_days, results
from ..basis import PRODUCTS
from ..execution import MULTIPLIER, Settings
from ..opportunity import Opportunities
from ..liquidity import history_start, volume_profile
from ..research import read_minutes
from ..signals import COLUMNS, TIMES, normalize_signals
from ..strategy import restrictions, session_calendar, force_minute
from .feedback import Feedback, working
from .portfolio import Inventory, clean, next_stage, plan


def history(root, product, first, last, volume_days=30):
    raw = read_minutes(root, product, history_start(date.fromisoformat(first), volume_days), last)
    front = volume_profile(raw.loc[raw.series.eq(product+"00")].sort_values("minute_end"), volume_days)
    calendar = session_calendar(root, front, product, date.fromisoformat(last))
    return front, calendar, raw.loc[raw.trade_date.ge(first)]


def context(data, mapping, calendar, day, p):
    contracts = data.drop_duplicates("series")
    stages = {mapping[r.series]: restrictions(calendar, day, r.expiry, p) for r in contracts.itertuples()}
    return stages


def risk(stages, t, p, cfg=Settings()):
    return dict(blocked={c for c, (_, block, _) in stages.items() if block},
                reserved={c for c, (pre, _, name) in stages.items() if pre or name == "到期日"},
                urgent={c for c, (pre, _, name) in stages.items()
                        if name == "到期日" or pre and t is not None and t >= (p.force_time if cfg.instant else force_minute(p))})


def permissions(events, mapping):
    if not events or "允许交易合约" not in events[0]:
        return ()
    return tuple(mapping.get(c, c) for c in events[0]["允许交易合约"].split(","))


def point(root, rows, p, pos, cfg=Settings()):
    day, t, product = rows.日期.iloc[0], rows.时间.iloc[0], rows.期货.iloc[0][:2]
    front, calendar, data = history(root, product, day, day, p.volume_days)
    bars = data.loc[data.minute_end.dt.strftime("%H:%M").eq(t)]
    mapping = dict(zip(bars.series, bars.contract.str.removesuffix(".CFE")))
    if set(pos.lots)-set(mapping.values()):
        raise ValueError("持仓实际合约缺行情")
    stages = context(bars, mapping, calendar, day, p)
    events = clean(rows.to_dict("records"), mapping)
    if not cfg.full_position and events and events[0].get("档位") and bars.etf_close.iloc[0] > 0:
        unit = bars.index_close.iloc[0]*MULTIPLIER[product]/bars.etf_close.iloc[0]
        events = next_stage(events, pos.progress or {}, set(), pos.base, p.fraction, unit)
    decision = plan(p, pos, events, product=product, day=day, minute=t, allowed=permissions(events, mapping),
                price=bars.etf_close.iloc[0], index=bars.index_close.iloc[0], cfg=cfg,
                quotes=dict(zip(bars.contract.str.removesuffix(".CFE"), bars.future_close)),
                profile=front.loc[front.trade_date.eq(day), "expected"].to_numpy(), **risk(stages, t, p, cfg))
    return Opportunities(p, front.loc[front.trade_date.eq(day)], []).limit(decision, bars.etf_close.iloc[0])


def intent_key(events):
    return tuple((r["code"],r["信号"],r.get("目标仓位"),r.get("本次比例"),
                  r.get("交易意图"),r.get("范围"),r.get("档位")) for r in events)


def simulate(root, data, last, p, settings=None, progress=None, *, prepared=None, intraday=False, long_only=False, signal_source=None, cash_events=None):
    product, first = data.期货.iloc[0][:2], data.日期.iloc[0]
    etf = PRODUCTS[product][1][:6]
    cfg = replace(settings or Settings(), share_unit=100, quota=p.initial_cash, roll_mode=p.roll,
                  open_cutoff=p.open_end)
    book = Book(cfg,cash_events) if cash_events is not None else Book(cfg)
    feedback = Feedback() if getattr(signal_source,'paired',False) else None
    if prepared is None:
        front, calendar, raw = history(root, product, first, last, p.volume_days)
        sessions = market_days(root, [product], first, last)
    else:
        (front, calendar, raw), sessions = prepared
    windows = []
    if p.opportunity_minutes and f"volume_sum_{p.volume_days}" not in front:
        front = volume_profile(front, p.volume_days)
    if (set(data.日期) | {last})-set(raw.trade_date):
        raise ValueError("信号或估值日缺行情")
    mode = data.attrs.get("触发模式","原始穿越")
    generated = []
    by_time = {}
    for row in (() if signal_source is not None else data.to_dict("records")):
        by_time.setdefault((row["日期"], row["时间"]), []).append(row)
    base, previous = p.initial_shares, None
    orders, instructions, audit, holdings = [], [], [], []
    completed, cancelled = {}, set()
    # ETF is shared. Only the actual futures in the final close define its residual's expiry.
    closing = set()
    carry = set()
    for day, mapping, stream in sessions:
        if progress:
            progress(day)
        bars = front.loc[front.trade_date.eq(day)]
        profile, indices = bars.expected.to_numpy(), bars.index_close.to_numpy()
        stages = context(raw.loc[raw.trade_date.eq(day)], mapping, calendar, day, p)
        batches, today = [], []
        group, traded = 1, 0
        active, ticket, filled_etf, repairing = [], [], 0, False
        last_shares = opening_net = book.net(etf)
        sold, cursor = 0, len(book.fills)

        def settle():
            # Account for confirmed sales only, never add today's repurchases.
            nonlocal sold, cursor
            fills = book.fills[cursor:]
            for f in fills:
                if f["实际标的"] == etf and f["方向"] == "卖出":
                    sold += f["数量"]
            cursor = len(book.fills)
            if intraday and sold > base+opening_net:
                raise ValueError(f"{day} ETF 卖出超过期初可用库存")
            return fills

        confirmed = goal = goal_key = None
        opportunity = Opportunities(p, bars, windows)

        def step(t):
            nonlocal confirmed, goal, goal_key
            nonlocal base, traded, group, last_shares, active, ticket, filled_etf, repairing, previous
            i = TIMES.index(t) if t else -1
            if t:
                previous = (indices[i], stream[t][etf][0], {c: v[0] for c, v in stream[t].items()})
            if previous is None:
                return
            index, price, quotes = previous
            if base is None:
                if pd.isna(price) or price <= 0:
                    return
                base = p.base(price)
            fills = settle() if intraday or signal_source else ()
            net = book.net(etf)
            if net != last_shares:
                side = 1 if net > last_shares else -1
                if not intraday and traded and traded != side:
                    raise ValueError("ETF 当日方向冲突")
                traded = side
                if ticket and ticket[0].get("档位") and not repairing:
                    key = ticket[0]["档位"]
                    completed[key] = completed.get(key, 0)+abs(net-last_shares)
                last_shares = net
            lots = {c: book.net(c) for c in stages if book.net(c)}
            checks = risk(stages, t, p, cfg)
            if not net and not lots:
                closing.clear()
                carry.clear()
            if not lots:
                checks["urgent"] = (checks["urgent"] & closing) | carry
            forced = bool(checks["urgent"] & lots.keys() or checks["urgent"] and not lots and net)
            records = by_time.get((day, t), [])
            if signal_source is not None and t:
                if hasattr(signal_source, "account"):
                    available = max(0,base+opening_net-sold)
                    extra = feedback.snapshot(book,etf,day,t,cfg,base,available,lots,fills,forced,goal) if feedback else {}
                    signal_source.account(available=available,stock=base+net,
                        pending=tuple(o.size-o.filled for o in active
                                      if (working(o,t,cfg) if feedback else not o.cancelled_at)),**extra)
                records = signal_source(day, i, lots.copy(), [dict(f) for f in fills])
                generated.extend(dict(日期=day, 时间=t, ETF=etf, **r) for r in records)
            if long_only and any(r.get("信号",0) < 0 for r in records):
                raise ValueError("吃贴水研究不接受反向开仓")
            if mode != "原始穿越":
                records = [dict(r,信号=r["条件"],目标仓位=r.get("条件仓位",r.get("目标仓位"))) if "条件" in r else r for r in records]
            events = clean(records, mapping)
            key = intent_key(events)
            if not key or key != goal_key or forced:
                goal = goal_key = None
            if mode == "成交确认":
                if not events or forced:
                    confirmed = None
                elif confirmed == key and not forced:
                    return
                elif confirmed != key:
                    confirmed = None
                if active and not repairing and not forced and all(o.filled == o.size for o in active):
                    previous_key = intent_key(ticket)
                    reached = goal is None or lots == {k:v for k,v in goal.items() if v}
                    if key and previous_key == key and reached:
                        confirmed = key
            pending = [o for o in active if working(o,t,cfg)]
            if active and pd.notna(index) and pd.notna(price) and price > 0:
                for o in active:
                    if o.side.endswith("开") and o.filled and not repairing:
                        if len(today) == filled_etf:
                            today.append((TIMES.index(o.start), 0))
                        today[-1] = (today[-1][0], sum(x.filled for x in active if x.side.endswith("开"))
                                     * index*MULTIPLIER[product]/price/base)
                        break
            if events and ticket and (events[0]["信号"] != ticket[0]["信号"]
                                      or events[0].get("交易意图") in ("减少", "全部平仓")):
                cancelled.update(completed)
                cancelled.update(r["档位"] for r in ticket if "档位" in r)
            if not cfg.full_position and events and events[0].get("档位") and price > 0:
                events = next_stage(events, completed, cancelled, base, p.fraction, index*MULTIPLIER[product]/price)
            changed = events and ticket and intent_key(events) != intent_key(ticket)
            if mode != "原始穿越" and not events and not repairing and ticket and not forced:
                changed = True
            if ticket and ticket[0].get("档位") and records and not any(pd.notna(r["信号"]) for r in records):
                changed = True
            if pending:
                if not changed and not (forced and not all(o.side.endswith("平") or o.code == etf for o in pending)):
                    return
                for o in pending:
                    if t < o.start:
                        instructions[:] = [row for row in instructions if row[:3] != (day, o.group, o.code)]
                        for batch in batches:
                            if o in batch:
                                batch.remove(o)
                    o.cancelled_at = t
                batches[:] = [b for b in batches if b]
            if confirmed and not forced:
                active = []
                return
            repair = bool(active and not (feedback and not signal_source.strategy.renew_each_bar and changed) and not repairing and any(o.filled < o.size for o in active)
                          and any(o.filled for o in active) and not forced)
            active = []
            if not forced and not repair and not events:
                return
            if not repair and opportunity.busy(t, cfg.instant):
                if feedback and t and signal_source.strategy.log:
                    signal_source.strategy.log[-1]["执行"] = "等待下一机会窗口"
                return
            prior = {c: sum(q for d, q, _ in book.lots[c, 1 if n > 0 else -1] if d < day) for c, n in lots.items()}
            pos = Inventory(base, base+net, lots, 0 if intraday else traded,
                            available=base+opening_net-sold if intraday else None, today=tuple(today), prior_lots=prior)
            args = dict(product=product, day=day, minute=t, index=index, price=price, quotes=quotes,
                        profile=profile, group=group, cfg=cfg, long_only=long_only, **checks)
            selected = ticket if repair else events
            unavailable = {c for c, (_, v) in stream[t].items() if pd.isna(v) or v <= 0} if t else set()
            result = plan(p, pos, selected, repair=repair, allowed=permissions(selected, mapping),
                          unavailable=unavailable, goal=goal, **args)
            if repair and not result.rows and events:
                repair = False
                result = plan(p, pos, events, allowed=permissions(events, mapping), goal=goal, **args)
            original = result
            result = opportunity.limit(result, price)
            if feedback and t:
                feedback.reason = result.reason
                task = signal_source.strategy
                task.planned(result.reason,result.rows)
                if not result.rows and events and result.reason!="无需调整或不足一手":
                    feedback.rejected(day,t,events[0]["code"],result.reason,task.task.id)
            if mode == "成交确认" and not forced and not repair and original.rows:
                if p.opportunity_minutes and goal is None:
                    goal, goal_key = lots.copy(), key
                    for _, _, code, side, qty, *_ in original.rows:
                        if code != etf:
                            goal[code] = goal.get(code, 0)+(qty if side.startswith("买") else -qty)
            target = lots.copy()
            shares = base+net
            for _, _, code, side, qty, *_ in result.rows:
                change = qty if side.startswith("买") else -qty
                if code == etf:
                    shares += change
                else:
                    target[code] = target.get(code, 0)+change
            audit.append(dict(日期=day, 时间=t or "开盘前", 当前持仓=str(lots), ETF实仓=base+net,
                              目标持仓=str(target), ETF目标=shares, ETF净调整=shares-base-net,
                              处理=result.reason, 交易组=group if result.rows else None))
            if result.rows:
                if any(target.values()):
                    closing.clear()
                    carry.clear()
                elif lots:
                    closing.update(lots)
                frame = result.orders()
                audit[-1]["指令组"] = ",".join(str(g).zfill(3) for g in frame.交易组.unique())
                next_batches = opportunity.schedule(frame, mapping, cfg)
                active = [o for batch in next_batches for o in batch]
                if feedback:
                    feedback.submit(active,t or "开盘前",signal_source.strategy.task.id if t and not forced else 0)
                if not repair:
                    ticket = events
                repairing = repair
                filled_etf = len(today)
                batches.extend(next_batches)
                instructions.extend(result.rows)
                group += frame.交易组.nunique()

        step(None)
        book.session(day, stream, batches, step)
        if base is None:
            raise ValueError("无有效底仓价格")
        if intraday or signal_source:
            tail = settle()
            if feedback:
                lots = {c:book.net(c) for c in stages if book.net(c)}
                available = max(0,base+opening_net-sold)
                extra = feedback.snapshot(book,etf,day,TIMES[-1],cfg,base,available,lots,tail,False,goal,closing=True)
                signal_source.account(available=available,stock=base+book.net(etf),pending=(),**extra)
                if tail or extra["orders"].events:
                    signal_source.receive(signal_source.context(day,len(TIMES)-1,lots),tail,True)
            elif signal_source is not None and tail:
                signal_source.settle(day, [dict(f) for f in tail])
        orders.extend(o.record() for b in batches for o in b)
        for code, (_, _, stage) in stages.items():
            if stage == "到期日" and book.net(code):
                raise ValueError(f"{day} {code} 到期未清 {book.net(code)} 手")
        if not any(book.net(c) for c in stages) and book.net(etf) and closing:
            expired = [c for c in closing if c not in stages or stages[c][2] == "到期日"]
            if expired:
                raise ValueError(f"{day} {expired} 到期未清 ETF {book.net(etf)} 份")
            # The order expires today. Tomorrow create a new ETF-only risk reduction
            # from the actual book before accepting any new exposure.
            carry.update(closing)
        else:
            carry.clear()
        usage = share_usage(base, book.net(etf), [book.net(c) for c in stages],
                            indices[-1], MULTIPLIER[product], stream[TIMES[-1]][etf][0])
        holdings.append(dict(日期=day, ETF底仓=base, ETF实仓=base+book.net(etf), ETF偏离=book.net(etf),
                             ETF份额使用率=usage,
                             实际持仓=str({c: book.net(c) for c in stages if book.net(c)}),
                             临期阶段="日历不足" if any(s[2] == "日历不足" for s in stages.values()) else str(stages),
                             待恢复ETF份数=-book.net(etf) if carry else 0,
                             临期未清=any(pre and (book.net(c) or c in carry) for c, (pre, _, _) in stages.items())))
    frame = pd.DataFrame(instructions, columns=COLUMNS)
    out = results(book, orders, normalize_signals(frame) if len(frame) else frame)
    out.update(机会窗口=pd.DataFrame(windows), 组合=pd.DataFrame(holdings), 初步信号=data, 决策=pd.DataFrame(audit))
    out["参数"] = out["参数"].assign(**{"交易_"+k: v for k, v in vars(p).items()})
    if signal_source is not None:
        out["初步信号"] = pd.DataFrame(generated)
    if intraday or long_only:
        out["参数"] = out["参数"].assign(允许日内调整=intraday,只做贴水=long_only)
    out["参数"] = out["参数"].assign(**data.attrs)
    if {"条件","当前分位%","开仓线","平仓线"}.issubset(data):
        from ..strategy import thresholds
        out["分位"] = thresholds(data)
        out["分位复核"] = data[["日期","时间","信号","条件","年化%","当前分位%","开仓线","平仓线"]].rename(columns={"信号":"穿越信号"})
    out["参数"] = out["参数"].assign(版本="v1", 开始日=first, 结束日=last, 行数=len(frame),
                                   组数=len(frame[["日期", "交易组"]].drop_duplicates()),
                                   委托手数=frame.loc[frame.标的.ne(etf), "数量"].sum(),
                                   委托份额=frame.loc[frame.标的.eq(etf), "数量"].sum())
    from ..benchmark import attach
    return attach(root,product,out)
