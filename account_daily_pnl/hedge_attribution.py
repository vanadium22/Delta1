"""Attribute eligible 2602 positions and actual cash flows to the two swap businesses."""

from collections import defaultdict
from datetime import date
from decimal import Decimal
import json
import re

from shared_data.io import atomic_json

from .business_size import gross
from .daily_cache import decode, digest, encode
from .index_positions import decimal_value
from .ledger import Ledger, NO_POSITION, POSITIONS, STRATEGY_ACCOUNT, ZERO, net, position_value, total
from .sources import read_source
from .supplemental import ETF_CANDIDATE, classifications
from .swap_business import METRICS, historical_cover


PENDING = "unassigned"
BUCKETS = (*METRICS, PENDING)
NAMES = {**METRICS, PENDING: "待归属"}
CENT = Decimal("0.01")
STOCK = re.compile(r"(?:6\d{5}\.SH|[03]\d{5}\.SZ|(?:[48]\d{5}|92\d{4})\.BJ)")


def eligible_events(root, entry, day):
    """Reuse the account ledger's FIFO bottom-lot, fee and corporate-action calculations."""
    if "business_events" not in entry:
        frame = entry["frame"]
        events = {}
        prior = {code: (long, short) for account, code, long, short in frame["before"] if account == STRATEGY_ACCOUNT}
        after = {code: (long, short) for account, code, long, short in frame["after"] if account == STRATEGY_ACCOUNT}
        if prior != after or any(account == STRATEGY_ACCOUNT for account, _, _ in frame["movements"]):
            ledger = Ledger({"positions": []})
            ledger.positions = {(account, code): (long, short) for account, code, long, short in frame["before"]}
            ledger.legacy = frame["legacy_before"].copy()
            rows = read_source(root / "flows" / f"{day}.xlsx", "flow", day)
            rows.sort(key=lambda row: (str(row.get("dealDate")), str(row.get("dealTime")), str(row["id"])))
            ledger.advance(day, frame["previous_date"], rows, strategy_events=events)
        entry["business_events"] = events
    return entry["business_events"]


def cash_days(root, days, facts, entries, config, no_wind):
    result, candidates = {}, set()
    columns = [POSITIONS.index(name) for name in ("账户", "标的", "期初多仓", "期初空仓", "期末多仓",
               "期末空仓", "前日价格", "日终价格", "乘数")]
    for day in days:
        if day not in facts:
            continue
        fact, entry = facts[day], entries[day]
        reference = next(r["strategy_pnl"] for r in fact["rows"] if r["account"] == STRATEGY_ACCOUNT)
        if reference is None:
            continue
        frame = entry["frame"]
        events = eligible_events(root, entry, day)
        info = result[day] = {}
        for row in fact["detail"]:
            account, code, ol, os, cl, cs, prior, close, factor = (row[i] for i in columns)
            if account != STRATEGY_ACCOUNT:
                continue
            bottom = net(frame["legacy_before"].get(code, NO_POSITION))
            remaining = net(frame["legacy_after"].get(code, NO_POSITION))
            opening, closing = ol - os - bottom, cl - cs - remaining
            stock = STOCK.fullmatch(code) and (bottom or remaining)
            if not (opening or closing or stock or code in events or code in reference):
                continue
            if ETF_CANDIDATE.fullmatch(code):
                candidates.add(code)
            info[code] = {"open": opening * factor, "close": closing * factor, "prior": prior, "price": close,
                          "pnl": reference.get(code, ZERO),
                          "events": [{**event, "quantity": event["quantity"] * factor} for event in events.get(code, [])]}
            if stock:
                info[code].update(legacy_open=bottom * factor, legacy_close=remaining * factor,
                                  legacy_cash=frame["legacy_cash"].get(code, ZERO))
    classified = classifications(root, candidates, config, no_wind)
    for day, codes in result.items():
        for code in codes.keys() & candidates:
            if classified.get(code):
                del codes[code]
            elif code not in classified:
                codes[code]["issue"] = "指数 ETF 分类待核"
    return result


