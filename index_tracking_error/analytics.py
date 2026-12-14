"""Portfolio accounting, aligned daily tracking and order-size estimates."""

from collections import defaultdict
from math import floor, fsum, isclose, prod, sqrt
from statistics import stdev


def quote_index(quotes):
    result = {}
    for row in quotes:
        if row["source"] == "Wind 实时":
            continue
        key = row["asset"], row["symbol"], row["day"]
        existing = result.get(key)
        if existing is None or (row["source"].startswith("DDB") and not existing["source"].startswith("DDB")):
            result[key] = row
    return result


def quantities(rows):
    return {row["symbol"]: row["quantity"] for row in rows if row["quantity"]}


def current_positions(data):
    latest = data["snapshots"][-1] if data["snapshots"] else None
    positions = quantities(latest["rows"]) if latest else {}
    for trade in data["trades"]:
        if not latest or trade["date"] <= latest["day"]:
            continue
        shares = trade["quantity"] if trade["side"] == "buy" else -trade["quantity"]
        positions[trade["symbol"]] = positions.get(trade["symbol"], 0) + shares
    return {key: value for key, value in positions.items() if value}


MISSING_WEIGHT_LIMIT = 0.03


def can_carry(weight):
    return weight is not None and weight < MISSING_WEIGHT_LIMIT and not isclose(
        weight, MISSING_WEIGHT_LIMIT, rel_tol=1e-12
    )


def carry_note(count, weight):
    return f"{count} 只证券合计占证券市值 {weight:.2%}，沿用最近收盘价"


def missing_note(count, weight):
    suffix = f"，相关市值占比 {weight:.2%}，达到 {MISSING_WEIGHT_LIMIT:.0%} 上限" if weight is not None else ""
    return f"{count} 只证券缺有效收盘价{suffix}"


def stock_observations(quotes, before):
    daily = defaultdict(dict)
    latest = {}
    last_day = {}
    for (asset, code, day), row in quotes.items():
        if asset == "stock":
            daily[day][code] = row
            if day < before and day > last_day.get(code, ""):
                latest[code] = row["close"]
                last_day[code] = day
    return daily, latest


def valuation_marks(observed, latest, holdings, settlements=None):
    needed = {code: abs(size) for code, size in holdings.items()}
    for code, size in (settlements or {}).items():
        needed[code] = max(needed.get(code, 0), size)
    marks = {code: observed[code]["close"] for code in needed if code in observed}
    absent = sorted(needed.keys() - marks.keys())
    if not absent or any(code not in latest for code in absent):
        return marks, [], absent, None
    carried_value = fsum(needed[code] * latest[code] for code in absent)
    securities_value = fsum(abs(size) * (marks.get(code) or latest[code]) for code, size in holdings.items())
    weight = carried_value / securities_value if securities_value else None
    if not can_carry(weight):
        return marks, [], absent, weight
    marks.update((code, latest[code]) for code in absent)
    return marks, absent, [], weight


def reference_adjustments(positions, observed, prior_observed):
    adjustments = []
    for code, size in positions.items():
        today, prior = observed.get(code), prior_observed.get(code)
        if not today or not prior or not today.get("reference"):
            continue
        previous = prior["close"]
        reference = today["reference"]
        if abs(reference - previous) > max(0.011, previous * 0.0001):
            # Express the close movement on the exchange reference basis in the ledger.
            adjustments.append(size * today["close"] * (previous / reference - 1))
    return adjustments


