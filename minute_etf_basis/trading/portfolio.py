"""All quantities in the allocator are ETF equivalents, converted to lots only at the boundary."""
from dataclasses import dataclass
from math import floor, isclose, isfinite

import pandas as pd

from ..basis import PRODUCTS
from ..decision import Decision, round_shares
from ..execution import MULTIPLIER, Settings
from ..liquidity import estimate
from ..signals import TIMES


@dataclass(frozen=True)
class Inventory:
    base: int
    shares: int
    lots: dict
    traded: int = 0
    available: int | None = None
    pending: bool = False
    today: tuple = ()  # (minute index, opened fraction) per confirmed opening group
    prior_lots: dict | None = None
    progress: dict | None = None
    working: tuple = ()


def distribute(current, weights, total, mode):
    keys = sorted(current.keys() | weights.keys())
    if not weights or min(weights.values()) < 0 or not isclose(sum(weights.values()), 1):
        raise ValueError("必须明确指定各合约比例，合计为 1")
    target = {k: total*weights.get(k, 0) for k in keys}
    if mode == "完全跟随":
        return target
    delta = total-sum(current.values())
    if not delta:
        return {k: current.get(k, 0) for k in keys}
    if mode == "完全不跟随":
        parts = weights if delta > 0 else current
    else:
        parts = {k: max(0, (target[k]-current.get(k, 0))*(1 if delta > 0 else -1)) for k in keys}
    return {k: max(0, current.get(k, 0)+delta*parts.get(k, 0)/sum(parts.values())) for k in keys}


def clean(rows, mapping):
    events = []
    for raw in rows:
        r = {k: v for k, v in raw.items() if pd.notna(v) and v != ""}
        if "信号" not in r:
            continue
        if r.get("范围", "组合") not in ("组合", "合约", "多头", "空头"):
            raise ValueError("范围须为组合、合约、多头或空头")
        code = mapping.get(r["期货"], r["期货"])
        if code not in mapping.values() or any(e["code"] == code for e in events):
            raise ValueError("实际合约缺失或重复")
        if r.get("交易意图", "自动") not in ("自动", "新增", "减少", "调整至目标", "全部平仓"):
            raise ValueError("交易意图无效")
        events.append(dict(r, code=code))
    return events


def next_stage(events, completed, cancelled, base, fraction, unit):
    """Return the earliest still executable tier, retaining sub-lot remainders."""
    import json
    if not events or not events[0].get("档位"):
        return events
    r = events[0]
    queue = (json.loads(r["候选档位"]) if "候选档位" in r else
             [(r["档位"], r.get("本次比例", fraction))])
    for key, size in queue:
        if not 0 < size <= 1:
            raise ValueError("档位比例超限")
        remaining = size-completed.get(key, 0)/base
        if key not in cancelled and remaining > 1e-10 and remaining*base+1e-7 >= unit:
            return [dict(r, 档位=key, 本次比例=remaining), *events[1:]]
    return []


def full_targets(p, pos, events, unit):
    # Share the available directional budget across simultaneous contract requests.
    result = [dict(e) for e in events]
    for e in result:
        if not e["信号"] or e.get("交易意图") in ("减少", "全部平仓") or e.get("目标仓位") == 0:
            e.update(目标仓位=0, 交易意图="全部平仓")
    for side, limit, default in ((1, p.long_limit, 1-p.min_ratio), (-1, p.short_limit, p.max_ratio-1)):
        group = [e for e in result if e["信号"] == side and e.get("目标仓位") != 0]
        if not group:
            continue
        room = min(1., default if limit is None else limit)
        individual = group[0].get("范围") == "合约"
        if individual:
            other = sum(max(0, side*n) for c,n in pos.lots.items() if c not in {r["code"] for r in result})
            room = max(0., room-other*unit/pos.base)
        weights = [e.get("目标仓位", e.get("本次比例", 1.)) for e in group]
        for e,w in zip(group,weights):
            e["目标仓位"] = room*w/sum(weights) if individual else room
    return result


