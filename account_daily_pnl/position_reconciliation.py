"""Daily positions and signed nominal exposure in the strategy workbook."""

from datetime import date
from decimal import Decimal
import re

from openpyxl.chart import LineChart, Reference
from openpyxl.chart.axis import ChartLines, DateAxis
from openpyxl.chart.layout import Layout, ManualLayout
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.drawing.line import LineProperties
from openpyxl.utils import get_column_letter

from .ledger import POSITIONS, ZERO, rounded, total
from .sources import plain_cell
from .strategy_pnl import ETF, INDEXES, classify


SHEET_NAME = "持仓与敞口对账"
FUTURES_INDEXES = {"IH": INDEXES["50"], "IF": INDEXES["300"], "IC": INDEXES["500"], "IM": INDEXES["1000"]}
CASH_INDEXES = {"000016.SH": INDEXES["50"], "000300.SH": INDEXES["300"],
                "000905.SH": INDEXES["500"], "000852.SH": INDEXES["1000"]}
DETAIL_FIELDS = tuple(POSITIONS.index(field) for field in ("账户", "标的", "期末多仓", "期末空仓", "日终价格", "乘数"))
COLORS = ("2874A6", "C64740", "178264", "9B6B32", "8256A6", "3A8796", "546276", "C46391")
WAN = Decimal(10000)
LOTS = Decimal("0.000001")
DATE_FORMAT = "yyyy-mm-dd"
MONEY_FORMAT = "#,##0.00"


def account_close(detail, frame):
    """Keep closing sides and the valuation inputs used by the daily account report."""
    positions = {account: None if frame["persistent_issues"].get(account) else {} for account in ("5526", "5524")}
    for row in detail:
        account, code, long, short, price, factor = (row[i] for i in DETAIL_FIELDS)
        if account not in positions or positions[account] is None or long == short == ZERO:
            continue
        if min(long, short) < ZERO:
            positions[account] = None
            continue
        unit = price * factor if price is not None and factor is not None else None
        marked = tuple(ZERO if not qty else qty * unit if unit is not None else None for qty in (long, short))
        positions[account][code] = (long, short, *marked)
    return positions


def futures_index(code):
    return FUTURES_INDEXES[code[:2]] if re.fullmatch(r"(IF|IH|IC|IM)\d{4}\.CFE", code) else None


def marked_value(value, sign=1):
    return rounded(value * sign / WAN) if value is not None else None


def difference(actual, report):
    return actual - report if actual is not None and report is not None else None


def net_5526(actual, report):
    if actual is not None:
        actual = {code: (long - short, difference(long_value, short_value))
                  for code, (long, short, long_value, short_value) in actual.items() if futures_index(code)}
    if report is not None:
        report = {code: tuple(Decimal(v) if v is not None else None for v in pair) for code, pair in report.items()}
    differences = {}
    for code in sorted((actual or {}).keys() | (report or {}).keys()):
        aqty, amark = actual.get(code, (ZERO, ZERO)) if actual is not None else (None, None)
        rqty, rmark = report.get(code, (ZERO, ZERO)) if report is not None else (None, None)
        qty, mark = difference(aqty, rqty), difference(amark, rmark)
        differences[code] = (rqty, aqty, qty.quantize(LOTS) if qty is not None else None, rmark, amark, rounded(mark))
    known = actual is not None and report is not None
    qty_diffs = [row[2] for row in differences.values()]
    mark_diffs = [row[5] for row in differences.values()]
    status = "；".join(message for missing, message in (
        (actual is None, "5526 场内日终持仓待核"),
        (report is None, "策略台日报期货持仓待核"),
        (known and (None in qty_diffs or None in mark_diffs), "合约数量或日终估值待核"),
    ) if missing)
    counts = tuple(sum(bool(value) for value in values) if known and None not in values else None
                   for values in (qty_diffs, mark_diffs))
    return differences, counts, total(mark_diffs) if known else None, status


def index_label(code, name=""):
    group, index = classify(code, name)
    return (futures_index(code) or CASH_INDEXES.get(code) or (index if group == ETF else None)
            or (f"{name} {code}" if name else code))


