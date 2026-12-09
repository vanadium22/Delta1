"""Portfolio accounting, aligned daily tracking and order-size estimates."""

from collections import defaultdict
from math import floor, fsum, prod, sqrt
from statistics import stdev


def quote_index(quotes):
    result = {}
    for row in sorted(quotes, key=lambda row: not row["source"].startswith("DDB")):
        if row["source"] == "Wind 实时":
            continue
        result.setdefault((row["asset"], row["symbol"], row["day"]), row)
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


def simulation(data, benchmark, days, coverage):
    if not data["snapshots"]:
        return []
    snapshots = {snapshot["day"]: snapshot for snapshot in data["snapshots"]}
    trades = defaultdict(list)
    for trade in data["trades"]:
        trades[trade["date"]].append(trade)
    quotes = quote_index(data["quotes"])
    positions = {}
    cash = None
    estimated = started = False
    previous = None
    output = []
    for day in days:
        checkpoint = snapshots.get(day)
        issues = []
        reset = False
        close_rebalance = 0
        inferred_flow = 0.0
        if not started:
            if checkpoint is None:
                continue
            started = True
            positions = quantities(checkpoint["rows"])
            cash = checkpoint["cash"] if checkpoint["cash"] is not None else 0.0
            estimated = checkpoint["cash"] is None
            reset = True
        else:
            corporate_action = []
            if previous:
                for code in positions:
                    current = quotes.get(("stock", code, day))
                    prior = quotes.get(("stock", code, previous["day"]))
                    if current and prior and current.get("reference") and abs(current["reference"] - prior["close"]) > 0.011:
                        corporate_action.append(code)
            if corporate_action:
                cash = None
                issues.append(f"{len(corporate_action)} 只证券昨收参考价变化，待核对分红送转和现金")
            for trade in trades[day]:
                code = trade["symbol"]
                shares = trade["quantity"] * (1 if trade["side"] == "buy" else -1)
                quote = quotes.get(("stock", code, day))
                cost = trade.get("price")
                if cost is None:
                    cost = quote and quote["close"]
                    estimated = True
                    issues.append("缺成交价，按当日收盘价估算" if cost else "有流水缺成交价及当日收盘价")
                positions[code] = positions.get(code, 0) + shares
                cash = cash - shares * cost - trade["fee"] if cash is not None and cost else None
            positions = {code: size for code, size in positions.items() if size}
            if checkpoint:
                actual = quantities(checkpoint["rows"])
                recorded_cash = checkpoint["cash"]
                changes = {code: actual.get(code, 0) - positions.get(code, 0)
                           for code in actual.keys() | positions.keys()}
                changes = {code: quantity for code, quantity in changes.items() if quantity}
                missing_settlement = [code for code in changes if ("stock", code, day) not in quotes]
                if changes and cash is not None and not missing_settlement and not corporate_action:
                    cash -= fsum(change * quotes["stock", code, day]["close"] for code, change in changes.items())
                    positions = actual
                    close_rebalance = len(changes)
                    closing_cash = recorded_cash if recorded_cash is not None else max(0.0, cash)
                    inferred_flow = closing_cash - cash
                    cash = closing_cash
                    estimated = recorded_cash is None
                    issues.append(f"{close_rebalance} 只证券的持仓差额按当日收盘价调仓")
                    if abs(inferred_flow) > 0.01:
                        issues.append("现金差额按收盘时点资金变动估算")
                elif changes or recorded_cash is not None and (
                    cash is None or estimated or abs(cash - recorded_cash) > 0.01
                ):
                    positions = actual
                    cash = recorded_cash
                    estimated = recorded_cash is None
                    reset = True
                    issues.append("调仓缺收盘价，当日从快照重建基准" if missing_settlement else
                                  "持仓或现金快照与流水有差异，当日从快照重建基准")
        equity = None
        missing = [code for code in positions if ("stock", code, day) not in quotes]
        if any(size < 0 for size in positions.values()):
            issues.append("流水推导出负持仓，待核对")
        elif missing:
            issues.append(f"{len(missing)} 只持仓缺收盘价")
        elif cash is None:
            issues.append("缺现金依据，待补有效快照")
        else:
            equity = cash + fsum(size * quotes["stock", code, day]["close"] for code, size in positions.items())
        benchmark_quote = quotes.get(("index", benchmark, day))
        index_close = benchmark_quote["close"] if benchmark_quote else None
        if not index_close:
            issues.append("缺指数收盘")
        confirmed = bool(coverage and day <= coverage)
        if not confirmed and not reset:
            issues.append("当日流水覆盖尚未确认")
        if estimated:
            issues.append("现金或成交价含估算")
        daily = index_daily = active = None
        if (not reset and previous and previous["equity"] is not None and previous["equity"] > 0 and
                equity is not None and equity - inferred_flow > 0):
            daily = (equity - inferred_flow) / previous["equity"] - 1
        if not reset and previous and previous["index_close"] and index_close:
            index_daily = index_close / previous["index_close"] - 1
        if daily is not None and index_daily is not None:
            active = daily - index_daily
        quality = ("基准" if reset and equity and index_close else "缺口" if active is None
                   else "收盘调仓估算" if close_rebalance
                   else "估算" if estimated or not confirmed or not previous["reconciled"] else "正式")
        item = {"day": day, "equity": equity, "index_close": index_close, "portfolio": daily,
                "benchmark": index_daily, "active": active, "quality": quality,
                "reconciled": not estimated and cash is not None,
                "issues": list(dict.fromkeys(issues)), "missing": missing[:10], "close_rebalance": close_rebalance}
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