def simulation(data, benchmark, days, coverage):
    if not data["snapshots"] or not days:
        return []
    snapshots = {snapshot["day"]: snapshot for snapshot in data["snapshots"]}
    trades = defaultdict(list)
    for trade in data["trades"]:
        trades[trade["date"]].append(trade)
    quotes = data["indexed_quotes"] if "indexed_quotes" in data else quote_index(data["quotes"])
    observations, latest = stock_observations(quotes, days[0])
    positions = {}
    cash = None
    estimated = started = False
    previous = None
    output = []
    for day in days:
        checkpoint = snapshots.get(day)
        observed = observations[day]
        if not started and checkpoint is None:
            latest.update((code, row["close"]) for code, row in observed.items())
            continue
        actual = quantities(checkpoint["rows"]) if checkpoint else {}
        day_trades = trades[day] if started else []
        traded = positions.copy()
        settlements = {}
        for trade in day_trades:
            code = trade["symbol"]
            shares = trade["quantity"] if trade["side"] == "buy" else -trade["quantity"]
            traded[code] = traded.get(code, 0) + shares
            if trade.get("price") is None:
                settlements[code] = settlements.get(code, 0) + abs(shares)
        traded = {code: size for code, size in traded.items() if size}
        if checkpoint:
            for code in traded.keys() | actual.keys():
                difference = abs(actual.get(code, 0) - traded.get(code, 0))
                if difference:
                    settlements[code] = max(settlements.get(code, 0), difference)
        marks, carry, _, carry_weight = valuation_marks(observed, latest, actual if checkpoint else traded, settlements)
        latest.update((code, row["close"]) for code, row in observed.items())
        issues = []
        inferred_flow = 0.0
        close_rebalance = 0
        day_estimated = bool(carry)
        reset = False
        adjustments = []
        if not started:
            started = True
            positions = actual
            cash = checkpoint["cash"] if checkpoint["cash"] is not None else 0.0
            estimated = checkpoint["cash"] is None
            reset = True
            if estimated:
                issues.append("期初现金未录入，按 0 元建账")
        else:
            adjustments = reference_adjustments(positions, observed, observations[previous["day"]])
            for trade in day_trades:
                code = trade["symbol"]
                shares = trade["quantity"] * (1 if trade["side"] == "buy" else -1)
                cost = trade.get("price")
                if cost is None:
                    cost = marks.get(code)
                    day_estimated = True
                    estimated = True
                    if cost is None:
                        issues.append("成交价与收盘价均缺失")
                    else:
                        price_basis = "最近收盘价" if code in carry else "收盘价"
                        issues.append(f"缺成交价，采用{price_basis}计算")
                cash = cash - shares * cost - trade["fee"] if cash is not None and cost else None
            positions = traded
            recorded_cash = checkpoint["cash"] if checkpoint else None
            if adjustments and cash is not None and (recorded_cash is None or positions != actual):
                cash += fsum(adjustments)
                estimated = day_estimated = True
                issues.append(f"{len(adjustments)} 只证券按行情昨收口径衔接")
            elif adjustments and recorded_cash is not None and positions == actual:
                cash = recorded_cash
                estimated = False
                issues.append("按当日持仓和现金核对昨收口径")
            if checkpoint:
                changes = {code: actual.get(code, 0) - positions.get(code, 0)
                           for code in actual.keys() | positions.keys()}
                changes = {code: quantity for code, quantity in changes.items() if quantity}
                missing_settlement = [code for code in changes if code not in marks]
                if changes and cash is not None and not missing_settlement:
                    cash -= fsum(change * marks[code] for code, change in changes.items())
                    positions = actual
                    close_rebalance = len(changes)
                    closing_cash = recorded_cash if recorded_cash is not None else max(0.0, cash)
                    inferred_flow = closing_cash - cash
                    cash = closing_cash
                    estimated = recorded_cash is None
                    issues.append(f"{close_rebalance} 只证券的持仓差额按收盘价调仓")
                    if abs(inferred_flow) > 0.01:
                        issues.append("现金差额按收盘资金变动处理")
                elif changes or recorded_cash is not None and cash is None:
                    positions = actual
                    cash = recorded_cash
                    estimated = recorded_cash is None
                    reset = True
                    issues.append("调仓缺收盘价，按快照建立新基准" if missing_settlement else
                                  "持仓或现金与流水存在差额，按快照建立新基准")
                elif recorded_cash is not None:
                    inferred_flow = recorded_cash - cash
                    cash = recorded_cash
                    estimated = False
                    if abs(inferred_flow) > 0.01:
                        day_estimated = True
                        issues.append("现金差额按收盘资金变动处理")
            if estimated and recorded_cash is None and cash is not None and cash < 0 and not reset:
                inferred_flow = -cash
                cash = 0.0
                issues.append("现金不足部分按收盘资金补入处理")
        equity = None
        missing = sorted(code for code in positions if code not in marks)
        if carry:
            issues.append(carry_note(len(carry), carry_weight))
        if any(size < 0 for size in positions.values()):
            issues.append("卖出数量超出已知持仓，请补充相应日期之前的持仓或流水")
        elif missing:
            issues.append(missing_note(len(missing), carry_weight))
        elif cash is None:
            issues.append("缺可计算的现金余额")
        else:
            equity = cash + fsum(size * marks[code] for code, size in positions.items())
        benchmark_quote = quotes.get(("index", benchmark, day))
        index_close = benchmark_quote["close"] if benchmark_quote else None
        if index_close is None:
            issues.append("缺指数收盘")
        if estimated and not (reset or issues):
            issues.append("现金按上日余额和当日流水计算" if day_trades else "沿用上日现金余额")
        daily = index_daily = active = None
        if (not reset and previous and previous["equity"] is not None and previous["equity"] > 0
                and equity is not None and equity - inferred_flow >= 0):
            daily = (equity - inferred_flow) / previous["equity"] - 1
        if previous and previous["index_close"] and index_close:
            index_daily = index_close / previous["index_close"] - 1
        if daily is not None and index_daily is not None:
            active = daily - index_daily
        quality = ("基准" if reset and equity is not None and index_close else "缺口" if active is None
                   else "收盘调仓估算" if close_rebalance else "估算" if estimated or day_estimated
                   or not previous["reconciled"] else "正式")
        calculation = "采用持仓和收盘价计算"
        if quality == "基准":
            calculation = "以当日收盘权益为基准"
        elif day_trades and all(trade.get("price") is not None for trade in day_trades):
            calculation = "采用实际成交价和收盘价计算"
        item = {"day": day, "equity": equity, "index_close": index_close, "portfolio": daily,
                "benchmark": index_daily, "active": active, "quality": quality,
                "reconciled": not estimated and not day_estimated and cash is not None,
                "calculation": calculation, "issues": list(dict.fromkeys(issues)), "missing": missing[:10], "carried": carry,
                "close_rebalance": close_rebalance}
        output.append(item)
        previous = item
    return output


