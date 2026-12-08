"""Write daily 5526 differences and 5524 index exposure to the strategy workbook."""

from datetime import date
from decimal import Decimal
from typing import NamedTuple

from openpyxl.chart import LineChart, Reference
from openpyxl.chart.axis import ChartLines, DateAxis
from openpyxl.chart.layout import Layout, ManualLayout
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.drawing.line import LineProperties
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.hyperlink import Hyperlink

from .baseline import ACCOUNT_IDS
from .index_positions import INDEX_NAMES, SHORT, LONG, SIDES, decimal_value, index_code
from .ledger import POSITIONS, ZERO, rounded, total, trade_amounts
from .sources import plain_cell


SHEET_NAME = "持仓与敞口对账"
DIFFERENCE_SHEET = "5526差异明细"
INDEX_5526_SHEET = "5526分指数敞口"
INDEX_5524_SHEET = "5524指数多空"
DETAIL_FIELDS = tuple(POSITIONS.index(field) for field in (
    "账户", "标的", "期初多仓", "期初空仓", "期末多仓", "期末空仓", "前日价格", "日终价格", "乘数",
))
COLORS = ("2874A6", "C64740", "178264", "9B6B32", "8256A6", "3A8796", "546276", "C46391")
WAN = Decimal(10000)
LOTS = Decimal("0.000001")
DATE_FORMAT = "yyyy-mm-dd"
MONEY_FORMAT = "#,##0.00"
QTY_FORMAT = "#,##0.0000"


class AccountPosition(NamedTuple):
    long: Decimal
    short: Decimal
    long_mark: Decimal | None
    short_mark: Decimal | None
    factor: int | None
    long_pnl: Decimal | None
    short_pnl: Decimal | None


def exchange_trade_cash(rows):
    cash = {}
    for row in rows:
        code = str(row["instrumentId"]).upper()
        if ACCOUNT_IDS.get(row["tradeAccount"]) != "5524" or row["type"] != "TRADE" or not futures_index(code):
            continue
        sides = cash.setdefault(code, [ZERO, ZERO])
        if sides is None:
            continue
        try:
            _, trade_side, flag, gross, fee = trade_amounts(code, row)
            if flag not in {"OPEN", "CLOSE"} or row["currencyCode"] != "CNY":
                raise ValueError("成交开平或币种缺项")
        except ValueError:
            cash[code] = None
            continue
        is_buy = trade_side == "BUYER"
        is_short = is_buy == (flag == "CLOSE")
        sides[0 if is_short else 1] += (gross if not is_buy else -gross) - fee
    return cash


def mark(quantity, price, factor):
    return ZERO if not quantity else (quantity * price * factor if price is not None and factor else None)


def account_close(detail, frame, trade_cash, previous_positions=None):
    """Use the account report marks and allocate trading cash by the futures open/close side."""
    positions = {account: None if frame["persistent_issues"].get(account) else {} for account in ("5526", "5524")}
    for row in detail:
        account, code, old_long, old_short, long, short, previous, price, factor = (row[i] for i in DETAIL_FIELDS)
        if account not in positions or positions[account] is None or not futures_index(code):
            continue
        if min(old_long, old_short, long, short) < ZERO:
            positions[account] = None
            continue
        long_mark, short_mark = mark(long, price, factor), mark(short, price, factor)
        long_pnl = short_pnl = None
        if account == "5524":
            cash = trade_cash.get(code, (ZERO, ZERO))
            if cash is not None:
                old_long_mark, old_short_mark = mark(old_long, previous, factor), mark(old_short, previous, factor)
                last = (previous_positions or {}).get(code)
                if last is not None and (old_long, old_short) == (last.long, last.short):
                    if old_long_mark is None:
                        old_long_mark = last.long_mark
                    if old_short_mark is None:
                        old_short_mark = last.short_mark
                long_pnl = total([long_mark, negative(old_long_mark), cash[1]])
                short_pnl = total([negative(short_mark), old_short_mark, cash[0]])
        if long or short or account == "5524":
            positions[account][code] = AccountPosition(long, short, long_mark, short_mark, factor, long_pnl, short_pnl)
    return positions


def futures_index(code):
    return index_code(code) if code.endswith(".CFE") else None


def negative(value):
    return -value if value is not None else None


def difference(actual, report):
    return total([actual, negative(report)])


def in_wan(value):
    return value / WAN if value is not None else None