def history_replay(data, benchmark, days, start, end):
    """Replay the most recent quantities at a single closing-weight vector."""
    positions = current_positions(data)
    quote = quote_index(data["quotes"])
    latest = data["snapshots"][-1] if data["snapshots"] else None
    after_snapshot = [row for row in data["trades"] if latest and row["date"] > latest["day"]]
    result = {"start": start, "end": end, "quote_day": end if days else None,
              "position_day": max([latest["day"], *(row["date"] for row in after_snapshot)]) if latest else None,
              "days": len(days[1:]), "samples": 0, "weights": [], "cash_weight": None,
              "te": None, "excess": None, "latest_active": None, "latest_day": None, "daily": []}
    if not positions or not days:
        result["issue"] = "导入有效持仓并同步历史行情后进行回放"
        return result
    missing = [code for code in positions if ("stock", code, end) not in quote]
    if missing or any(shares < 0 for shares in positions.values()):
        result["issue"] = f"权重估值日有 {len(missing)} 只持仓缺价" if missing else "当前持仓出现负股数，请核对"
        return result
    values = {code: shares * quote["stock", code, end]["close"] for code, shares in positions.items()}
    cash = latest["cash"] if not after_snapshot else None
    basis = fsum(values.values()) + (cash or 0.0)
    if basis <= 0:
        result["issue"] = "当前持仓市值不足以计算权重"
        return result
    weights = {code: value / basis for code, value in values.items()}
    result["weights"] = sorted(weights.items(), key=lambda entry: (-entry[1], entry[0]))
    result["cash_weight"] = cash / basis if cash is not None else None
    for prior, day in zip(days, days[1:]):
        current_index = quote.get(("index", benchmark, day))
        previous_index = quote.get(("index", benchmark, prior))
        omitted = 0
        changes = []
        for code, weight in weights.items():
            yesterday = quote.get(("stock", code, prior))
            current = quote.get(("stock", code, day))
            if yesterday and current:
                denominator = current.get("reference") or yesterday["close"]
                changes.append(weight * (current["close"] / denominator - 1))
            else:
                omitted += 1
        issues = []
        if omitted:
            issues.append(f"{omitted} 只证券缺相邻日行情")
        if not current_index or not previous_index:
            issues.append("指数缺相邻日行情")
        portfolio = None if issues else fsum(changes)
        index = None if issues else current_index["close"] / previous_index["close"] - 1
        result["daily"].append({"day": day, "portfolio": portfolio, "benchmark": index,
                                "active": None if issues else portfolio - index, "equity": None,
                                "quality": "缺口" if issues else "历史模拟", "issues": issues})
    valid = [row for row in result["daily"] if row["active"] is not None]
    result["samples"] = len(valid)
    if len(valid) >= 2:
        result["te"] = sqrt(252) * stdev(row["active"] for row in valid)
    if valid:
        result.update(latest_day=valid[-1]["day"], latest_active=valid[-1]["active"])
    if len(valid) == len(result["daily"]) and valid:
        result["excess"] = prod(1 + row["portfolio"] for row in valid) - prod(1 + row["benchmark"] for row in valid)
    elif valid:
        result["issue"] = "窗口含缺价日，跟踪误差使用有效日"
    return result


def order_lot(symbol, size):
    if symbol.startswith(("688", "689")) and symbol.endswith(".SH"):
        return floor(size) if size >= 200 else 0
    return floor(size / 100) * 100


def basket(data, notional, as_of, *, rounded):
    positions = current_positions(data)
    weights = {row["symbol"]: row for row in (data["weights"] or {"rows": []})["rows"]}
    blacklist = {row["symbol"]: row for row in (data["blacklist"] or {"rows": []})["rows"]}
    identifiers = set(weights) | set(positions)
    quotes = quote_index(data["quotes"])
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
                opening_quotes[row["symbol"]] = (quote["close"], quote["source"].split(" ")[0] + " 收盘估算")
    live = {row["symbol"]: row for row in data["quotes"]
            if row["day"] == as_of and row["source"] == "Wind 实时" and row["asset"] == "stock"}
    price_day = max((day for asset, code, day in quotes if asset == "stock" and code in identifiers), default="")
    prices = {code: live.get(code) or quotes.get(("stock", code, price_day)) for code in identifiers}
    protected = {code: size for code, size in positions.items() if code in blacklist and size > 0}
    locked_missing = [code for code in protected if not prices[code]]
    reserved = None if locked_missing else fsum(size * prices[code]["close"] for code, size in protected.items())
    remaining = None if reserved is None else max(0.0, notional - reserved)
    eligible_weight = fsum(row["weight"] for code, row in weights.items() if code not in blacklist)
    rows = []
    for code in sorted(identifiers, key=lambda k: (-weights.get(k, {}).get("weight", 0), k)):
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
            "live_count": len(live), "buy_amount": fsum(row["amount"] or 0 for row in rows), "round_tail": tail}
