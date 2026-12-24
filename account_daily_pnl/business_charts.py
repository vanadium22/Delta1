"""Draw the business PnL, position reconciliation and exposure reports."""

from contextlib import contextmanager
from decimal import Decimal
from functools import partial
import math
import os
from pathlib import Path

from .charts import _amount_ticks, _draw_text, _save_png, chart_font
from .reporting import latest_row


INK, MUTED = "#172B44", "#52677E"
BLUE, RED, GREEN = "#25598E", "#B94945", "#317B63"
EXPOSURE_BAR = "#85A7C9"
BACKGROUND, WHITE, HIGHLIGHT = "#EEF3F8", "#FFFFFF", "#ECF4FC"
GRID, ZERO_LINE, PENDING = "#DFE8F0", "#8397AC", "#F0F3F6"
WAN = Decimal(10000)
LEFT, RIGHT = 143, 965
PANEL_X, PANEL_W = 1069, 445


def amount(value):
    if value is None:
        return "—"
    return signed(Decimal(value) / WAN)


def signed(value, places=2):
    return (f"{value:+,.{places}f}" if value else f"{value:,.{places}f}").replace("-", "−")


def signed_color(value):
    if value is None or value == 0:
        return MUTED
    return RED if value > 0 else GREEN


def lots(value, *, diff=False):
    if value is None:
        return "—"
    fmt = "+,.6f" if diff else ",.6f"
    return format(value, fmt).rstrip("0").rstrip(".").replace("-", "−")


class Canvas:
    def __init__(self, painter, family):
        from PySide6.QtCore import QPointF, QRectF
        from PySide6.QtGui import QColor, QPen

        self.painter = painter
        self.point, self.rect, self.color, self.pen = QPointF, QRectF, QColor, QPen
        self.text = partial(_draw_text, painter, family)

    def panel(self, x, y, width, height, color=WHITE):
        self.painter.setPen(self.pen(self.color(color)))
        self.painter.setBrush(self.color(color))
        self.painter.drawRoundedRect(self.rect(x, y, width, height), 13, 13)

    def fill(self, x, y, width, height, color):
        self.painter.fillRect(self.rect(x, y, width, height), self.color(color))

    def line(self, x1, y1, x2, y2, color=GRID, width=1):
        self.painter.setPen(self.pen(self.color(color), width))
        self.painter.drawLine(self.point(x1, y1), self.point(x2, y2))

    def dot(self, x, y, color, radius):
        self.painter.setPen(self.color(color))
        self.painter.setBrush(self.color(color))
        self.painter.drawEllipse(self.point(x, y), radius, radius)


@contextmanager
def image_canvas(path, height):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter

    app = QGuiApplication.instance() or QGuiApplication([])
    family = chart_font()
    image = QImage(1560, height, QImage.Format.Format_RGB32)
    image.fill(QColor(BACKGROUND))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    try:
        yield Canvas(painter, family)
    finally:
        painter.end()
    _save_png(image, Path(path))
    del app


def chart_header(canvas, title, start, latest, *, scope=None, actual=None):
    canvas.text(47, 66, title, size=43, bold=True)
    period = "年内" if scope == "annual" else "历史全局" if scope == "history" else None
    pieces = [f"统计起点 {start}", f"盈亏统计报表日 {latest}" if latest else "起算日后数据待补"]
    if actual:
        pieces.append(f"对应实际日 {actual}")
    if period:
        pieces.insert(0, period)
    canvas.text(49, 102, "  ·  ".join(pieces), size=19, color=MUTED)


def chart_axes(canvas, rows, top, bottom, latest, *, pending_label="数据待补"):
    count = len(rows)
    step = (RIGHT - LEFT) / max(1, count)
    xs = [LEFT + (i + 0.5) * step for i in range(count)]
    if not count:
        return xs
    available = next((i for i, row in enumerate(rows) if row["day"] == latest), -1)
    if available < count - 1:
        edge = LEFT + (available + 1) * step
        canvas.fill(edge, top, RIGHT - edge, bottom - top, PENDING)
        label = pending_label if RIGHT - edge >= 104 else "待补"
        if RIGHT - edge >= 42:
            canvas.text((edge + RIGHT) / 2, top + 23, label, size=16, color=MUTED, align="center")
    tick_count = min(7, count)
    indices = [0] if tick_count == 1 else [round(i * (count - 1) / (tick_count - 1)) for i in range(tick_count)]
    for i in indices:
        canvas.text(xs[i], bottom + 28, rows[i]["day"][5:].replace("-", "."), size=16, color=MUTED, align="center")
    return xs