def metrics(rows, window):
    period = rows[-window:]
    paired = [row for row in period if row["active"] is not None]
    complete = len(paired) == window
    quality = ("正式" if complete and all(row["quality"] == "正式" for row in period)
               else "估算" if complete else "样本不足")
    return {
        "window": window, "samples": len(paired), "quality": quality,
        "te": sqrt(252) * stdev([row["active"] for row in paired]) if complete else None,
        "excess": (prod(1 + row["portfolio"] for row in period)
                   - prod(1 + row["benchmark"] for row in period)) if complete else None,
        "latest_active": rows[-1]["active"] if rows else None,
        "latest_day": rows[-1]["day"] if rows else None,
    }


def window_statistics(period):
    pairs = [row for row in period if row["active"] is not None]
    index_gaps = [row["day"] for row in period if row["benchmark"] is None]
    fund_gaps = [row["day"] for row in period if row["portfolio"] is None]
    fund = prod(1 + row["portfolio"] for row in period) - 1 if period and not fund_gaps else None
    index = prod(1 + row["benchmark"] for row in period) - 1 if period and not index_gaps else None
    return {"days": len(period), "samples": len(pairs),
            "te": sqrt(252) * stdev(row["active"] for row in pairs) if len(pairs) >= 2 and not index_gaps else None,
            "portfolio_return": fund, "index_return": index,
            "excess": fund - index if fund is not None and index is not None else None,
            "last_pair": pairs[-1]["day"] if pairs else None,
            "index_gaps": index_gaps, "fund_gaps": fund_gaps,
            "estimated_days": sum(row["quality"] in {"估算", "收盘调仓估算"} for row in period),
            "zero_days": sum(bool(row.get("zero_return")) for row in period),
            "carry_days": sum(bool(row.get("carried")) for row in period)}


def actual_window(daily, start, end):
    baseline = next((row["day"] for row in daily if row["equity"] is not None and row["equity"] > 0), None)
    period = [row for row in daily if baseline and row["day"] > baseline and start <= row["day"] <= end]
    return {**window_statistics(period), "start": start, "end": end, "baseline": baseline,
            "first_day": period[0]["day"] if period else None, "daily": period}