def split(amount, weights):
    """Give the last owner the decimal remainder so the original cash/quantity is conserved."""
    weights = {g: abs(w) for g, w in weights.items() if w}
    if not weights:
        return {PENDING: amount} if amount else {}
    denom = sum(weights.values(), ZERO)
    if abs(amount) == denom:
        return {g: w if amount > 0 else -w for g, w in weights.items()}
    result, remaining = {}, amount
    for g, w in weights.items():
        value = remaining if g == next(reversed(weights)) else amount * w / denom
        result[g] = value
        remaining -= value
    return result


def distribute(qty, owned, target, prior_target=None, *, open_close=None, after_close=False):
    direction = 1 if qty > 0 else -1
    assigned = defaultdict(Decimal)
    needs = {g: (target.get(g, ZERO) - owned.get(g, ZERO)) * direction for g in BUCKETS}
    needs = {g: n for g, n in needs.items() if n > 0}
    # Respect explicit opening fills without transferring any existing inventory.
    closing = {g: min(n, max(ZERO, -owned.get(g, ZERO) * direction)) for g, n in needs.items()}
    remaining = abs(qty)
    opening = {g: n - closing[g] for g, n in needs.items()}
    if open_close == "CLOSE":
        # A sell-close consumes long inventory even if the closing target still needs more longs.
        available = {g: max(ZERO, -owned.get(g, ZERO) * direction) - closing.get(g, ZERO)
                     for g in BUCKETS}
        stages = (closing, available)
    elif open_close == "OPEN" and after_close:
        stages = (needs,)
    else:
        stages = (opening, closing) if open_close == "OPEN" else (closing, opening)
    for weights in stages:
        take = min(remaining, sum(weights.values(), ZERO))
        if take:
            for g, q in split(take * direction, weights).items():
                assigned[g] += q
            remaining -= take
    if remaining and open_close == "CLOSE":
        assigned[PENDING] += remaining * direction
        return dict(assigned)
    if remaining:
        # Overfills follow the business that needed this side, including the final closing trade.
        weights = needs or {g: q for g, q in target.items() if q * direction > 0}
        weights = weights or {g: q for g, q in owned.items() if q * direction < 0} or target or owned
        if not any(weights.values()) and prior_target:
            weights = {g: q for g, q in prior_target.items() if q * direction > 0} or prior_target
        for g, q in split(remaining * direction, weights).items():
            assigned[g] += q
    return dict(assigned)


def exposure_units(snapshot, code):
    return {g: decimal_value(v) for g, v in snapshot.get(code, {}).get("units", {}).items()}


def historical_allocations(otc, active, legacy):
    # Pending lots limit physical availability but never receive business P&L.
    net_otc = sum(otc.values(), ZERO)
    cover = historical_cover(net_otc, sum(active.values(), ZERO), legacy)
    if not cover:
        return {}
    gaps = {g: otc.get(g, ZERO) + active.get(g, ZERO) for g in METRICS}
    business_gap = sum(gaps.values(), ZERO)
    if business_gap * cover >= ZERO:
        return {}
    if abs(cover) > abs(business_gap):
        cover = -business_gap
    return split(cover, {g: q for g, q in gaps.items() if q * cover < ZERO})