def y_axis(canvas, values, top, bottom, *, secondary=None, secondary_suffix=""):
    floor, ceiling, step, ticks, digits = _amount_ticks(values)
    pad = max(step * 0.18, (ceiling - floor) * 0.04)
    floor, ceiling = floor - pad, ceiling + pad

    def point(value):
        return bottom - (value - floor) / (ceiling - floor) * (bottom - top)

    second = None
    if secondary is not None:
        known = [value for value in secondary if value is not None]
        required = max(max([0, *known]) / ceiling, min([0, *known]) / floor)
        if required:
            power = 10 ** math.floor(math.log10(required))
            second = next(factor * power for factor in (1, 2, 2.5, 5, 10) if factor * power >= required)
        else:
            second = 1
    for tick in ticks:
        if abs(tick) < step / 100:
            tick = 0
        y = point(tick)
        canvas.line(LEFT, y, RIGHT, y, ZERO_LINE if tick == 0 else GRID)
        canvas.text(LEFT - 12, y + 5, f"{tick:,.{digits}f}", size=16, color=MUTED, align="right")
        if second is not None:
            label = f"{tick * second:,.6f}".rstrip("0").rstrip(".")
            canvas.text(RIGHT + 12, y + 5, label + secondary_suffix, size=16, color=BLUE)
    return point, second


def curve(canvas, xs, values, y_at, *, label=None):
    previous = None
    last = max((i for i, val in enumerate(values) if val is not None), default=-1)
    for i, (x, value) in enumerate(zip(xs, values)):
        if value is None:
            previous = None
            continue
        y = y_at(value)
        if previous is not None:
            canvas.line(*previous, x, y, BLUE, 3)
        if len(xs) < 65 or i == last:
            canvas.dot(x, y, BLUE, 4 if i == last else 3)
        previous = x, y
    if label is not None and last >= 0:
        x, value = xs[last], values[last]
        room = RIGHT - x >= 95
        canvas.text(x + 12 if room else x - 7, y_at(value) + (5 if room else -9),
                    label, size=16, color=BLUE, bold=True,
                    align="left" if room else "right")


def wan_series(rows, field):
    return [float(Decimal(row[field]) / WAN) if row[field] is not None else None for row in rows]


def profit_plot(canvas, rows, latest, start, *, daily_label="每日总收益", cumulative_label="累计", gap=False):
    canvas.panel(46, 125, 1000, 365)
    canvas.text(76, 173, daily_label, size=27, bold=True)
    canvas.text(79, 210, "当日（万元）", size=17, color=MUTED)
    canvas.text(1010, 210, f"{cumulative_label}（万元）", size=17, color=BLUE, align="right")
    for x, color, label in ((656, RED, "正差" if gap else "盈利"), (744, GREEN, "负差" if gap else "亏损")):
        canvas.fill(x, 156, 22, 10, color)
        canvas.text(x + 30, 169, label, size=17, color=MUTED)
    canvas.line(829, 162, 855, 162, BLUE, 3)
    canvas.text(866, 169, f"{start[5:].replace('-', '.')} 起累计", size=17, color=MUTED)
    xs = chart_axes(canvas, rows, 234, 435, latest)
    if latest is None:
        canvas.text((LEFT + RIGHT) / 2, 340, "起算日后暂无可用收益", size=22, color=MUTED, align="center")
        return
    daily, cumulative = (wan_series(rows, key) for key in ("daily", "cumulative"))
    y_at, scale = y_axis(canvas, daily, 234, 435, secondary=cumulative)
    baseline = y_at(0)
    width = min(76, max(1.5, (RIGHT - LEFT) / len(rows) * 0.47))
    labels = []
    for x, row, value, running in zip(xs, rows, daily, cumulative):
        if value is None:
            continue
        recent = row["day"] == latest
        y = y_at(value)
        tone = signed_color(value) if recent else "#CD807C" if value > 0 else "#78A897" if value < 0 else MUTED
        canvas.fill(x - width / 2, min(y, baseline), width, max(1, abs(y - baseline)), tone)
        if len(rows) <= 8 or recent:
            label_y = y - 7 if value >= 0 else min(435, y + 19)
            inside = running is not None and abs(label_y - y_at(running / scale)) < 24 and abs(y - baseline) > 32
            if inside:
                label_y = y + 23 if value >= 0 else y - 9
            labels.append((x, label_y, amount(row["daily"]), recent, inside))
    curve(canvas, xs, cumulative, lambda value: y_at(value / scale))
    for x, y, label, recent, inside in labels:
        color = WHITE if recent and inside else INK if recent or inside else MUTED
        canvas.text(x, y, label, size=17, color=color, bold=recent, align="center")