def targets(p, pos, events, unit):
    old = {c: n*unit for c, n in pos.lots.items() if n}
    new = old.copy()
    first = events[0]
    individual = first.get("范围") == "合约"
    if any((r.get("范围") == "合约") != individual for r in events):
        raise ValueError("同一分钟不能混用合约和组合模式")
    if not individual and any(any(r.get(k) != first.get(k) for k in
                                  ("信号", "目标仓位", "本次比例", "交易意图", "范围")) for r in events):
        raise ValueError("组合信号不一致，请指定范围为合约")
    if individual and len(events) > 1 and any(r["信号"] and not any(k in r for k in ("目标仓位", "本次比例"))
                                             for r in events):
        raise ValueError("多个合约独立开仓须逐行指定目标仓位或本次比例")
    for r in events if individual else [first]:
        side, code, action = int(r["信号"]), r["code"], r.get("交易意图", "自动")
        target = r.get("目标仓位")
        if action == "调整至目标" and target is None:
            raise ValueError("缺少目标仓位")
        scope = [code] if individual else list(old)
        if r.get("范围") in ("多头", "空头"):
            scope = [c for c in scope if old.get(c, 0)*(1 if r["范围"] == "多头" else -1) > 0]
        if not side or action in ("减少", "全部平仓") or target == 0:
            fraction = 1 if action == "全部平仓" or target == 0 else r.get("本次比例", p.reduce)
            for c in scope:
                new[c] = old.get(c, 0)*(1-fraction)
            continue
        opposite = [c for c in scope if old.get(c, 0)*side < 0]
        amount = pos.base*r.get("本次比例", p.fraction)
        if opposite and (action != "新增" or individual):
            net = sum(abs(old[c]) for c in opposite)
            cut = min(net, amount) if p.reversal == "按比例" and target is None else net
            for c in opposite:
                new[c] = old[c]*(1-cut/net)
            if target is None and p.reversal != "直接反转":
                continue
        current = {c: old[c]*side for c in scope if old.get(c, 0)*side > 0}
        limit = p.long_limit if side > 0 else p.short_limit
        if limit is None:
            limit = (1-p.min_ratio) if side > 0 else (p.max_ratio-1)
        total = target*pos.base if target is not None else sum(current.values())+amount
        if not individual and total > sum(current.values()):
            total = max(sum(current.values()), min(total, limit*pos.base))
        weights = {code: 1} if individual or len(events) == 1 else {e["code"]: e.get("分配比例", 0) for e in events}
        for c, value in distribute(current, weights, total, p.follow).items():
            new[c] = side*value
    out = {}
    for c, value in new.items():
        before = pos.lots.get(c, 0)
        n = floor(abs(value)/unit+1e-10)
        if before*value > 0 and abs(value) < abs(before)*unit-1e-7:
            n = abs(before)-min(abs(before), max(1, floor(abs(before)-abs(value)/unit+.5)))
        out[c] = n if value > 0 else -n
    return out