def net_5526(actual, report):
    actual_positions = None if actual is None else {
        code: (position.long - position.short,
               ZERO if position.long == position.short else difference(position.long_mark, position.short_mark))
        for code, position in actual.items()
    }
    report_positions = None if report is None else {
        code: tuple(map(decimal_value, pair)) for code, pair in report.items()
    }
    rows = {}
    for code in sorted((actual_positions or {}).keys() | (report_positions or {}).keys()):
        aqty, amark = actual_positions.get(code, (ZERO, ZERO)) if actual_positions is not None else (None, None)
        rqty, rmark = report_positions.get(code, (ZERO, ZERO)) if report_positions is not None else (None, None)
        qty, exposure = difference(aqty, rqty), difference(amark, rmark)
        rows[code] = (rqty, aqty, qty.quantize(LOTS) if qty is not None else None, rmark, amark, rounded(exposure))
    return rows


def strategy_index_totals(rows, report_available, actual_available, index=None):
    rows = [row for code, row in rows.items() if index is None or futures_index(code) == index]
    report = total([row[3] for row in rows]) if report_available else None
    actual = total([row[4] for row in rows]) if actual_available else None
    return report, actual, difference(actual, report)


def exchange_by_index(positions):
    if positions is None:
        return None
    grouped = {}
    for code, position in positions.items():
        code = futures_index(code)
        if code is None:
            continue
        for side, lots, marked, pnl in (
            (SHORT, position.short, position.short_mark, position.short_pnl),
            (LONG, position.long, position.long_mark, position.long_pnl),
        ):
            units = lots * position.factor if position.factor else (ZERO if not lots else None)
            grouped.setdefault((code, side), []).append((lots, units, marked, pnl))
    return {key: tuple(map(total, zip(*rows))) for key, rows in grouped.items()}


def combine_5524(index, side, swap, exchange, same_otc_dates):
    if swap is None:
        units = principal = otc_mark = otc_pnl = None
    else:
        index_amounts = swap.get(index)
        units, principal, otc_mark, otc_pnl = map(decimal_value, index_amounts[side]) if index_amounts else (ZERO,) * 4
        if not same_otc_dates:
            otc_pnl = None
    lots, exchange_units, exchange_mark, exchange_pnl = (
        exchange.get((index, side), (ZERO,) * 4) if exchange is not None else (None,) * 4
    )
    sign = -1 if side == SHORT else 1
    quantities = (units, lots, exchange_units, total([units, exchange_units]), principal, otc_mark,
                  exchange_mark, total([otc_mark, exchange_mark]))
    return (*(value * sign if value is not None else None for value in quantities),
            otc_pnl, exchange_pnl, total([otc_pnl, exchange_pnl]))


def exposure_ratio_5524(swap, positions):
    exchange = exchange_by_index(positions)
    if swap is None or exchange is None:
        return {"net": None, "single_side": None, "ratio": None}
    single_side = total([decimal_value(values[SHORT][2]) for values in swap.values()])
    single_side = abs(single_side) if single_side is not None else None
    indexes = swap.keys() | {index for index, _ in exchange}
    net = total([combine_5524(index, side, swap, exchange, False)[7] for index in sorted(indexes) for side in SIDES])
    return {"net": net, "single_side": single_side, "ratio": net / single_side if net is not None and single_side else None}


def append_table(sheet, start, headers, rows, formats):
    sheet.append([plain_cell(sheet, label, header=True) for label in headers])
    end = start
    for row in rows:
        sheet.append([plain_cell(sheet, value, number_format=fmt) for value, fmt in zip(row, formats)])
        end += 1
    return end


def detail_sheet(book, name, headers, rows, formats, widths):
    sheet = book.create_sheet(name)
    sheet.freeze_panes = "D2"
    sheet.sheet_view.showGridLines = False
    for col, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(col)].width = width
    end = append_table(sheet, 1, headers, rows, formats)
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{end}"


def line_chart(sheet, title, axis_title, series_count, first, last, anchor, tick_days):
    chart = LineChart()
    chart.title = title
    chart.height, chart.width = 7.6, 18
    chart.y_axis.title = axis_title
    chart.layout = Layout(manualLayout=ManualLayout(layoutTarget="inner", xMode="edge", yMode="edge",
                                                    x=0.16, y=0.15, w=0.80, h=0.62))
    chart.x_axis = DateAxis(crossAx=100, axId=10, axPos="b", numFmt="yy-mm-dd", majorTimeUnit="days",
                           majorUnit=tick_days, crosses="min", tickLblPos="nextTo", delete=False)
    chart.display_blanks = "gap"
    chart.y_axis.crossAx = 10
    chart.y_axis.crosses = "min"
    chart.y_axis.tickLblPos = "nextTo"
    chart.y_axis.delete = False
    chart.y_axis.numFmt = "#,##0.00" if axis_title == "万元" else "General"
    chart.y_axis.majorGridlines = ChartLines(spPr=GraphicalProperties(ln=LineProperties(solidFill="D9E2EA")))
    if series_count == 1:
        chart.legend = None
    else:
        chart.legend.position = "b"
    chart.add_data(Reference(sheet, min_col=2, max_col=series_count + 1, min_row=first, max_row=last),
                   titles_from_data=True)
    chart.set_categories(Reference(sheet, min_col=1, min_row=first + 1, max_row=last))
    for color, series in zip(COLORS, chart.series):
        series.smooth = False
        series.graphicalProperties.line.solidFill = color
        series.graphicalProperties.line.width = 24000
        series.marker.symbol = "circle"
        series.marker.size = 3
        series.marker.graphicalProperties.solidFill = color
        series.marker.graphicalProperties.line.solidFill = color
    sheet.add_chart(chart, anchor)