def otc_by_index(swap, labels):
    if swap is None:
        return None
    grouped = {}
    for code, (_, *amounts) in swap.items():
        grouped.setdefault(labels[code], []).append(
            tuple(Decimal(value) if value is not None else None for value in amounts))
    return {index: tuple(map(total, zip(*rows))) for index, rows in grouped.items()}


def exchange_by_index(positions, labels):
    if positions is None:
        return None
    grouped = {}
    for code, (_, _, long, short) in positions.items():
        grouped.setdefault(labels.get(code) or index_label(code), []).append((short, long))
    return {index: tuple(map(total, zip(*rows))) for index, rows in grouped.items()}


def exposure_5524(otc, exchange, index):
    short_principal, long_principal, short_otc, long_otc = (
        otc.get(index, (ZERO,) * 4) if otc is not None else (None,) * 4
    )
    short_exchange, long_exchange = exchange.get(index, (ZERO, ZERO)) if exchange is not None else (None, None)
    short, long = total([short_otc, short_exchange]), total([long_otc, long_exchange])
    return (short_principal, long_principal, difference(long_principal, short_principal),
            short_otc, long_otc, short_exchange, long_exchange, short, long, difference(long, short))


def append_table(sheet, start, headers, rows, formats):
    sheet.append([plain_cell(sheet, label, header=True) for label in headers])
    end = start
    for row in rows:
        sheet.append([plain_cell(sheet, value, number_format=fmt) for value, fmt in zip(row, formats)])
        end += 1
    return end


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
        series.marker.size = 2
        series.marker.graphicalProperties.solidFill = color
        series.marker.graphicalProperties.line.solidFill = color
    sheet.add_chart(chart, anchor)


