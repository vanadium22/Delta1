"""Export account performance charts as PNG using the company Qt runtime."""

from collections import defaultdict
from decimal import Decimal
from functools import partial
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

COLORS = {"2602": "#2563B5", "5526": "#148579", "5524": "#BC652A", "合计": "#27374D"}
CHART_VERSION = 2
ACCOUNT_NOTES = ("单日及累计盈亏已扣流水手续费。权益与资金明细齐全时采用结算权益差。",
                 "曲线断点表示该交易日缺少必要数据。逐日口径、费用和完整度见 Excel。")


def chart_font():
    from PySide6.QtGui import QFont, QFontDatabase, QFontMetrics

    windows_fonts = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts"
    families = []
    for filename in ("msyh.ttc", "simhei.ttf", "simsun.ttc"):
        path = windows_fonts / filename
        if path.is_file():
            font_id = QFontDatabase.addApplicationFont(str(path))
            if font_id >= 0:
                families.extend(QFontDatabase.applicationFontFamilies(font_id))
    for family in dict.fromkeys([*families, "Microsoft YaHei", "Noto Sans CJK SC", "SimHei"]):
        metrics = QFontMetrics(QFont(family))
        if all(metrics.inFont(char) for char in "账户012"):
            return family
    raise RuntimeError("收益图片需要可用的中文字体（例如微软雅黑）。")


def write_charts(paths, history, annual):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance() or QGuiApplication([])
    family = chart_font()
    for path, timeline, title, key in (
        (paths[0], history, "历史至今 · 账户收益", "history_pnl"),
        (paths[1], annual, f"{annual[-1]['day'][:4]}年 · 账户收益", "ytd_pnl"),
    ):
        write_chart(path, timeline, title, key, family)
    # Hold the Qt application while fonts and images are in use.
    del app


def _draw_text(painter, family, x, y, label, *, size=16, color="#25354A", bold=False, align="left"):
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor, QFont, QFontMetricsF

    font = QFont(family)
    font.setPixelSize(size)
    font.setBold(bold)
    painter.setFont(font)
    painter.setPen(QColor(color))
    if align != "left":
        width = QFontMetricsF(font).horizontalAdvance(label)
        x -= width if align == "right" else width / 2
    painter.drawText(QPointF(x, y), label)


def _amount_ticks(values):
    known = [value for value in values if value is not None]
    floor, ceiling = min([0, *known]), max([0, *known])
    spread = ceiling - floor or 1
    raw_step = spread / 4
    power = 10 ** math.floor(math.log10(raw_step))
    step = min(value * power for value in (1, 2, 2.5, 5, 10) if value * power >= raw_step)
    floor = math.floor(floor / step) * step
    ceiling = math.ceil(ceiling / step) * step
    if floor == ceiling:
        floor, ceiling = -step, step
    digits = max(0, min(6, -math.floor(math.log10(step)) + (step / power == 2.5)))
    ticks = [floor + index * step for index in range(round((ceiling - floor) / step) + 1)]
    return floor, ceiling, step, ticks, digits


def _save_png(image, path):
    with NamedTemporaryFile(dir=path.parent, suffix=".png", delete=False) as temporary:
        stage = Path(temporary.name)
    try:
        if not image.save(str(stage), "PNG"):
            raise OSError(f"无法保存收益图：{path}")
        stage.replace(path)
    finally:
        stage.unlink(missing_ok=True)