def plan(p, pos, events, *, day, minute, product, index, price, quotes, profile, group=1,
         blocked=(), urgent=(), reserved=(), cfg=Settings(), repair=False, allowed=(), unavailable=(), goal=None, long_only=False):
    etf = PRODUCTS[product][1][:6]
    before = {c: n for c, n in pos.lots.items() if n}
    start = 0 if minute is None else TIMES.index(minute)+int(not cfg.instant)
    if pos.working:
        cancel = []
        for order in pos.working:
            remaining = order["数量"]-order["已成交"]-order.get("已撤", 0)
            if remaining < 0 or min(order["数量"], order["已成交"], order.get("已撤", 0)) < 0:
                raise ValueError("在途数量无效")
            if remaining and (set(urgent) & before.keys() or events and
                              not any(e["code"] == order["实际合约"] and e["信号"] == order["原信号"] for e in events)):
                cancel.append(f'{order["交易组"]}/{order["实际合约"]} 撤余 {remaining}')
        if cancel:
            return Decision(reason="，".join(cancel)+"，等待撤单确认后按实际成交重算")
        if any(o["数量"] > o["已成交"]+o.get("已撤", 0) for o in pos.working):
            return Decision(reason="相同意图在途，不重复下单")
    if start == len(TIMES) or pos.pending:
        return Decision(reason="已收盘或仍有在途委托")
    if (pos.base <= 0 or pos.shares < 0 or (pos.shares-pos.base)%100 or pos.traded not in (-1, 0, 1)
            or pos.available is not None and not 0 <= pos.available <= pos.shares):
        raise ValueError("持仓快照无效")
    force = set(urgent) & before.keys()
    if urgent and not before and pos.shares != pos.base:
        force = set(urgent)
    if not force and not events and not repair:
        return Decision(reason="无新信号")
    valid = all(pd.notna(v) and isfinite(v) and v > 0 for v in (index, price))
    if not valid and not force:
        return Decision(reason="缺少当时有效行情")
    unit = index*MULTIPLIER[product]/price if valid else None
    after = before.copy()
    if force:
        for c in force:
            after[c] = 0
    elif repair:
        gap = (pos.base-pos.shares)/unit-sum(before.values())
        sign = 1 if gap > 0 else -1
        need = floor(abs(gap)+.5)
        ranked = list(dict.fromkeys([e["code"] for e in events]+list(allowed)))
        for code in sorted(ranked, key=lambda c: (c in unavailable, after.get(c, 0)*sign >= 0)):
            if not need:
                break
            held = after.get(code, 0)
            if code in unavailable and any(c not in unavailable and c not in blocked for c in ranked):
                continue
            if held*sign < 0:
                qty = min(need, abs(held))
            elif code not in blocked and quotes.get(code, 0) > 0 and (not allowed or code in allowed):
                qty = need
            else:
                continue
            after[code] = held+sign*qty
            need -= qty
    elif goal is not None:
        after = goal.copy()
    else:
        if cfg.full_position:
            events = full_targets(p, pos, events, unit)
        after = targets(p, pos, events, unit)
    if long_only:
        if any(n < 0 for n in after.values()):
            return Decision(reason="吃贴水研究禁止期货空头")
        # Keep a matched roll intact. Only net additions require ETF sales.
        if valid and not repair:
            room = min(pos.shares-p.bounds(pos.base)[0],
                       pos.available if pos.available is not None else pos.shares)
            capacity = floor(room/unit)
            capacity += int(round_shares((capacity+1)*unit) <= room)
            excess = sum(after.values())-sum(before.values())-capacity
            if excess > 0:
                for code in sorted(after):
                    cut = min(excess, max(0,after[code]-before.get(code,0)))
                    after[code] -= cut
                    excess -= cut
                if after == before or not any(after.values()) and not before:
                    return Decision(reason="可卖底仓不足一手")
    changes = []
    for code in sorted(before.keys() | after.keys()):
        a, b = before.get(code, 0), after.get(code, 0)
        if a == b:
            continue
        if a*b < 0:
            changes.extend([(code, -a, False), (code, b, True)])
        else:
            changes.append((code, b-a, abs(b) > abs(a)))
    additions = [(c, d) for c, d, op in changes if op]
    if additions:
        if any(c in blocked or (allowed and c not in allowed) for c, d in additions):
            return Decision(reason="临期禁开或日历不足")
        if not repair and (not p.open_start <= TIMES[start] <= p.open_end or
                           goal is None and not p.add and any(before.get(c, 0)*d > 0 for c, d in additions)):
            return Decision(reason="不在开仓时段或禁止加仓")
        if p.forbid_mixed and min(after.values()) < 0 < max(after.values()):
            return Decision(reason="禁止多空并存")
        for sign, limit, default in ((1, p.long_limit, 1-p.min_ratio), (-1, p.short_limit, p.max_ratio-1)):
            limit = default if limit is None else limit
            exposure = sum(max(0, sign*n) for n in after.values())
            if p.roll in ("先开后平", "独立"):
                exposure = sum(max(0, sign*n) for n in before.values())+sum(max(0, sign*d) for _, d in additions)
            if any(d*sign > 0 for _, d in additions) and exposure*unit > limit*pos.base+1e-7:
                return Decision(reason="期货方向额度不足")
        if not repair and ((p.daily_count and len(pos.today) >= p.daily_count)
                or (p.cooldown and pos.today and start-pos.today[-1][0] < p.cooldown)
                or (p.daily_ratio and sum(x[1] for x in pos.today)+sum(abs(d) for _, d in additions)*unit/pos.base > p.daily_ratio)):
            return Decision(reason="当日交易频率或额度限制")
    delta = sum(after.values())-sum(before.values())
    deviation = pos.base-pos.shares
    move = 0
    if not repair and (changes or force or events and (events[0]["信号"] == 0 or events[0].get("目标仓位") == 0)):
        if not any(after.values()):
            move = deviation
        elif not delta:
            move = 0
        elif not additions and sum(before.values()) and all(n*delta <= 0 for n in before.values()):
            move = round_shares(deviation*abs(delta)/abs(sum(before.values())))
        elif valid:
            move = -round_shares(delta*unit)
        else:
            return Decision(reason="缺少配平价格")
    low, high = p.bounds(pos.base)
    if not low <= pos.shares+move <= high or (pos.available is not None and -move > pos.available):
        return Decision(reason="ETF 额度或可卖份额不足")
    if move*pos.traded < 0 or any(move*before.get(c, 0) < 0 for c in reserved):
        return Decision(reason="ETF 日内方向或强平预留冲突")
    if not changes and not move:
        return Decision(reason="无需调整或不足一手")
    opening = bool(additions)
    algo, rate, length = ((p.open_algo, p.open_rate, p.open_minutes) if opening
                          else (p.close_algo, p.close_rate, p.close_minutes))
    if repair:
        algo, rate = "GPercent", p.balance_rate
    end = estimate(profile, start, abs(move), p.forecast_rate, length)[0] if algo == "TWAP" else min(239, start+length-1)
    if opening and not repair:
        end = min(end, TIMES.index(p.open_end))
    if cfg.instant:
        end = start
    sequential = (not cfg.instant and p.roll in ("先开后平", "先平后开") and additions and any(not op for _, _, op in changes)
                  and len({d > 0 for _, d, _ in changes}) > 1)
    if sequential:
        if end == start and end < TIMES.index(p.open_end):
            end += 1
        if start == end:
            return Decision(reason="顺序换月不足两个交易分钟")
    rows = []
    amount = fee = slip = tax = 0.
    changes.sort(key=lambda x: x[2])
    for c, d, op in changes+([(etf, move, False)] if move else []):
        action = ("买" if d > 0 else "卖")+("入" if d > 0 else "出") if c == etf else ("买" if d > 0 else "卖")+("开" if op else "平")
        if any(row[2] == c for row in rows):
            group += 1
        begin, finish = start, end
        if sequential:
            if c != etf and op == (p.roll == "先开后平"):
                finish = (start+end)//2
            else:
                begin = (start+end)//2+1
        rows.append((day, f"{group:03}", c, action, abs(d), TIMES[begin], TIMES[finish], algo,
                     rate if algo == "GPercent" else None))
        value = abs(d)*(price if c == etf else quotes.get(c, float("nan"))*MULTIPLIER[product])
        amount += value
        if c == etf or op:
            fee += value*(cfg.etf_fee if c == etf else cfg.open_fee)
        elif not (cfg.close_fee or cfg.today_fee):
            pass
        elif pos.prior_lots is None:
            fee = float("nan")
        else:
            prior = min(abs(d), pos.prior_lots.get(c, 0))
            fee += value*(prior*cfg.close_fee+(abs(d)-prior)*cfg.today_fee)/abs(d)
        if d < 0:
            tax += value*(cfg.etf_tax if c == etf else cfg.future_tax)
        slip += value*cfg.slippage(c == etf, algo)
    expected = events[0].get("预期收益") if events else None
    if opening and not repair and p.min_net is not None and (expected is None or not isfinite(amount)
            or not isfinite(fee) or not isfinite(expected)
            or expected-(fee+slip+tax)/(sum(abs(n) for _, n in additions)*unit*price) < p.min_net):
        return Decision(reason="成本过滤或预期收益不足")
    reason = "临期强平" if force else "期货配平" if repair else events[0].get("原因", "策略调整")
    use = sum(abs(n)*quotes.get(c, float("nan"))*MULTIPLIER[product] for c, n in after.items() if n)
    use += abs(pos.shares+move-pos.base)*price
    fees = f"{fee:.2f} 元" if isfinite(fee) else "缺今昨仓"
    costs = (f"金额 {amount:.2f} 元，手续费估算 {fees}，税 {tax:.2f} 元，滑点 {slip:.2f} 元，"
             f"目标名义占用 {use:.2f} 元" if isfinite(amount) and isfinite(use) else "成本不可估")
    return Decision(tuple(rows), f"{reason}，{costs}，预计 {end-start+1} 分钟")