def profit_metrics(canvas, latest, start, *, daily_label="当日总收益", cumulative_label=None):
    canvas.panel(PANEL_X, 125, PANEL_W, 365)
    metric = "差额" if daily_label == "当日差额" else "收益"
    canvas.text(1097, 173, f"{latest['day']} {metric}" if latest else metric + "待补", size=27, bold=True)
    canvas.panel(1095, 199, 393, 111, HIGHLIGHT)
    for key, label, y in (
        ("daily", daily_label, 283),
        ("cumulative", cumulative_label or f"{start[5:].replace('-', '.')} 起累计总收益", 407),
    ):
        value = latest[key] if latest else None
        canvas.text(1113, y - 47, label, size=19, color=MUTED)
        canvas.text(1113, y, amount(value), size=40, color=signed_color(value), bold=True)
        canvas.text(1473, y, "万元", size=17, color=MUTED, align="right")


def size_metric(canvas, latest):
    value = latest.get("size") if latest else None
    text = f"{Decimal(value) / 100000000:,.2f} 亿元" if value is not None else "待核"
    canvas.text(1113, 465, "业务规模", size=21, color="#000000")
    canvas.text(1473, 465, text, size=26, color="#000000", bold=True, align="right")


def difference_plot(canvas, rows, latest):
    canvas.panel(46, 509, 1000, 313)
    canvas.text(76, 558, "5526 累计盈亏差额", size=27, bold=True)
    canvas.text(1010, 557, "实盘净盈亏 − Excel 股指期货盈亏", size=17, color=MUTED, align="right")
    canvas.text(79, 597, "累计（万元）", size=17, color=MUTED)
    xs = chart_axes(canvas, rows, 618, 769, latest["day"] if latest else None)
    if latest is None:
        canvas.text((LEFT + RIGHT) / 2, 695, "起算日后暂无完整累计差额", size=22, color=MUTED, align="center")
        return
    values = wan_series(rows, "cumulative_difference")
    y_at, _ = y_axis(canvas, values, 618, 769)
    curve(canvas, xs, values, y_at, label=amount(latest["cumulative_difference"]))


def difference_metrics(canvas, latest, positions):
    canvas.panel(PANEL_X, 509, PANEL_W, 313)
    canvas.text(1097, 551, f"{positions['day']} 持仓对账" if positions else "持仓对账待补", size=24, bold=True)
    value = latest["cumulative_difference"] if latest else None
    date_label = f" · {latest['day']}" if latest and (not positions or latest["day"] != positions["day"]) else ""
    canvas.text(1097, 588, "累计盈亏差额" + date_label, size=17, color=MUTED)
    canvas.text(1486, 589, f"{amount(value)} 万元", size=24, color=signed_color(value), bold=True, align="right")
    canvas.line(1097, 608, 1486, 608)
    if positions is None:
        canvas.text(1097, 642, "同日 Excel 与实盘持仓待补", size=18, color=MUTED)
        return
    differences = positions["rows"]
    canvas.text(1097, 641, "当日净仓不一致", size=19, bold=True)
    caption = f"{len(differences)} 个合约"
    if positions["unknown"]:
        caption += f" · {positions['unknown']} 个待核"
    canvas.text(1486, 641, caption, size=17, bold=True, align="right")
    if not differences:
        return
    canvas.text(1097, 670, "合约", size=16, color=MUTED)
    for x, label in ((1315, "Excel（手）"), (1398, "5526（手）"), (1486, "差（手）")):
        canvas.text(x, 670, label, size=15, color=MUTED, align="right")
    for i, (code, excel, live, diff) in enumerate(differences[:3]):
        y = 708 + 34 * i
        canvas.line(1097, y - 22, 1486, y - 22)
        canvas.text(1097, y, code.removesuffix(".CFE"), size=18, bold=True)
        for x, value, is_diff in ((1315, excel, False), (1398, live, False), (1486, diff, True)):
            canvas.text(x, y, lots(value, diff=is_diff), size=17, align="right")