def write_strategy_chart(path, timeline, *, latest):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QPointF, QRectF
    from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPen

    app = QGuiApplication.instance() or QGuiApplication([])
    family = chart_font()
    image = QImage(1740, 960, QImage.Format.Format_RGB32)
    image.fill(QColor("#EEF2F7"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    text = partial(_draw_text, painter, family)

    left, right = 165, 1090
    chart_right, summary_left, summary_right = 1190, 1210, 1694
    navy, positive, negative = "#254F90", "#CB6155", "#4B997C"
    muted, grid, zero = "#50637C", "#E0E7EF", "#899BB0"
    days = [row["day"] for row in timeline]
    series = {key: [float(row[key]) / 10000 if row[key] is not None else None for row in timeline]
              for key in ("daily_total", "ytd_total", "ytd_difference")}
    spacing = (right - left) / max(1, len(days) - 1)
    plot_positions = [(left + right) / 2] if len(days) == 1 else [left + i * spacing for i in range(len(days))]
    bar_width = min(15, spacing * .68)
    tick_count = min(7, len(days))
    tick_indices = [0] if tick_count == 1 else [
        round(i * (len(days) - 1) / (tick_count - 1)) for i in range(tick_count)
    ]

    def stroke(x1, y1, x2, y2, color, width=1):
        painter.setPen(QPen(QColor(color), width))
        painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    def guides(top, bottom, *, dates=False):
        for index in tick_indices:
            x = plot_positions[index]
            stroke(x, top, x, bottom, "#ECF1F6")
            if dates:
                text(x, bottom + 29, days[index][5:], size=17, color=muted, align="center")

    def amount_axis(values, top, bottom, *, side, color, highlight_zero=False):
        floor, ceiling, step, ticks, digits = _amount_ticks(values)

        def y_at(value):
            return bottom - (bottom - top) * (value - floor) / (ceiling - floor)

        for value in ticks:
            at_zero = abs(value) < step / 100
            y = y_at(value)
            label = f"{0 if at_zero else value:,.{digits}f}"
            if side == "left":
                stroke(left, y, right, y, zero if at_zero and highlight_zero else grid)
                text(left - 14, y + 6, label, size=17, color=color, align="right")
            else:
                text(right + 14, y + 6, label, size=17, color=color)
        return y_at

    def curve(values, y_at):
        previous = None
        for x, value in zip(plot_positions, values):
            if value is None:
                previous = None
                continue
            y = y_at(value)
            if previous is not None:
                stroke(*previous, x, y, navy, 3)
            painter.setPen(QColor(navy))
            painter.setBrush(QColor(navy))
            painter.drawEllipse(QPointF(x, y), 2.2, 2.2)
            previous = (x, y)

    def summary_panel():
        painter.fillRect(QRectF(summary_left, 130, summary_right - summary_left, 545), QColor("#FFFFFF"))
        label_x = summary_left + 24
        amount_columns = (("daily", "当日", summary_left + 329), ("annual", "年内累计", summary_right - 24))
        text(label_x, 174, "最新对账日指标", size=25, bold=True)
        text(label_x, 211, f"{latest['day']}  ·  万元", size=17, color=muted)
        for _, label, x in amount_columns:
            text(x, 251, label, size=17, color=muted, bold=True, align="right")
        metrics = (
            ("excel_total", "原始 Excel 总收益", "个股＋全部 ETF＋Excel 股指期货"),
            ("replacement", "使用 5526 的总收益", "个股＋全部 ETF＋5526 实盘"),
            ("excel_futures", "Excel 股指期货", ""),
            ("actual_futures", "5526 实盘净盈亏", ""),
            ("difference", "差额", "5526 − Excel 股指期货"),
        )
        for index, (key, label, detail) in enumerate(metrics):
            y = 302 + index * 79
            stroke(label_x, y - 39, summary_right - 24, y - 39, grid)
            text(label_x, y, label, size=20, bold=True)
            if detail:
                text(label_x, y + 28, detail, size=16, color=muted)
            for period, _, x in amount_columns:
                value = latest[period][key]
                text(x, y, "—" if value is None else f"{value / 10000:,.2f}", size=21, bold=True, align="right")

    try:
        text(48, 67, "策略台收益", size=39, bold=True)
        text(49, 105, f"{days[0]} 至 {days[-1]}  ·  {len(days)} 个交易日", size=19, color=muted)
        painter.fillRect(QRectF(46, 130, chart_right - 46, 422), QColor("#FFFFFF"))
        painter.fillRect(QRectF(46, 574, chart_right - 46, 326), QColor("#FFFFFF"))

        text(76, 174, "实际总收益（替换后合计）", size=27, bold=True)
        stroke(622, 167, 652, 167, navy, 3)
        text(663, 173, "年内累计净盈亏", size=18, color=muted)
        for x, color, label in ((838, positive, "每日盈利"), (993, negative, "每日亏损")):
            painter.fillRect(QRectF(x, 160, 27, 12), QColor(color))
            text(x + 37, 173, label, size=18, color=muted)
        text(76, 212, "年内累计（万元）", size=17, color=navy)
        text(chart_right - 33, 212, "每日盈亏（万元）", size=17, color=muted, align="right")
        guides(242, 520)
        cumulative_y = amount_axis(series["ytd_total"], 242, 520, side="left", color=navy)
        daily_y = amount_axis(series["daily_total"], 242, 520, side="right", color=muted)
        daily_zero = daily_y(0)
        stroke(left - 9, daily_zero, right + 9, daily_zero, zero, 1.2)
        for x, value in zip(plot_positions, series["daily_total"]):
            if value is None or value == 0:
                continue
            y = daily_y(value)
            painter.fillRect(QRectF(x - bar_width / 2, min(y, daily_zero), bar_width,
                                    max(1.5, abs(y - daily_zero))), QColor(positive if value > 0 else negative))
        curve(series["ytd_total"], cumulative_y)
        if all(value is None for key in ("daily_total", "ytd_total") for value in series[key]):
            text((left + right) / 2, 369, "该期间缺少可用实际总收益", size=21, color=muted, align="center")

        text(76, 617, "差额 · 年内累计（万元）", size=25, bold=True)
        text(chart_right - 33, 617, "5526 实盘净盈亏 − Excel 股指期货", size=18, color=muted, align="right")
        guides(657, 852, dates=True)
        difference_y = amount_axis(series["ytd_difference"], 657, 852, side="left", color=muted, highlight_zero=True)
        curve(series["ytd_difference"], difference_y)
        if all(value is None for value in series["ytd_difference"]):
            text((left + right) / 2, 744, "该期间缺少可用累计差额", size=21, color=muted, align="center")
        summary_panel()
        text(49, 937, "Excel 仅统计策略部交易台 DOB 确认书。缺项时折线断开，指标显示「—」。",
             size=17, color=muted)
    finally:
        painter.end()
    _save_png(image, path)
    del app


def write_index_enhancement_chart(path, report):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QPointF, QRectF
    from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPen

    app = QGuiApplication.instance() or QGuiApplication([])
    family = chart_font()
    image = QImage(1540, 695, QImage.Format.Format_RGB32)
    image.fill(QColor("#EEF2F7"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    text = partial(_draw_text, painter, family)
    muted, navy, positive, negative = "#50637C", "#254F90", "#CB6155", "#4B997C"
    grid = "#E0E7EF"
    left, right, top, bottom = 161, 934, 248, 573
    timeline = report["timeline"]
    days = [row["date"] for row in timeline]
    interval_baseline = report.get("interval_baseline")
    cumulative_period = "interval" if interval_baseline else "ytd"
    cumulative_label = "区间累计" if interval_baseline else "年内累计"
    values = {period: [(row[period] or {}).get("business_total") for row in timeline]
              for period in ("daily", cumulative_period)}
    spacing = (right - left) / max(1, len(days) - 1)
    positions = [(left + right) / 2] if len(days) == 1 else [left + i * spacing for i in range(len(days))]

    def rect(x, y, width, height, color):
        painter.fillRect(QRectF(x, y, width, height), QColor(color))

    def stroke(x1, y1, x2, y2, color, width=1):
        painter.setPen(QPen(QColor(color), width))
        painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    def display(value):
        return "—" if value is None else f"{Decimal(value) / 10000:,.2f}"

    def axis(amounts, cumulative):
        floor, ceiling, step, ticks, digits = _amount_ticks(amounts)

        def y_at(value):
            return bottom - (bottom - top) * (value - floor) / (ceiling - floor)

        for tick in ticks:
            zero = abs(tick) < step / 100
            y = y_at(tick)
            if cumulative:
                stroke(left, y, right, y, grid)
            text(left - 13 if cumulative else right + 13, y + 6,
                 f"{0 if zero else tick:,.{digits}f}", size=16,
                 color=navy if cumulative else muted, align="right" if cumulative else "left")
        return y_at

    try:
        text(44, 68, "指数增强收益", size=39, bold=True)
        first = days[0] if days else "—"
        last = days[-1] if days else "—"
        visible_day = report["valuation_date"] or "待补"
        account_day = report["account"]["through"]
        text(46, 106, f"{first} 至 {last}  ·  互换日报 {visible_day}  ·  5524 截至 {account_day}", size=19, color=muted)
        rect(44, 129, 1004, 499, "#FFFFFF")
        rect(1068, 129, 428, 499, "#FFFFFF")
        text(72, 174, "总收益", size=27, bold=True)
        stroke(546, 167, 573, 167, navy, 3)
        text(582, 174, cumulative_label, size=17, color=muted)
        for x, color, heading in ((694, positive, "当日盈利"), (810, negative, "当日亏损")):
            rect(x, 158, 21, 14, color)
            text(x + 29, 174, heading, size=17, color=muted)
        text(73, 215, f"{cumulative_label}（万元）", size=17, color=navy)
        text(1018, 215, "每日盈亏（万元）", size=17, color=muted, align="right")

        coverage = report["coverage"]
        cumulative_days = coverage[f"{cumulative_period}_total_days"]
        if coverage["daily_total_days"] or cumulative_days:
            tick_count = min(6, len(days))
            indices = [0] if tick_count == 1 else [round(i * (len(days) - 1) / (tick_count - 1)) for i in range(tick_count)]
            for i in indices:
                x = positions[i]
                stroke(x, top, x, bottom, "#ECF1F6")
                text(x, bottom + 31, days[i][5:], size=16, color=muted, align="center")
            daily, cumulative = ([None if value is None else float(Decimal(value) / 10000) for value in values[period]]
                                 for period in ("daily", cumulative_period))
            if cumulative_days:
                y_cumulative = axis(cumulative, True)
            if coverage["daily_total_days"]:
                y_daily = axis(daily, False)
                zero = y_daily(0)
                stroke(left, zero, right, zero, "#899BB0")
                width = min(16, max(2, spacing * .65))
                for x, value in zip(positions, daily):
                    if value is not None:
                        y = y_daily(value)
                        rect(x - width / 2, min(y, zero), width, max(1.5, abs(y - zero)),
                             positive if value > 0 else negative if value < 0 else "#899BB0")
            if cumulative_days:
                previous = None
                for x, value in zip(positions, cumulative):
                    if value is None:
                        previous = None
                        continue
                    y = y_cumulative(value)
                    if previous:
                        stroke(*previous, x, y, navy, 3)
                    painter.setPen(QColor(navy))
                    painter.setBrush(QColor(navy))
                    painter.drawEllipse(QPointF(x, y), 2.6, 2.6)
                    previous = (x, y)
        else:
            text(546, 413, "暂无可合并的总收益", size=23, color=muted, align="center")

        comparison = report["comparison"]
        text(1092, 174, "收益分拆", size=25, bold=True)
        common = comparison["date"] if comparison else "共同交易日待补"
        text(1092, 218, f"{common}  ·  万元", size=18, color=muted)
        periods = (("daily", "当日", 1344), (cumulative_period, cumulative_label, 1472))
        for _, heading, x in periods:
            text(x, 267, heading, size=18, color=muted, align="right")
        metrics = (("customer", "指增空头"), ("otc_hedge", "量化组场外对冲"),
                   ("on_exchange_hedge", "场内5524对冲"), ("business_total", "总收益"))
        for i, (metric, caption) in enumerate(metrics):
            y = 325 + i * 62
            if metric == "business_total":
                rect(1086, y - 29, 392, 44, "#EDF3FB")
            stroke(1092, y - 31, 1472, y - 31, grid)
            text(1092, y, caption, size=20, bold=True)
            for period, _, x in periods:
                section = comparison[period] if comparison else None
                value = section["pnl"][metric] if section else None
                text(x, y, display(value), size=20, bold=True, align="right")
        anchor = coverage["year_anchor"]
        if interval_baseline:
            text(1092, 565, f"累计起点  {interval_baseline['date']} 收盘", size=16, color=muted)
        elif anchor in coverage["missing_reports"]:
            text(1092, 565, f"年末基准待补  {anchor}", size=16, color=muted)
        elif coverage["first_trading_date"] in coverage["missing_reports"]:
            text(1092, 565, f"开年估值待补  {coverage['first_trading_date']}", size=16, color=muted)
        elif comparison and comparison["ytd"]["pnl"]["on_exchange_hedge"] is None:
            text(1092, 565, "5524 年内净盈亏待补", size=16, color=muted)
        text(46, 667, f"历史互换日报待补 {len(coverage['missing_reports'])} 日  ·  缺项标为「—」，收益曲线按缺项断开",
             size=17, color=muted)
    finally:
        painter.end()
    _save_png(image, Path(path))
    del app


def write_chart(path, timeline, title, cumulative_key, family):
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPen

    series = defaultdict(list)
    days = list(dict.fromkeys(row["day"] for row in timeline))
    for row in timeline:
        series[row["account"]].append(row)

    image = QImage(1440, 1010, QImage.Format.Format_RGB32)
    panel_end = 1394
    image.fill(QColor("#F3F6FA"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    text = partial(_draw_text, painter, family)

    def panel(top, label, metric):
        painter.fillRect(QRectF(46, top, panel_end - 46, 361), QColor("#FFFFFF"))
        text(70, top + 37, label, size=23, bold=True)
        text(70, top + 69, "金额 · 万元", color="#5C6C80")
        left, right, first_y, last_y = 150, panel_end - 40, top + 90, top + 303
        by_account = {account: [float(row[metric]) / 10000 if row[metric] is not None else None
                               for row in series[account]] for account in COLORS}
        known = [value for points in by_account.values() for value in points if value is not None]
        floor, ceiling, step, levels, digits = _amount_ticks(known)

        def x_at(index):
            return (left + right) / 2 if len(days) == 1 else left + (right - left) * index / (len(days) - 1)

        def y_at(value):
            return last_y - (last_y - first_y) * (value - floor) / (ceiling - floor)

        for value in levels:
            y = y_at(value)
            painter.setPen(QPen(QColor("#AAB8C9" if abs(value) < step / 100 else "#E0E7EF"), 1))
            painter.drawLine(QPointF(left, y), QPointF(right, y))
            text(68, y + 5, f"{0 if abs(value) < step / 100 else value:,.{digits}f}", size=15, color="#5C6C80")
        ticks = 1 if len(days) == 1 else min(7, len(days))
        for step_index in range(ticks):
            index = 0 if ticks == 1 else round((len(days) - 1) * step_index / (ticks - 1))
            label = days[index][2:] if days[0][:4] != days[-1][:4] else days[index][5:]
            text(x_at(index) - 32, last_y + 29, label, size=15, color="#5C6C80")
        for account, points in by_account.items():
            color = QColor(COLORS[account])
            width = 3.0 if account == "合计" else 2.0
            painter.setPen(QPen(color, width, Qt.PenStyle.DashLine if account == "合计" else Qt.PenStyle.SolidLine))
            painter.setBrush(color)
            previous = None
            for index, value in enumerate(points):
                point = None if value is None else QPointF(x_at(index), y_at(value))
                if point is not None:
                    if previous is not None:
                        painter.drawLine(previous, point)
                    painter.drawEllipse(point, 2.5 if account == "合计" else 2.0, 2.5 if account == "合计" else 2.0)
                previous = point
        if not known:
            text(574, top + 192, "该期间待补行情或权益数据", size=23, color="#5C6C80")

    try:
        text(47, 76, title, size=38, bold=True)
        text(48, 117, f"{days[0]} 至 {days[-1]}  |  {len(days)} 个交易日", size=18, color="#50637C")
        for index, (account, color) in enumerate(COLORS.items()):
            left = 850 + index * 133
            painter.setPen(QPen(QColor(color), 4, Qt.PenStyle.DashLine if account == "合计" else Qt.PenStyle.SolidLine))
            painter.drawLine(QPointF(left, 108), QPointF(left + 27, 108))
            text(left + 36, 114, account, size=17, bold=True)
        panel(152, "单日净盈亏", "pnl")
        panel(533, "累计净盈亏", cumulative_key)
        for index, note in enumerate(ACCOUNT_NOTES):
            text(48, 945 + index * 32, note, size=17, color="#50637C")
    finally:
        painter.end()
    _save_png(image, path)
