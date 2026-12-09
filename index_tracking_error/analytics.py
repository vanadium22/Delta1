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
                    cost = quote and quote.get("open")
                    estimated = True
                    issues.append("有成交价用当日开盘参考价估算" if cost else "有流水缺成交价及当日开盘参考价")
                positions[code] = positions.get(code, 0) + shares
                cash = cash - shares * cost - trade["fee"] if cash is not None and cost else None
            positions = {code: size for code, size in positions.items() if size}
            if checkpoint:
                actual = quantities(checkpoint["rows"])
                recorded_cash = checkpoint["cash"]
                discrepant = (actual != positions or recorded_cash is not None and
                               (cash is None or estimated or abs(cash - recorded_cash) > 0.01))
                if discrepant:
                    positions = actual
                    cash = recorded_cash
                    estimated = recorded_cash is None
                    reset = True
                    issues.append("持仓或现金快照与流水有差异，当日从快照重建基准")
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
                equity is not None and equity > 0):
            daily = equity / previous["equity"] - 1
        if not reset and previous and previous["index_close"] and index_close:
            index_daily = index_close / previous["index_close"] - 1
        if daily is not None and index_daily is not None:
            active = daily - index_daily
        quality = ("基准" if reset and equity and index_close else "缺口" if active is None
                   else "估算" if estimated or not confirmed or not previous["reconciled"] else "正式")
        item = {"day": day, "equity": equity, "index_close": index_close, "portfolio": daily,
                "benchmark": index_daily, "active": active, "quality": quality,
                "reconciled": not estimated and cash is not None,
                "issues": list(dict.fromkeys(issues)), "missing": missing[:10]}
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
            elif quote and quote.get("open"):
                opening_quotes[row["symbol"]] = (quote["open"], quote["source"].split(" ")[0] + " 估算")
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
