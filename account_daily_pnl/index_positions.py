"""Full index positions and comparable daily PnL from the swap valuation sheet."""

from decimal import Decimal, InvalidOperation
import re

from script_making.downloads import report_day

from .ledger import ZERO, total
from .swap_report import settlement_currency


LONG, SHORT = "多头", "空头"
SIDES = (SHORT, LONG)
SWAP_SIDES = {(LONG, "收取"): LONG, (SHORT, "支付"): SHORT}
INDEX_CODES = {"IH": "000016.SH", "IF": "000300.SH", "IC": "000905.SH", "IM": "000852.SH"}
INDEX_NAMES = dict(zip(INDEX_CODES.values(), ("上证50", "沪深300", "中证500", "中证1000")))
MARKET = "标的市值"
FACTOR = "标的乘数"
QUANTITY = "标的名义数量"
PRINCIPAL = "标的名义本金额"
POSITION_FIELDS = ("起始日", FACTOR, MARKET)
INDEX_QUOTE_FIELDS = ("行情获取日期", "标的估值价格")


def index_code(code):
    if re.fullmatch(r"(IH|IF|IC|IM)\d{4}\.CFE", code):
        return INDEX_CODES[code[:2]]
    if re.fullmatch(r"(?:000\d{3}\.SH|399\d{3}\.SZ|[A-Z0-9]+\.(?:CSI|WI|CNI))", code):
        return code
    return None


def is_direct_index(code, name):
    return index_code(code) == code and "ETF" not in str(name or "").upper()


def is_index_future(code):
    return code.endswith(".CFE") and index_code(code) is not None


def decimal_value(value):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def text_amount(amount):
    return str(amount) if amount is not None else None


def index_position(row, amounts, side):
    start = report_day(row.get("起始日"))
    quantity, factor, principal, market = map(decimal_value, (row[QUANTITY], row.get(FACTOR),
                                                              row[PRINCIPAL], row.get(MARKET)))
    units = ZERO if quantity == ZERO else (abs(quantity * factor) if quantity is not None and factor and factor > 0 else None)
    if settlement_currency(row) != "CNY":
        amounts = (None,) * len(amounts)
    if str(row["交易货币"] or "").strip().upper() != "CNY":
        principal = market = None
    settled = (units == principal == market == ZERO and all(value == ZERO for value in amounts[2:]))
    balance = total(amounts)
    return (str(row["标的物名称"] or "").strip(), side,
            start.isoformat() if start else None, settled, text_amount(units),
            text_amount(abs(principal) if principal is not None else None),
            text_amount(abs(market) if market is not None else None), text_amount(balance))


def snapshot_positions(snapshot, revisions):
    if snapshot is None:
        return None
    records = {}
    for contract, code, name, side, start, settled, units, principal, market, balance in snapshot["index_positions"]:
        if (contract, code) in revisions and side is not None:
            _, audit = revisions[contract, code]
            side = SWAP_SIDES.get(tuple(audit["corrected_direction"]))
            if side is None:
                continue
            balance = text_amount(total(list(map(decimal_value, audit["corrected_amounts"]))))
        records[contract, code] = (name, side, start, settled, units, principal, market, balance)
    return records


def daily_index_exposure(current, previous, day):
    """Only compare adjacent valued closes; keep unresolved sides visible."""
    if current is None:
        return None
    values, names = {}, {}
    empty = (ZERO,) * 4

    def add(code, name, side, metrics):
        index = index_code(code)
        if name and (code == index or index not in names):
            names[index] = INDEX_NAMES.get(index, name)
        for direction in (side,) if side in SIDES else SIDES:
            values.setdefault(index, {}).setdefault(direction, []).append(metrics)

    for key, row in current.items():
        name, side, start, _, *amounts = row
        units, principal, mark, balance = map(decimal_value, amounts)
        old = None if previous is None else previous.get(key)
        pnl = None
        if old is not None:
            if old[1] == side and side in SIDES:
                prior_balance = decimal_value(old[-1])
                if balance is not None and prior_balance is not None:
                    pnl = balance - prior_balance
            else:
                add(key[1], name, old[1], (*empty[:3], None))
        elif previous is not None and start == day:
            pnl = balance
        add(key[1], name, side, (units, principal, mark, pnl) if side else (None,) * 4)
    for key in (previous or {}).keys() - current.keys():
        name, side, _, settled, *_ = previous[key]
        if not settled:
            add(key[1], name, side, (*empty[:3], None))
    return {
        index: {"name": names.get(index) or index,
                **{side: [text_amount(amount) for amount in map(total, zip(*by_side.get(side, [empty])))]
                   for side in SIDES}}
        for index, by_side in values.items()
    }


def split_index_exposure(current, previous, day):
    """Separate the index itself from swaps on listed index futures."""
    def only(positions, direct):
        if positions is None:
            return None
        return {key: value for key, value in positions.items() if (
            is_direct_index(key[1], value[0]) if direct else key[1].endswith(".CFE"))}

    return {key: daily_index_exposure(only(current, direct), only(previous, direct), day)
            for key, direct in (("index", True), ("otc_futures", False))}