def attribution_day(day, before, after, account, state, rebase):
    symbols, fills, next_state = [], [], {}
    by_group = dict.fromkeys(BUCKETS, ZERO)
    overnight = dict.fromkeys(BUCKETS, ZERO)
    historical = dict.fromkeys(BUCKETS, ZERO)
    audit = {}
    control = ZERO
    for code in sorted(before.keys() | after.keys() | account.keys() | state.keys()):
        old_otc, otc = exposure_units(before, code), exposure_units(after, code)
        cash = account.get(code, {})
        old_qty, qty = cash.get("open", ZERO), cash.get("close", ZERO)
        if cash.get("issue") or None in (*old_otc.values(), *otc.values()):
            raise ValueError(f"{code} {cash.get('issue') or '场外敞口数量或乘数待核'}")
        previous = cash.get("prior") or decimal_value(before.get(code, {}).get("price"))
        close = cash.get("price") or decimal_value(after.get(code, {}).get("price"))
        target = {g: -value for g, value in otc.items() if value}
        prior_target = {g: -value for g, value in old_otc.items() if value}
        if rebase:
            start = distribute(old_qty, {}, prior_target) if old_qty else {}
            estimates = start.copy()
        else:
            start, estimates = (part.copy() for part in state.get(code, ({}, {})))
        if abs(sum(start.values(), ZERO) - old_qty) > Decimal("0.000001"):
            raise ValueError(f"{code} 归属期初与 2602 实际数量不符")
        owned = defaultdict(Decimal, start)
        movements = defaultdict(Decimal)
        closed_directions = set()
        for event in cash.get("events", ()):
            change, net_cash = event["quantity"], event["cash"]
            if event["kind"] == "TRADE":
                if not change:
                    raise ValueError(f"{code} 成交净额对应的归属数量待核")
                flag = event.get("open_close")
                parts = distribute(change, owned, target, prior_target, open_close=flag,
                                   after_close=(1 if change > 0 else -1) in closed_directions)
                if flag == "CLOSE":
                    closed_directions.add(-1 if change > 0 else 1)
            else:
                # Dividends and bonus shares belong to the owners of the eligible long lots.
                weights = {g: q for g, q in owned.items() if q > ZERO}
                parts = split(change, weights)
            payments = split(net_cash, parts if change else weights)
            for g in BUCKETS:
                delta, paid = parts.get(g, ZERO), payments.get(g, ZERO)
                if not (delta or paid):
                    continue
                estimate = estimates.get(g, ZERO)
                if event["kind"] == "BONUS" and owned[g] > 0:
                    estimates[g] = estimate + delta * estimate / owned[g]
                elif delta * estimate < 0:
                    estimates[g] = estimate + (1 if delta > 0 else -1) * min(abs(estimate), abs(delta))
                prior_owned = owned[g]
                owned[g] += delta
                movements[g] += paid
                fills.append((day, code, event["id"], event["time"], event["kind"], NAMES[g],
                              delta, event["price"], paid, target.get(g, ZERO), prior_owned, owned[g],
                              target.get(g, ZERO) - prior_owned, event.get("side"), event.get("open_close"),
                              event.get("raw_qty")))
        if abs(sum(owned.values(), ZERO) - qty) > Decimal("0.000001"):
            raise ValueError(f"{code} 逐笔归属数量与 2602 收盘数量不符")
        bottom, remaining = cash.get("legacy_open", ZERO), cash.get("legacy_close", ZERO)
        carried = historical_allocations(old_otc, start, bottom)
        matched = historical_allocations(otc, owned, remaining)
        excluded = remaining - sum(matched.values(), ZERO)
        legacy_cash = cash.get("legacy_cash", ZERO)
        if carried and (previous is None or (remaining and close is None)):
            raise ValueError(f"{code} 历史对冲仓缺价，待补场内或互换估值")
        symbol_pnl = ZERO
        for g in BUCKETS:
            op, end = start.get(g, ZERO), owned[g]
            h0, h1 = carried.get(g, ZERO), matched.get(g, ZERO)
            old_exposure, exposure = old_otc.get(g, ZERO) + op + h0, otc.get(g, ZERO) + end + h1
            if abs(old_exposure) < Decimal("0.000001"):
                old_exposure = ZERO
            if abs(exposure) < Decimal("0.000001"):
                exposure = ZERO
            if not (op or end or h0 or h1 or g in movements or g in old_otc or g in otc):
                continue
            opening, closing = position_value(op, previous, 1), position_value(end, close, 1)
            pnl = None if opening is None or closing is None else closing - opening + movements[g]
            exposure_pnl = ZERO if not old_exposure else (
                old_exposure * (close - previous) if close is not None and previous is not None else None)
            symbol_pnl = total([symbol_pnl, pnl])
            # Only opening ownership earns today's return. Changes of use at the
            # close have no execution cash and cannot create retroactive profit.
            paid = legacy_cash * h0 / bottom if h0 else ZERO
            held = remaining * h0 / bottom if h0 else ZERO
            history = held * (close or ZERO) - h0 * (previous or ZERO) + paid
            historical[g] += history
            if bottom or remaining or qty:
                audit.setdefault(code, {})[g] = (qty + remaining, remaining, excluded, h0, h1,
                                                 held - h1, paid, history)
            pnl = total([pnl, history])
            by_group[g] = total([by_group[g], pnl])
            overnight[g] = total([overnight[g], exposure_pnl])
            symbols.append((day, code, NAMES[g], old_otc.get(g, ZERO), otc.get(g, ZERO), op + h0, end + h1,
                            old_exposure, exposure, previous, close, movements[g] + paid, pnl, exposure_pnl,
                            estimates.get(g, ZERO)))
        expected = cash.get("pnl", ZERO)
        if symbol_pnl is None or expected is None or abs(symbol_pnl - expected) >= CENT / 2:
            raise ValueError(f"{code} 2602 标的收益缺价或与账户核算不符")
        control += expected
        if any(owned.values()):
            next_state[code] = [{g: q for g, q in owned.items() if q}, {g: q for g, q in estimates.items() if q}]
    if abs(sum(by_group.values(), ZERO) - sum(historical.values(), ZERO) - control) >= CENT / 2:
        raise ValueError("三组归属扣除历史对冲收益后与 2602 当日净收益不符")
    return {"state": next_state, "symbols": symbols, "fills": fills, "cash": by_group,
            "exposure_pnl": overnight, "control": control, "historical": historical, "audit": audit}