def history_replay(data, benchmark, days, start, end):
    """Replay the most recent quantities at a single closing-weight vector."""
    positions = current_positions(data)
    opening = data.get("opening")
    if opening:
        excluded = {row["symbol"] for row in opening["excluded"]}
        positions = {code: size for code, size in positions.items() if code not in excluded}
    quote = data["indexed_quotes"] if "indexed_quotes" in data else quote_index(data["quotes"])
    latest = data["snapshots"][-1] if data["snapshots"] else None
    after_snapshot = [row for row in data["trades"] if latest and row["date"] > latest["day"]]
    result = {**window_statistics([]), "start": start, "end": end, "quote_day": end if days else None,
              "prior_day": days[0] if days else None,
              "position_day": max([latest["day"], *(row["date"] for row in after_snapshot)]) if latest else None,
              "days": len(days[1:]), "samples": 0, "weights": [], "cash_weight": None,
              "te": None, "excess": None, "latest_active": None, "latest_day": None, "daily": []}
    if not positions or not days:
        result["issue"] = "导入有效持仓并同步历史行情后进行回放"
        return result
    observations, anchor_prior = stock_observations(quote, end)
    anchor, anchor_carry, missing, anchor_weight = valuation_marks(observations[end], anchor_prior, positions)
    if missing or any(shares < 0 for shares in positions.values()):
        result["issue"] = "权重估值日有 " + missing_note(len(missing), anchor_weight) if missing else "当前持仓出现负股数，请核对"
        return result
    values = {code: shares * anchor[code] for code, shares in positions.items()}
    cash = latest["cash"] if not after_snapshot else None
    securities_value = fsum(values.values())
    basis = securities_value + (cash or 0.0)
    if basis <= 0:
        result["issue"] = "当前持仓市值不足以计算权重"
        return result
    weights = {code: value / basis for code, value in values.items()}
    result["weights"] = sorted(weights.items(), key=lambda entry: (-entry[1], entry[0]))
    result["cash_weight"] = cash / basis if cash is not None else None
    result["anchor_carried"] = anchor_carry
    latest = {}
    for prior in sorted(day for day in observations if day < days[0]):
        latest.update((code, row["close"]) for code, row in observations[prior].items())
    latest.update((code, record["close"]) for code, record in observations[days[0]].items())
    # A small position without an earlier close contributes zero until a price pair exists.
    def unavailable(day):
        absent = weights.keys() - observations[day].keys()
        if absent and not can_carry(fsum(values[k] for k in absent) / securities_value):
            return absent
        return set()

    previous_gap = unavailable(days[0])
    for prior, day in zip(days, days[1:]):
        current_index = quote.get(("index", benchmark, day))
        previous_index = quote.get(("index", benchmark, prior))
        carry = []
        missing = []
        unpriced = []
        changes = []
        for code, weight in weights.items():
            yesterday = latest.get(code)
            current = observations[day].get(code)
            if current and yesterday:
                ref = current.get("reference") if code in observations[prior] else None
                denominator = ref or yesterday
                changes.append(weight * (current["close"] / denominator - 1))
            elif not current and yesterday:
                carry.append(code)
            else:
                unpriced.append(code)
        latest.update((code, record["close"]) for code, record in observations[day].items())
        issues = []
        affected = carry + unpriced
        carry_weight = fsum(values[code] for code in affected) / securities_value if affected else None
        if affected and not can_carry(carry_weight):
            missing = affected
            carry = []
            unpriced = []
        if unpriced:
            issues.append(f"{len(unpriced)} 只无前收，缺价合计低于 3%，保留权重并按零收益估算")
        if missing:
            issues.append(missing_note(len(missing), carry_weight))
        if carry:
            issues.append(carry_note(len(carry), fsum(values[k] for k in carry) / securities_value))
        if not current_index or not previous_index:
            issues.append("指数缺相邻日行情")
        # A price change across a non-carryable gap is not a one-day return.
        if previous_gap:
            issues.append(f"前一交易日 {prior} 缺有效估值")
            missing = sorted(previous_gap.union(missing))
        previous_gap = unavailable(day)
        portfolio = None if missing else fsum(changes)
        index = current_index["close"] / previous_index["close"] - 1 if current_index and previous_index else None
        result["daily"].append({"day": day, "portfolio": portfolio, "benchmark": index,
                                "active": portfolio - index if portfolio is not None and index is not None else None,
                                "equity": None, "quality": "缺口" if missing or index is None else "历史模拟",
                                "missing_weight": carry_weight, "issues": issues,
                                "missing": missing[:10], "carried": carry, "zero_return": unpriced})
    result.update(window_statistics(result["daily"]))
    valid = [row for row in result["daily"] if row["active"] is not None]
    if valid:
        result.update(latest_day=valid[-1]["day"], latest_active=valid[-1]["active"])
    if result["index_gaps"]:
        result["issue"] = "指数行情有缺口，待补齐后计算跟踪误差和累计超额"
    elif result["fund_gaps"]:
        result["issue"] = "窗口含缺价日，跟踪误差使用有效日"
    return result