def write_strategy_chart(path, rows, *, start, scope, positions):
    latest = latest_row(rows, "daily")
    difference = latest_row(rows, "cumulative_difference")
    with image_canvas(path, 884) as canvas:
        chart_header(canvas, "策略台收益与 5526 对账", start, latest["day"] if latest else None, scope=scope,
                     actual=latest.get("actual_day") if latest else None)
        profit_plot(canvas, rows, latest["day"] if latest else None, start)
        profit_metrics(canvas, latest, start)
        size_metric(canvas, latest)
        difference_plot(canvas, rows, difference)
        difference_metrics(canvas, difference, positions)
        canvas.text(49, 854, "实际总收益采用个股＋全部 ETF＋5526 实盘。完整持仓差异见「5526差异明细」。",
                    size=17, color=MUTED)


def source_caption(sources):
    return f"场内 5524 截至 {sources['account'] or '待补'}   ·   场外互换截至 {sources['swap'] or '待补'}"


def write_index_enhancement_chart(path, rows, *, start, scope, sources, exposure_rows=None):
    latest = latest_row(rows, "daily")
    with image_canvas(path, 990 if exposure_rows is not None else 567) as canvas:
        chart_header(canvas, "指数增强收益", start, latest["day"] if latest else None, scope=scope,
                     actual=latest.get("actual_day") if latest else None)
        profit_plot(canvas, rows, latest["day"] if latest else None, start)
        profit_metrics(canvas, latest, start)
        size_metric(canvas, latest)
        if exposure_rows is not None:
            draw_index_exposure(canvas, exposure_rows)
        actual = latest.get("actual_day") if latest else None
        caption = f"场内 5524 与场外互换实际日 {actual}" if actual else source_caption(sources)
        caption += "  ·  规模＝（指数合约多空市值绝对值之和＋各指数场内外期货净市值绝对值之和）÷ 2"
        canvas.text(49, 960 if exposure_rows is not None else 531, caption, size=17, color=MUTED)


def draw_exposure_review(canvas, review):
    day, available, rows = review
    missing = sum(row[-1] is None for row in rows)
    canvas.panel(46, 553, 1468, 108 + 38 * max(1, len(rows)))
    canvas.text(72, 593, "期末剩余敞口", size=25, bold=True, color=INK)
    canvas.text(302, 592, f"实际日 {day}" if day else "估值日待补", size=20, color=MUTED)
    summary = f"绝对值 ≥ 50 万元    {len(rows) - missing} 个标的" if available else "待补数据"
    if missing:
        summary += f"    另有 {missing} 个缺价"
    canvas.text(1486, 592, summary, size=19, color=BLUE, align="right")
    headers = ("标的代码", "原始净敞口数量", "抵消及划转数量", "剩余数量", "收盘价（元）", "剩余敞口（万元）")
    xs = (74, 500, 759, 1000, 1215, 1486)
    canvas.fill(60, 609, 1440, 38, HIGHLIGHT)
    for j, (x, name) in enumerate(zip(xs, headers)):
        canvas.text(x, 635, name, size=18, color=BLUE, bold=True, align="right" if j else "left")
    if not rows:
        message = "无达到阈值的标的" if available else "缺少有效的期末敞口明细，请核对业务归属日汇总"
        canvas.text(74, 675, message, size=18, color=MUTED)
    for i, (code, original, adjustment, net, close, value) in enumerate(rows):
        y = 647 + i * 38
        if i % 2:
            canvas.fill(60, y, 1440, 38, BACKGROUND)
        cells = (code, lots(original), lots(adjustment), lots(net), lots(close), amount(value) if value is not None else "缺价待核")
        for j, (x, cell) in enumerate(zip(xs, cells)):
            canvas.text(x, y + 26, cell, size=19, align="right" if j else "left",
                        color=signed_color(value) if j == 5 else INK, bold=j == 5)