PRICE_COLUMNS = ("业务间对冲补回", "剩余敞口损益划转", "其中剩余敞口损益（多头业务）")


def price_transfers(rows):
    """Allocate only the overnight price move. Cash, interest and inventory never move."""
    groups = defaultdict(dict)
    for row in rows:
        groups[row[1]][row[2]] = row
    adjustments = {}
    for code, pair in groups.items():
        loan = pair.get(NAMES["lending"])
        client = pair.get(NAMES["client_position"])
        if not loan or not client or loan[7] * client[7] >= ZERO:
            continue
        if loan[13] is None or client[13] is None:
            for g in METRICS:
                adjustments[code, g] = (None, None, None)
            continue
        matched = min(abs(loan[7]), abs(client[7]))
        change = loan[10] - loan[9]
        offset = matched * change * (-1 if loan[7] > 0 else 1)
        transfer = -loan[13] - offset
        adjustments[code, "lending"] = (offset, transfer, ZERO)
        adjustments[code, "client_position"] = (-offset, -transfer, loan[13] + client[13])
    return adjustments


CLOSING_COLUMNS = ("业务间对冲数量", "剩余敞口划转数量", "对冲后剩余敞口数量", "对冲后剩余敞口市值", "对冲核查")


def closing_exposures(rows):
    """Offset only opposite closing exposures. Neither the holdings nor the carry state changes."""
    pairs = defaultdict(dict)
    for row in rows:
        pairs[row[1]][row[2]] = row[8]
    result = {}
    for code, pair in pairs.items():
        loan = pair.get(NAMES["lending"], ZERO)
        client = pair.get(NAMES["client_position"], ZERO)
        if loan * client >= ZERO:
            continue
        offset = min(abs(loan), abs(client)) * (-1 if loan > 0 else 1)
        shift = -loan - offset
        result[code, NAMES["lending"]] = (offset, shift)
        result[code, NAMES["client_position"]] = (-offset, -shift)
    return result