def write_position_sheet(book, days, snapshots, account_positions, swap_exposure):
    sheet = book.create_sheet(SHEET_NAME)
    sheet.sheet_view.showGridLines = False
    sheet.sheet_view.zoomScale = 85
    sheet.sheet_format.defaultRowHeight = 15
    for col, width in enumerate((14, 40, 18, 18, 18, 18, 18, 18, 20), 1):
        sheet.column_dimensions[get_column_letter(col)].width = width

    dates = {day: date.fromisoformat(day) for day in days}
    actual = {day: account_positions.get(day, {}).get("5526") for day in days}
    report = {day: snapshots.get(day, {}).get("futures_positions") for day in days}
    strategy = {day: net_5526(actual[day], report[day]) for day in days}
    strategy_groups = {day: {index: strategy_index_totals(strategy[day], report[day] is not None,
                                                         actual[day] is not None, index)
                             for index in (None, *INDEX_NAMES)} for day in days}
    exchange = {day: exchange_by_index(account_positions.get(day, {}).get("5524")) for day in days}
    names = {}
    for day in days:
        names.update({code: values["name"] for code, values in (swap_exposure.get(day) or {}).items()})
    active = set(names) | {code for grouped in exchange.values() for code, _ in (grouped or {})}
    indexes = [code for code in INDEX_NAMES if code in active] + sorted(active - INDEX_NAMES.keys())
    index_names = {code: INDEX_NAMES.get(code, names.get(code, code)) for code in indexes}
    pairs = {}
    previous = None
    for day in days:
        same_otc_dates = swap_exposure.get(previous) is not None and swap_exposure.get(day) is not None
        pairs[day] = {(code, side): combine_5524(code, side, swap_exposure.get(day), exchange[day], same_otc_dates)
                      for code in indexes for side in SIDES}
        previous = day

    def sums(day, keys, metric):
        return total([pairs[day][key][metric] for key in keys])

    def plot(title, labels, data, axis="万元"):
        data = list(data)
        if any(value is not None for row in data for value in row[1:]):
            blocks.append((title, axis, ("交易日", *labels), data))
        else:
            absent_charts.append(title)

    blocks, absent_charts = [], []
    for code in (None, *INDEX_NAMES):
        suffix = INDEX_NAMES[code] if code else "全账户股指期货"
        plot(f"5526 · {suffix}净名本", ("Excel", "5526", "差额"),
             ((dates[day], *map(in_wan, strategy_groups[day][code])) for day in days))

    def comparison_count(day):
        rows = strategy[day]
        return tuple(sum(bool(row[field]) for row in rows.values())
                     if report[day] is not None and actual[day] is not None
                     and all(row[field] is not None for row in rows.values()) else None for field in (2, 5))

    plot("5526 · 日终差异合约数", ("净仓数量不同", "净名本不同"),
         ((dates[day], *comparison_count(day)) for day in days), "合约数")

    for code in (None, *indexes):
        title = "全部指数" if code is None else f"{index_names[code]} {code}"
        keys = {side: [(index, side) for index in (indexes if code is None else [code])] for side in SIDES}
        for metric, label in ((7, "日终市值敞口"), (10, "单日净收益")):
            def values():
                for day in days:
                    if not indexes:
                        yield dates[day], None, None, None
                        continue
                    short, long = (sums(day, keys[side], metric) for side in SIDES)
                    yield dates[day], in_wan(short), in_wan(long), in_wan(total([short, long]))
            plot(f"5524 · {title}{label}", ("空头", "多头", "合计"), values())

    def detail_5526():
        for day in days:
            for code, values in strategy[day].items():
                if any(values[field] is None or values[field] != ZERO for field in (2, 5)):
                    missing = ["Excel" if values[0] is None or values[3] is None else "",
                               "5526" if values[1] is None or values[4] is None else ""]
                    status = "、".join(filter(None, missing))
                    yield dates[day], code, INDEX_NAMES[futures_index(code)], *values, f"{status}数量或名本待核" if status else ""

    def summary_5526():
        for day in days:
            for code, amounts in strategy_groups[day].items():
                status = "；".join(label for value, label in zip(amounts[:2], ("Excel名本待核", "5526名本待核")) if value is None)
                yield dates[day], INDEX_NAMES[code] if code else "合计", *map(rounded, amounts), status

    def detail_5524():
        for day in days:
            for code in (None, *indexes):
                for side in (*SIDES, "净额"):
                    keys = [(index, direction) for index in (indexes if code is None else [code])
                            for direction in (SIDES if side == "净额" else (side,))]
                    amounts = [sums(day, keys, col) for col in range(11)] if keys else [None] * 11
                    if code is None:
                        amounts[:4] = [None] * 4
                    status = "；".join(label for missing, label in (
                        (swap_exposure.get(day) is None, "缺互换估值"),
                        (exchange[day] is None, "5524待核"),
                        (swap_exposure.get(day) is not None and amounts[8] is None, "场外日收益待核"),
                        (exchange[day] is not None and amounts[9] is None, "5524日收益待核"),
                        (code is not None and swap_exposure.get(day) is not None and exchange[day] is not None
                         and amounts[3] is None, "数量或乘数待核"),
                        (swap_exposure.get(day) is not None and exchange[day] is not None and amounts[7] is None,
                         "日终名本待核"),
                    ) if missing)
                    shown = [rounded(value) if i >= 4 else value for i, value in enumerate(amounts)]
                    yield dates[day], code or "汇总", index_names.get(code, "全部指数"), side, *shown, status

    detail_sheet(book, DIFFERENCE_SHEET,
                 ("交易日", "合约", "指数", "Excel净仓（手）", "5526净仓（手）", "数量差（手）",
                  "Excel名本（元）", "5526名本（元）", "名本差（元）", "状态"),
                 detail_5526(), (DATE_FORMAT, None, None, *([QTY_FORMAT] * 3), *([MONEY_FORMAT] * 3), None),
                 (14, 17, 16, 18, 18, 18, 20, 20, 20, 40))
    detail_sheet(book, INDEX_5526_SHEET,
                 ("交易日", "指数", "Excel名本（元）", "5526名本（元）", "名本差（元）", "状态"), summary_5526(),
                 (DATE_FORMAT, None, *([MONEY_FORMAT] * 3), None), (14, 18, 21, 21, 21, 44))
    detail_sheet(book, INDEX_5524_SHEET,
                 ("交易日", "指数代码", "指数名称", "方向", "场外数量（指数单位）", "5524手数",
                  "5524数量（指数单位）", "合计数量（指数单位）", "场外本金（元）",
                  "场外日终市值（元）", "5524日终名本（元）", "合计日终敞口（元）",
                  "场外当日收益（元）", "5524当日收益（元）", "合计当日收益（元）", "状态"),
                 detail_5524(), (DATE_FORMAT, None, None, None, *([QTY_FORMAT] * 4), *([MONEY_FORMAT] * 7), None),
                 (14, 19, 36, 12, 23, 15, 24, 23, 21, 22, 22, 22, 22, 22, 22, 54))

    sheet.append([plain_cell(sheet, SHEET_NAME, header=True)])
    sheet.append(["5526 差额＝5526 实盘 − 策略台 DOB 日报。图上单侧有数据时可单独查看。"])
    sheet.append(["5524 场外取同指数的多头＋收取、空头＋支付。场内 5524 按持仓方向另列后加总。"])
    links = []
    for col, name in zip("ABC", (DIFFERENCE_SHEET, INDEX_5526_SHEET, INDEX_5524_SHEET)):
        cell = plain_cell(sheet, name, header=True)
        cell.hyperlink = Hyperlink(ref=f"{col}4", location=f"'{name}'!A1", display=name)
        links.append(cell)
    sheet.append(links)
    sheet.append(["敞口与收益使用万元。空头数量和名本显示为负，收益保留实际正负。"])
    chart_start = 8
    sheet.append([f"可作图 {len(blocks)} 项，缺可用数据 {len(absent_charts)} 项。各表状态列保留待核原因。"])
    end = chart_start - 1 + 17 * ((len(blocks) + 1) // 2)
    for _ in range(end - 6):
        sheet.append([])
    if absent_charts:
        sheet.append(["缺可用数据的图", "；".join(absent_charts)])
        end += 1
    tick_days = max(1, ((dates[days[-1]] - dates[days[0]]).days + 5) // 6)
    for i, (title, unit, headers, data) in enumerate(blocks):
        sheet.append([])
        sheet.append([title])
        start = end + 3
        end = append_table(sheet, start, headers, data, (DATE_FORMAT, *([MONEY_FORMAT] * (len(headers) - 1))))
        anchor = f"{'A' if i % 2 == 0 else 'F'}{chart_start + 17 * (i // 2)}"
        line_chart(sheet, title, unit, len(headers) - 1, start, end, anchor, tick_days)