def write_swap_business_chart(path, rows, *, title, start, scope, review=None, incomplete=()):
    latest = rows[-1] if rows else None
    day = latest["day"] if latest else None
    if latest and latest["daily"] is None:
        title += "（当日待核）"
    height = 683 + 38 * max(1, len(review[2])) if review else 551
    with image_canvas(path, height) as canvas:
        chart_header(canvas, title, start, day, scope=scope,
                     actual=latest.get("actual_day") if latest else None)
        valid = latest_row(rows, "daily")
        profit_plot(canvas, rows, valid["day"] if valid else None, start)
        profit_metrics(canvas, latest, start)
        size_metric(canvas, latest)
        caption = "场外四项收益变动 ＋ 2602 归属净收益 ＋ 业务间对冲补回 ＋ 剩余敞口损益划转"
        canvas.text(49, 524, caption + (" ＋ 借贷利息" if title.startswith("融券收益") else ""), size=17, color=MUTED)
        if incomplete:
            canvas.text(1490, 524, f"{len(incomplete)} 日有缺价未调整标的，详见日汇总", size=17, color=RED, align="right")
        if review:
            draw_exposure_review(canvas, review)


def write_desk_profit_chart(path, rows, *, title, start):
    latest = next((row for row in reversed(rows) if row["daily"] is not None or row["cumulative"] is not None), None)
    latest_interest = latest_row(rows, "interest")
    day = latest["day"] if latest else None
    interest_day = latest_interest["day"] if latest_interest else None
    latest_date = max(filter(None, (day, interest_day)), default=None)
    with image_canvas(path, 875) as canvas:
        chart_header(canvas, title + "收益", start, latest_date)
        profit_plot(canvas, rows, day, start, daily_label="每日收益与累计净利润", cumulative_label="累计净利润")
        profit_metrics(canvas, latest, start, daily_label="当日收益", cumulative_label="累计净利润")
        size_metric(canvas, latest)
        canvas.panel(46, 509, 1000, 313)
        canvas.text(76, 558, "累计利息成本", size=27, bold=True)
        canvas.text(79, 597, "累计（万元）", size=17, color=MUTED)
        xs = chart_axes(canvas, rows, 618, 769, interest_day)
        if latest_interest:
            values = wan_series(rows, "interest")
            y_at, _ = y_axis(canvas, values, 618, 769)
            curve(canvas, xs, values, y_at)
        else:
            canvas.text((LEFT + RIGHT) / 2, 695, "暂无可用利息成本", size=22, color=MUTED, align="center")
        canvas.panel(PANEL_X, 509, PANEL_W, 313)
        canvas.text(1097, 558, f"{interest_day} 利息成本" if interest_day else "利息成本待补", size=24, bold=True)
        canvas.text(1113, 625, "累计利息成本", size=19, color=MUTED)
        canvas.text(1113, 698, amount(latest_interest["interest"] if latest_interest else None), size=40, bold=True)
        canvas.text(1473, 698, "万元", size=17, color=MUTED, align="right")
        canvas.text(49, 851, "盈亏统计 linear · 累积盈亏统计 · 按盈亏统计报表日取数，原表未单列实际日", size=17, color=MUTED)


def percentage(value):
    return "—" if value is None else f"{signed(value * 100)}%"