def closing_detail(row, offsets, pending):
    offset, shift = offsets.get((row[1], row[2]), (ZERO, ZERO))
    remaining = row[8] + offset + shift
    value = position_value(remaining, row[10] if row[10] and row[10] > 0 else None, 1)
    notes = []
    if pending:
        notes.append("隔夜对冲缺价，保留调整前损益")
    if value is None:
        notes.append("剩余敞口缺收盘价")
    return offset, shift, remaining, value, " ".join(notes)


def top_moves(items):
    ranked = sorted(items, key=lambda item: (-abs(item[1]), item[0]))
    return "、".join(f"{code} {value / 10000:+.2f}" for code, value in ranked[:3])


def attribute(calendar, start, trace, otc, accounts, cache_root, *, detail_days=None, controls=None, facts=None):
    combined = {g: {} for g in METRICS}
    daily, symbols, fills, pairs = [], [], [], []
    state = None
    interrupted = False
    for prev, day in zip(calendar, calendar[1:]):
        if day < start:
            continue
        old = trace.get(prev, {}).get("exposure")
        current = trace.get(day, {}).get("exposure")
        result = None
        status = "缺相邻估值日报、场内流水或账户核算待补"
        cash = accounts.get(day)
        transfers = {}
        contributions = defaultdict(list)
        pending_prices = set()
        if interrupted and cash is not None and all(not item["open"] for item in cash.values()):
            state, interrupted = {}, False
        if interrupted:
            status = "此前有未归属的流水，待补档后从原归属续算"
        elif old is not None and current is not None and cash is not None:
            fresh = state is None
            fingerprint = digest([5, prev, day, old, current, cash, state])
            path = cache_root / f"{day}.json"
            try:
                saved = json.loads(path.read_text(encoding="utf-8"), object_hook=decode)
                if saved["inputs"] == fingerprint:
                    result = saved["result"]
            except (OSError, ValueError, KeyError, TypeError):
                pass
            try:
                if result is None:
                    result = attribution_day(day, old, current, cash, state or {}, fresh)
                    atomic_json(path, encode({"inputs": fingerprint, "result": result}))
                state = result["state"]
                # Closing ownership already contains the matched historical shares.
                trace[day]["exchange_gross"] = {}
                for owner, title in METRICS.items():
                    value = gross(position_value(r[6], r[10], 1) for r in result["symbols"] if r[2] == title)
                    if value is not None:
                        trace[day]["exchange_gross"][owner] = str(value)
                transfers = price_transfers(result["symbols"])
                show = detail_days is None or day in detail_days
                offsets = closing_exposures(result["symbols"]) if show else {}
                for row in result["symbols"]:
                    g = next(g for g, name in NAMES.items() if name == row[2])
                    asset = decimal_value(trace[day].get("asset_pnl", {}).get(row[1], {}).get(g, ZERO))
                    adj = transfers.get((row[1], g), (ZERO,) * 3)
                    pending = adj[0] is None
                    if pending:
                        pending_prices.add(row[1])
                    pnl = total([asset, row[12]] if pending else [asset, row[12], *adj[:2]])
                    if pnl:
                        contributions[g].append((row[1], pnl))
                    if show:
                        details = result["audit"].get(row[1], {}).get(g, (ZERO,) * 8)
                        symbols.append((*row, asset, pnl, *adj, *details,
                                        *closing_detail(row, offsets, pending)))
                if show:
                    fills.extend(result["fills"])
                status = "期初按前收敞口估算" if fresh and any(row[5] for row in result["symbols"]) else ""
                if any(row[2] == NAMES[PENDING] for row in result["symbols"]):
                    status += " 待归属见标的明细"
            except ValueError as exc:
                status = str(exc)
        if result is None and state is not None:
            if cash is not None and all(not item["close"] for item in cash.values()):
                state, interrupted = {}, False
            elif cash is None or any(item["events"] for item in cash.values()):
                interrupted = True
        if controls and day in controls and facts is not None:
            from .income_audit import audit_day
            pairs.extend(audit_day(day, facts.get(day, {}), cash or {}, trace[day], result, *controls[day]))
        pending_fof = trace[day].get("fof_pending", [])
        if pending_fof:
            status += " 财通未补回待核 " + "、".join(pending_fof)
        for g in BUCKETS:
            otc_value = otc[g].get(day) if g in METRICS else ZERO
            cash_value = result["cash"][g] if result else None
            changes = [amounts for (_, owner), amounts in transfers.items()
                       if owner == g and amounts[0] is not None]
            adj = [total([item[i] for item in changes]) for i in range(3)] if result else [None] * 3
            loan = Decimal(trace[day].get("loan", "0")) if g == "lending" else ZERO
            actual = total([otc_value, cash_value, *adj[:2], loan])
            issue = ""
            if pending_prices and g in METRICS:
                issue = "缺价未调整 " + "、".join(sorted(pending_prices))
            drivers = [(code, amounts[0]) for (code, owner), amounts in transfers.items()
                       if owner == g and amounts[0]]
            shown_adj = [None] * 3 if issue and not changes else adj
            if g in METRICS:
                combined[g][day] = actual
            asset_day = trace.get(day, {}).get("asset_pnl")
            asset = (total([decimal_value(per_code.get(g, ZERO)) for per_code in asset_day.values()])
                     if asset_day is not None and otc_value is not None else None)
            interest = otc_value - asset if otc_value is not None and asset is not None else None
            daily.append((day, NAMES[g], otc_value, cash_value, actual,
                          result["exposure_pnl"][g] if result else None,
                          result["control"] if result and g == PENDING else None,
                          " ".join(filter(None, (issue, status.strip(), trace[day]["notes"].get(g),
                                                *trace[day].get("fof_carried", {}).get(g, [])))),
                          asset, interest, total([asset, cash_value, *adj[:2]]), *shown_adj,
                          top_moves(contributions[g]), top_moves(drivers),
                          result["historical"][g] if result else None, loan))
    table_data = [
        ("业务归属日汇总", ("交易日", "业务", "场外四项收益", "2602归属收益", "合计实际收益",
         "其中隔夜敞口价格收益", "2602账户对照总收益", "状态", "场外资产收益", "场外利率收益", "标的敞口净收益（含对冲执行）", *PRICE_COLUMNS,
         "标的净收益前三（万元）", "对冲补回前三（万元）", "其中历史对冲仓收益", "另计借贷利息（元）"), daily),
        ("业务敞口明细", ("交易日", "标的", "业务", "期初场外净数量", "期末场外净数量", "2602期初数量", "2602期末数量",
         "期初净敞口", "期末原始净敞口", "昨收", "收盘", "实际净现金流", "2602归属收益", "其中隔夜敞口价格收益", "剩余期初估算数量",
         "场外资产收益", "标的敞口净收益（含对冲执行）", *PRICE_COLUMNS,
         "2602期末纳入实仓（标的）", "期末剩余底仓（标的）", "期末未匹配底仓（标的）", "期初历史对冲仓",
         "期末历史对冲仓", "收盘转出历史仓净数量", "其中历史仓净现金流", "其中历史对冲仓收益", *CLOSING_COLUMNS), symbols),
        ("2602逐笔归属", ("交易日", "标的", "流水ID", "成交时间", "类型", "业务", "归属数量", "成交价", "含费净现金流",
         "场外收盘对应目标", "分配前归属数量", "分配后归属数量", "分配前尚需对冲", "原成交方向", "原开平", "原流水数量"), fills)]
    tables = [(name, columns, [(date.fromisoformat(day), *row) for day, *row in rows]) for name, columns, rows in table_data]
    if facts is not None:
        from .income_audit import PAIR_COLUMNS
        tables.append(("场内外配对核查", PAIR_COLUMNS, pairs))
    return combined, tables
