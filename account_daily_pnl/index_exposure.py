"""Calculate daily index and 5524 exposure for the workbook and chart."""

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import NamedTuple

from .business_size import gross, scale
from .index_positions import INDEX_NAMES, LONG, SHORT, decimal_value
from .ledger import ZERO, total
from .position_reconciliation import difference, exchange_by_index, negative
from .prices import resolve
from .reporting import chart_days


INDEX_EXPOSURE_SHEET = "指数敞口日汇总"
INDEX_PROFIT_SHEET = "指增收益日汇总"
EXPOSURE_COLUMNS = (
    "交易日", "指数代码", "指数名称", "头寸来源", "方向", "5524手数", "折算数量（指数单位）",
    "指数收盘点位", "点位来源", "按指数点位折算敞口（元）", "实际市值或期货估值名本（元）", "当日盈亏（元）", "状态",
)
PROFIT_COLUMNS = ("交易日", "客户指增（元）", "场外对冲（元）", "5524场内对冲（元）", "指增合计（元）", "状态")


class Leg(NamedTuple):
    quantity: Decimal | None
    market: Decimal | None
    pnl: Decimal | None
    lots: Decimal | None = None


def otc_leg(values, code, side, has_prior):
    if values is None:
        return Leg(None, None, None)
    if code not in values:
        return Leg(ZERO, ZERO, ZERO if has_prior else None)
    quantity, _, marked, pnl = map(decimal_value, values[code][side])
    return Leg(quantity, marked, pnl if has_prior else None)


def exchange_leg(values, code, side):
    if values is None:
        return Leg(None, None, None)
    lots, quantity, market, pnl = values.get((code, side), (ZERO,) * 4)
    return Leg(quantity, market, pnl, lots)


def total_leg(legs):
    return Leg(*(total([leg[field] for leg in legs]) for field in range(3)))


def exposure_summary(calendar, start, components, account_positions, root=None, config=None, no_wind=False):
    days = chart_days(calendar, start)
    names, prices, positions, missing = {}, {}, {}, set()
    covered = set()
    for day in days:
        snapshot = components.get(day, {})
        direct = snapshot.get("index")
        futures = snapshot.get("otc_futures", {})
        equity = exchange_by_index(account_positions.get(day, {}).get("5524"))
        if direct is not None and equity is not None:
            covered.add(day)
        indexes = (direct or {}).keys() | (futures or {}).keys() | {code for code, _ in (equity or {})}
        names.update({code: info["name"] for code, info in (direct or {}).items()})
        for code in indexes:
            records = []
            for side in (LONG, SHORT):
                direct_leg = otc_leg(direct, code, side, snapshot.get("has_prior"))
                account_leg = exchange_leg(equity, code, side)
                future_leg = otc_leg(futures, code, side, snapshot.get("has_prior"))
                legs = (direct_leg, future_leg, account_leg)
                records.append((*legs, total_leg(legs)))
            positions[day, code] = records
            close = decimal_value(snapshot.get("index_closes", {}).get(code))
            if close is not None:
                prices[day, code] = close, "互换日报同日指数估值价"
            elif any(leg.quantity for row in records for leg in row):
                missing.add((day, code))
            names.setdefault(code, INDEX_NAMES.get(code, code))

    if missing and root is not None:
        try:
            marks, notes = resolve(missing, root, config or {}, no_wind=no_wind, session_days=calendar)
        except (OSError, ValueError) as exc:
            print(f"指数点位补查待核：{exc}", flush=True)
        else:
            prices.update(marks)
            for note in notes:
                print(f"指数点位补查：{note}", flush=True)

    rows = []
    net_by_day, direct_shorts = defaultdict(list), defaultdict(list)
    direct_marks, futures_net = defaultdict(list), defaultdict(list)
    labels = ("指数本身", "场外股指期货", "场内5524", "合计")
    for (day, code), records in sorted(positions.items()):
        price, source = prices.get((day, code), (None, None))
        long, short = records
        direct_shorts[day].append(short[0].market)
        direct_marks[day].extend((long[0].market, short[0].market))
        # Offset futures across venues and expiries only within this underlying index.
        futures_net[day].append(difference(total([long[1].market, long[2].market]),
                                           total([short[1].market, short[2].market])))
        for label, (long, short) in zip(labels, zip(*records)):
            net = Leg(difference(long.quantity, short.quantity), difference(long.market, short.market),
                      total([long.pnl, short.pnl]), difference(long.lots, short.lots))
            signed_short = Leg(negative(short.quantity), negative(short.market), short.pnl, negative(short.lots))
            for side, leg in ((LONG, long), (SHORT, signed_short), ("净额", net)):
                index_mark = ZERO if leg.quantity == ZERO else (
                    leg.quantity * price if leg.quantity is not None and price is not None else None)
                if label == "合计" and side == "净额":
                    net_by_day[day].append((leg.market, index_mark))
                status = "；".join(message for missing_value, message in (
                    (leg.quantity is None, "数量或来源待补"),
                    (leg.market is None, "实际市值待补"),
                    (leg.quantity is not None and leg.quantity != ZERO and price is None, "同日指数点位待补"),
                    (leg.pnl is None, "单日盈亏待补"),
                ) if missing_value)
                rows.append((date.fromisoformat(day), code, INDEX_NAMES.get(code, names[code]), label, side, leg.lots,
                             leg.quantity, price, source, index_mark, leg.market, leg.pnl, status))
    chart_rows = []
    for day in days:
        net = index_mark = single_side = None
        if day in covered:
            net = total([market for market, _ in net_by_day[day]])
            index_mark = total([mark for _, mark in net_by_day[day]])
            single_side = total(direct_shorts[day])
        ratio = net / single_side if net is not None and single_side else None
        size = None
        if day in covered and components[day].get("otc_futures", {}) is not None:
            size = scale(gross(direct_marks[day]), gross(futures_net[day]))
        chart_rows.append({"day": day, "size": size, "net": net, "index_mark": index_mark, "single_side": single_side, "ratio": ratio})
    return (INDEX_EXPOSURE_SHEET, EXPOSURE_COLUMNS, rows), chart_rows


def index_profit_table(calendar, start, business_daily):
    fields = ("customer", "otc_hedge", "on_exchange_hedge", "business_total")
    rows = []
    for day in chart_days(calendar, start):
        record = business_daily.get(day)
        amounts = [decimal_value(record["pnl"][key]) for key in fields] if record else [None] * len(fields)
        notes = "；".join(record["notes"]) if record else ""
        rows.append((date.fromisoformat(day), *amounts, notes or ("日收益待补" if amounts[-1] is None else "")))
    return INDEX_PROFIT_SHEET, PROFIT_COLUMNS, rows