def draw_index_exposure(canvas, rows):
    latest = latest_row(rows, "net")
    canvas.panel(46, 512, 1000, 376)
    canvas.text(76, 559, "指数增强净敞口及占比", size=27, bold=True)
    canvas.fill(665, 550, 22, 10, EXPOSURE_BAR)
    canvas.text(697, 561, "实际市值净敞口", size=17, color=MUTED)
    canvas.line(840, 555, 874, 555, BLUE, 3)
    canvas.text(883, 561, "净敞口占比", size=17, color=MUTED)
    canvas.text(79, 599, "净敞口（万元）", size=17, color=MUTED)
    canvas.text(1010, 599, "占比（%）", size=17, color=BLUE, align="right")
    xs = chart_axes(canvas, rows, 621, 836, latest["day"] if latest else None)
    if latest:
        actual = wan_series(rows, "net")
        ratios = [float(Decimal(row["ratio"]) * 100) if row["ratio"] is not None else None for row in rows]
        secondary = ratios if any(ratio is not None for ratio in ratios) else None
        y_at, scale = y_axis(canvas, actual, 621, 836, secondary=secondary, secondary_suffix="%")
        baseline = y_at(0)
        width = min(76, max(1.5, (RIGHT - LEFT) / len(rows) * 0.47))
        for x, value in zip(xs, actual):
            if value is not None:
                y = y_at(value)
                canvas.fill(x - width / 2, min(y, baseline), width, max(1, abs(y - baseline)), EXPOSURE_BAR)
        if secondary is not None:
            curve(canvas, xs, ratios, lambda value: y_at(value / scale))
    else:
        canvas.text((LEFT + RIGHT) / 2, 739, "起算日后暂无可用净敞口", size=22, color=MUTED, align="center")
    canvas.panel(PANEL_X, 512, PANEL_W, 376)
    canvas.text(1097, 559, f"{latest['day']} 日终" if latest else "同日敞口待补", size=27, bold=True)
    canvas.text(1106, 609, "实际市值净敞口", size=19, color=MUTED)
    canvas.text(1106, 647, amount(latest["net"] if latest else None), size=37, color=INK, bold=True)
    canvas.text(1483, 647, "万元", size=17, color=MUTED, align="right")
    canvas.line(1097, 666, 1486, 666)
    canvas.text(1106, 705, "净敞口占比", size=19, color=MUTED)
    canvas.text(1106, 743, percentage(latest["ratio"] if latest else None), size=37, color=BLUE, bold=True)
    canvas.line(1097, 762, 1486, 762)
    denominator = latest["single_side"] if latest else None
    short_value = f"{denominator / WAN:,.2f} 万元" if denominator is not None else "—"
    canvas.text(1106, 803, "场外指数空头市值", size=19, color=MUTED)
    canvas.text(1106, 840, short_value, size=30, color=INK, bold=True)
    canvas.text(49, 927, "合计含指数、非策略台场外股指期货和场内 5524。占比＝实际市值净敞口 ÷ 场外指数空头市值绝对值。",
                size=17, color=MUTED)


def write_income_gap(path, data):
    from .income_audit import REASONS

    def money(n):
        return "待核" if n is None else f"{n:+,.2f}"

    rows = [{"day": r[0].isoformat(), "daily": r[7], "cumulative": r[8]} for r in data]
    start, last = rows[0]["day"], rows[-1]
    latest = latest_row(rows, "daily")
    row = data[-1]
    with image_canvas(path, 924) as canvas:
        chart_header(canvas, "四业务收益与盈亏统计差额", start, last["day"])
        profit_plot(canvas, rows, latest["day"] if latest else None, start,
                    daily_label="当日差额与累计差额", cumulative_label="累计差额", gap=True)
        profit_metrics(canvas, last, start, daily_label="当日差额", cumulative_label="区间累计差额")
        canvas.panel(46, 510, 1468, 338)
        canvas.text(75, 554, "本期差额拆分（元）", size=26, bold=True)
        canvas.text(1480, 553, f"四业务 {money(row[5])}  减  盈亏统计可比收入 {money(row[6])}  ＝  {money(row[7])}",
                    size=21, align="right", bold=True)
        for i, (name, value) in enumerate(zip(REASONS, (*row[9:14], row[3], row[4], row[14]))):
            x, y = 75 + (i // 4) * 731, 607 + 45 * (i % 4)
            canvas.text(x, y, name, size=21, color=MUTED)
            canvas.text(x + 646, y, money(value), size=23, bold=True, align="right",
                        color=signed_color(value) if value is not None else MUTED)
        missing = sum(r["daily"] is None for r in rows)
        if missing:
            canvas.text(1113, 449, f"{missing} 期缺对照，累计待补", size=18, color=MUTED)
        canvas.line(75, 764, 1480, 764)
        loan = money(row[15]) + " 元" if not row[16] else "待核，详见附件"
        canvas.text(75, 802, f"互换实际日 {row[1]}    策略实际日 {row[2]}    融券已计借贷利息 {loan}（不重复加总）",
                    size=19, color=MUTED)
        canvas.text(49, 890, "四业务为指增、融券、多头及替换后策略台。可比收入取互换日报与策略合约。正差表示四业务较高，缺数不补零。", size=18, color=MUTED)
