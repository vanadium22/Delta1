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
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter

    from .index_enhancement import PNL_METRICS

    app = QGuiApplication.instance() or QGuiApplication([])
    family = chart_font()
    image = QImage(1520, 892, QImage.Format.Format_RGB32)
    image.fill(QColor("#EEF2F7"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    text = partial(_draw_text, painter, family)
    muted, positive, negative = "#50637C", "#CB6155", "#4B997C"
    otc = report["otc"]
    amounts = otc["amounts"] if otc else {}
    groups = (("customer", "指增空头"), ("otc_hedge", "场外对冲"))
    labels = ("已实现资产", "已实现利率", "待实现资产", "待实现利率")
    plotted = {key: [None if value is None else float(Decimal(value) / 10000)
                     for value in amounts.get(key, (None,) * len(labels))] for key, _ in groups}
    floor, ceiling, _, ticks, digits = _amount_ticks([value for series in plotted.values() for value in series])

    def at(value):
        return 241 + 575 * (value - floor) / (ceiling - floor)

    def rect(x, y, width, height, color):
        painter.fillRect(QRectF(x, y, width, height), QColor(color))

    def display(value):
        return "—" if value is None else f"{Decimal(value) / 10000:,.2f}"

    try:
        text(48, 67, "指数增强收益", size=39, bold=True)
        day = report["valuation_date"] or "待补"
        requested = report["requested_date"] or day
        source_day = report["source_date"] or "未确认"
        text(48, 105, f"场外估值日  {day}     计划检查至  {requested}     共享源确认日  {source_day}", size=19, color=muted)
        rect(46, 130, 940, 690, "#FFFFFF")
        rect(1006, 130, 468, 300, "#FFFFFF")
        rect(1006, 450, 468, 370, "#FFFFFF")
        text(76, 177, "场外收益余额（万元）", size=26, bold=True)
        for y, (group, caption) in zip((225, 510), groups):
            values = amounts.get(group, (None,) * len(labels))
            rect(76, y + 12, 880, 1, "#E0E7EF")
            count = otc["rows"][group] if otc else "—"
            text(76, y, f"{caption} · {count} 条", size=21, bold=True)
            for tick in ticks:
                x = at(tick)
                rect(x, y + 23, 1, 184, "#899BB0" if abs(tick) < 1e-9 else "#E0E7EF")
                text(x, y + 229, f"{tick:,.{digits}f}", size=15, color=muted, align="center")
            zero = at(0)
            for i, (name, raw, value) in enumerate(zip(labels, values, plotted[group])):
                row_y = y + 53 + i * 45
                text(76, row_y, name, size=19)
                if value:
                    end = at(value)
                    rect(min(zero, end), row_y - 17, max(1, abs(end - zero)), 19,
                         positive if value > 0 else negative)
                text(954, row_y, display(raw), size=19, bold=True, align="right")

        totals = otc["totals"] if otc else {}
        text(1030, 177, "场外余额汇总", size=25, bold=True)
        text(1449, 177, "万元", size=17, color=muted, align="right")
        for y, (group, caption) in zip((219, 259, 299), (*groups, ("otc_total", "场外合计"))):
            rect(1030, y + 14, 420, 1, "#E0E7EF")
            text(1030, y, caption, size=21, bold=group == "otc_total")
            text(1449, y, display(totals.get(group)), size=23, bold=True, align="right")
        if otc:
            text(1030, 341, f"指增空头含量化交易台 {otc['internal_customer_rows']} 条", size=18, color=muted)
            text(1030, 372, f"场外对冲含名单外标的 {otc['hedge_outside_indexes']} 条", size=18, color=muted)
            if otc["issues"]:
                text(1030, 403, "部分收益缺项，明细见本机 JSON。", size=18, color=muted)
        else:
            text(1030, 341, "估值待补，检查结果见日更日志。", size=18, color=muted)

        account = report["account"]
        same_day = account["same_day"]
        comparison = report["comparison"]
        text(1030, 492, "共同日收益分拆", size=25, bold=True)
        text(1449, 492, "万元", size=17, color=muted, align="right")
        common = same_day["date"] if same_day else "待补"
        text(1030, 527, f"共同交易日  {common}  ·  5524 截止日  {account['through']}", size=17, color=muted)
        periods = (("daily", "当日", 1310), ("ytd", "年内累计", 1449))
        for _, heading, x in periods:
            text(x, 567, heading, size=17, color=muted, align="right")
        for i, (metric, caption) in enumerate(PNL_METRICS.items()):
            y = 603 + i * 39
            emphasized = metric in {"all_hedges", "business_total"}
            if emphasized:
                rect(1026, y - 25, 428, 35, "#EEF3FA")
            text(1030, y, caption, size=19, bold=emphasized)
            for period, _, x in periods:
                value = comparison[period]["pnl"][metric] if comparison else None
                text(x, y, display(value), size=20, bold=emphasized, align="right")
        basis = (same_day["pnl_source"] or "待核") if same_day else account["last_available_date"] or "待补"
        text(1030, 798, ("5524 单日来源  " if same_day else "5524 最近单日有值日  ") + basis, size=16, color=muted)
        text(48, 862, "收益互换日报 · 存续合约估值  /  所有对冲＝场外期间盈亏＋5524 场内净盈亏  /  「—」表示缺项",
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