def write_position_sheet(book, days, snapshots, account_positions, swap_exposure):
    sheet = book.create_sheet(SHEET_NAME)
    sheet.sheet_view.showGridLines = False
    sheet.sheet_view.zoomScale = 85
    sheet.sheet_format.defaultRowHeight = 15
    for col, width in enumerate((14, 42, 17, 17, 17, 17, 17, 17, 25, 19, 19, 20, 42), 1):
        sheet.column_dimensions[get_column_letter(col)].width = width

    dates = {day: date.fromisoformat(day) for day in days}
    strategy = {day: net_5526(account_positions.get(day, {}).get("5526"),
                              snapshots.get(day, {}).get("futures_positions")) for day in days}
    swap_names = {}
    for day in days:
        for code, (name, *_) in (swap_exposure.get(day) or {}).items():
            if name or code not in swap_names:
                swap_names[code] = name
    labels = {code: index_label(code, name) for code, name in swap_names.items()}
    otc = {day: otc_by_index(swap_exposure.get(day), labels) for day in days}
    exchange = {day: exchange_by_index(account_positions.get(day, {}).get("5524"), labels) for day in days}
    active_indexes = {index for values in (*otc.values(), *exchange.values()) for index in (values or {})}
    indexes = [index for index in INDEXES.values() if index in active_indexes]
    indexes += sorted(active_indexes - set(indexes))
    index_rows = {day: {index: exposure_5524(otc[day], exchange[day], index) for index in indexes} for day in days}
    index_totals = {day: tuple(map(total, zip(*rows.values()))) if rows else exposure_5524(otc[day], exchange[day], "汇总")
                    for day, rows in index_rows.items()}

    blocks = []

    def plot(title, axis, labels, data):
        blocks.append((title, axis, ("交易日", *labels), data))

    plot("5526 · 日终差异合约数", "合约数", ("净仓数量不同", "净敞口不同"),
         [(dates[day], *strategy[day][1]) for day in days])
    plot("5526 · 净名本敞口差额汇总", "万元", ("实盘 − 策略台",),
         [(dates[day], marked_value(strategy[day][2])) for day in days])
    plot("5524 · 日终市值敞口汇总", "万元", ("净敞口", "空头", "多头"),
         [(dates[day], *(marked_value(index_totals[day][i], sign)
                         for i, sign in ((9, 1), (7, -1), (8, 1)))) for day in days])
    plot("5524 · 场外名义本金敞口汇总", "万元", ("净本金", "空头", "多头"),
         [(dates[day], *(marked_value(index_totals[day][i], sign)
                         for i, sign in ((2, 1), (0, -1), (1, 1)))) for day in days])

    for prefix, index in FUTURES_INDEXES.items():
        contracts = sorted({code for rows, *_ in strategy.values() for code, row in rows.items()
                            if code.startswith(prefix) and (row[2] or row[5])})
        for start in range(0, len(contracts), len(COLORS)):
            batch = contracts[start:start + len(COLORS)]
            for field, metric, unit in ((2, "持仓数量差额", "手"), (5, "名本敞口差额", "万元")):
                values = []
                for day, (rows, _, _, status) in strategy.items():
                    data = [rows[code][field] if code in rows else (None if status else ZERO) for code in batch]
                    if unit == "万元":
                        data = list(map(marked_value, data))
                    values.append((dates[day], *data))
                plot(f"5526 · {index}合约{metric}", unit, batch, values)

    for index in indexes:
        plot(f"5524 · {index}日终市值敞口", "万元", ("净敞口", "空头", "多头"),
             [(dates[day], *(marked_value(index_rows[day][index][i], sign)
                             for i, sign in ((9, 1), (7, -1), (8, 1)))) for day in days])

    data_row = 5 + 17 * ((len(blocks) + 1) // 2)
    sheet.append([plain_cell(sheet, SHEET_NAME, header=True)])
    sheet.append(["5526 按实际股指期货合约对齐。差额＝场内实盘 − 策略台 DOB 日报，两侧沿用各自日终估值。"])
    sheet.append(["5524 空头为负、多头为正。按指数合并指增空头、场外对冲和场内 5524。专用标的逐代码保留。"])
    sheet.append([f"敞口图使用万元，明细使用元。空白表示待核，0 表示已核实为零。对账明细从第 {data_row} 行开始。"])
    for _ in range(data_row - 5):
        sheet.append([])

    formats = (DATE_FORMAT, None, "0.######", "0.######", "0.######", MONEY_FORMAT, MONEY_FORMAT, MONEY_FORMAT, None)
    detail = ((dates[day], code, *row, status) for day, (rows, _, _, status) in strategy.items()
              for code, row in rows.items() if row[2] is None or row[5] is None or row[2] or row[5])
    end = append_table(sheet, data_row,
                       ("交易日", "5526 差异合约", "日报净仓（手）", "实盘净仓（手）", "差额（手）",
                        "日报敞口（元）", "实盘敞口（元）", "差额（元）", "状态"), detail, formats)
    sheet.auto_filter.ref = f"A{data_row}:I{end}"
    sheet.append([])
    end = append_table(sheet, end + 2, ("交易日", "净仓差异合约数", "敞口差异合约数", "净敞口差额（元）", "状态"),
                       ((dates[day], *counts, rounded(net), status) for day, (_, counts, net, status) in strategy.items()),
                       (DATE_FORMAT, "0", "0", MONEY_FORMAT, None))

    def index_details():
        for day, rows in index_rows.items():
            for name, amounts in (("汇总", index_totals[day]), *rows.items()):
                status = ("缺收益互换日报" if otc[day] is None else
                          "5524 场内日终持仓待核" if exchange[day] is None else
                          "本金或日终估值待核" if None in amounts else "")
                signed = (rounded(-amount if i in (0, 3, 5, 7) else amount) if amount is not None else None
                          for i, amount in enumerate(amounts))
                yield dates[day], name, *signed, status

    sheet.append([])
    end = append_table(sheet, end + 2, ("交易日", "5524 指数或标的", "场外空头本金", "场外多头本金", "场外净本金",
                                       "场外空头市值", "场外多头市值", "场内空头名本", "场内多头名本", "空头敞口",
                                       "多头敞口", "净敞口", "状态"), index_details(),
                       (DATE_FORMAT, None, *([MONEY_FORMAT] * 10), None))

    tick_days = max(1, ((dates[days[-1]] - dates[days[0]]).days + 5) // 6)
    for i, (title, unit, headers, data) in enumerate(blocks):
        sheet.append([])
        sheet.append([title])
        start = end + 3
        end = append_table(sheet, start, headers, data, (DATE_FORMAT, *([MONEY_FORMAT] * len(COLORS))))
        anchor = f"{'A' if i % 2 == 0 else 'F'}{5 + 17 * (i // 2)}"
        line_chart(sheet, title, unit, len(headers) - 1, start, end, anchor, tick_days)