def order_lot(symbol, size):
    if symbol.startswith(("688", "689")) and symbol.endswith(".SH"):
        return floor(size) if size >= 200 else 0
    return floor(size / 100) * 100


def basket(data, notional, as_of, *, rounded):
    return size_basket(notional, rounded, **basket_inputs(data, as_of))


def basket_inputs(data, as_of):
    positions = current_positions(data)
    weights = {row["symbol"]: row for row in (data["weights"] or {"rows": []})["rows"]}
    blacklist = {row["symbol"]: row for row in (data["blacklist"] or {"rows": []})["rows"]}
    identifiers = set(weights) | set(positions)
    quotes = data["indexed_quotes"] if "indexed_quotes" in data else quote_index(data["quotes"])
    anchor = data["snapshots"][0] if data["snapshots"] else None
    opening_quotes = {}
    if anchor:
        for row in anchor["rows"]:
            if row["quantity"] <= 0:
                continue
            quote = quotes.get(("stock", row["symbol"], anchor["day"]))
            if "price" in row:
                opening_quotes[row["symbol"]] = (row["price"], "实录")
            elif quote:
                opening_quotes[row["symbol"]] = (quote["close"], quote["source"].split(" ")[0] + " 收盘价")
    live = {row["symbol"]: row for row in data["quotes"]
            if row["day"] == as_of and row["source"] == "Wind 实时" and row["asset"] == "stock"}
    price_day = max((day for asset, code, day in quotes if asset == "stock" and code in identifiers), default="")
    prices = {code: live.get(code) or quotes.get(("stock", code, price_day)) for code in identifiers}
    return dict(positions=positions, weights=weights, blacklist=blacklist, opening_quotes=opening_quotes,
                price_day=price_day, prices=prices, live_count=len(live))


def size_basket(notional, rounded, *, positions, weights, blacklist, opening_quotes, price_day, prices, live_count):
    protected = {code: size for code, size in positions.items() if code in blacklist and size > 0}
    locked_missing = [code for code in protected if not prices[code]]
    reserved = None if locked_missing else fsum(size * prices[code]["close"] for code, size in protected.items())
    remaining = None if reserved is None else max(0.0, notional - reserved)
    eligible_weight = fsum(row["weight"] for code, row in weights.items() if code not in blacklist)
    rows = []
    for code in sorted(prices, key=lambda k: (-weights.get(k, {}).get("weight", 0), k)):
        row = weights.get(code, {})
        price_row = prices[code]
        price = price_row["close"] if price_row else None
        held = positions.get(code, 0)
        blocked = code in blacklist
        opening, opening_source = opening_quotes.get(code, (None, ""))
        target_weight = row.get("weight", 0) / eligible_weight if eligible_weight and not blocked else 0.0
        target = buy = amount = difference = None
        if blocked:
            target, buy, amount, difference = held, 0, 0, 0
        elif not row and weights:
            target, buy, amount, difference = 0, 0, 0, -held
        elif price and remaining is not None and weights:
            target = remaining * target_weight / price
            difference = target - held
            raw = max(0, difference)
            buy = order_lot(code, raw) if rounded else raw
            amount = buy * price
        rows.append({"symbol": code, "name": row.get("name") or blacklist.get(code, {}).get("name", ""),
                     "held": held, "weight": row.get("weight"), "target": target, "price": price,
                     "opening": opening, "opening_source": opening_source,
                     "allocation": (remaining * target_weight / notional if notional and remaining is not None
                                    and not blocked and weights else None),
                     "price_source": price_row["source"] if price_row else "",
                     "price_day": price_row["day"] if price_row else "", "difference": difference, "buy": buy,
                     "amount": amount, "blocked": blocked, "reason": blacklist.get(code, {}).get("reason", "")})
    tail = fsum(max(0, row["difference"] - row["buy"]) * row["price"] for row in rows
               if rounded and row["buy"] is not None and row["difference"] and row["price"])
    return {"rows": rows, "price_day": price_day, "reserved": reserved, "locked_missing": locked_missing,
            "price_missing": sum(row["price"] is None for row in rows if not row["blocked"]),
            "notional_below_reserved": reserved is not None and reserved > notional,
            "live_count": live_count, "buy_amount": fsum(row["amount"] or 0 for row in rows), "round_tail": tail}
