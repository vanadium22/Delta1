"""A local minute basis chart for one product and continuous contract slot."""
from datetime import date
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import ttk

import pandas as pd

from .app_settings import output_directory
from .basis import PRODUCTS, TIMEZONE
from .range_history import select_series


class BasisChart(ttk.Frame):
    def __init__(self, parent, directory):
        super().__init__(parent, padding=15, style="Panel.TFrame")
        self.directory = directory
        self.events = Queue()
        self.points = None
        self.chart_title = ""
        self.series = tk.StringVar(value="IF")
        self.slot = tk.StringVar(value="00")
        self.spot = tk.StringVar(value="ETF 折算")
        self.units = tk.StringVar(value="点数")
        self.first = tk.StringVar()
        self.last = tk.StringVar()
        self.notice = tk.StringVar(value="设置日期范围后，从当前保存目录读取分钟基差。")
        bar = ttk.Frame(self, style="Panel.TFrame")
        bar.pack(fill="x")
        for title, var, values, width in (
            ("品种", self.series, tuple(PRODUCTS), 5),
            ("档位", self.slot, ("00", "01", "02", "03"), 5),
            ("基差", self.spot, ("ETF 折算", "现货指数"), 10),
            ("单位", self.units, ("点数", "年化 %"), 8),
            ("从", self.first, (), 12),
            ("至", self.last, (), 12),
        ):
            ttk.Label(bar, text=title, style="Panel.TLabel").pack(side="left", padx=(0, 4))
            control = (ttk.Combobox(bar, textvariable=var, values=values, state="readonly", width=width)
                       if values else ttk.Entry(bar, textvariable=var, width=width))
            control.pack(side="left", padx=(0, 8))
        self.button = ttk.Button(bar, text="绘图", command=self.load, style="Primary.TButton")
        self.button.pack(side="right")
        self.canvas = tk.Canvas(self, bg="white", highlightthickness=0, width=720, height=405)
        self.canvas.pack(fill="both", expand=True, pady=(14, 7))
        self.canvas.bind("<Configure>", self.draw)
        ttk.Label(self, textvariable=self.notice, style="Hint.TLabel", wraplength=760).pack(fill="x")

    def set_range(self, first, last):
        self.points = None
        self.canvas.delete("all")
        self.first.set(first)
        self.last.set(last)

    def load(self):
        try:
            first, last = date.fromisoformat(self.first.get().strip()), date.fromisoformat(self.last.get().strip())
            if first > last:
                raise ValueError()
        except ValueError:
            self.notice.set("请输入有效的起止日期，格式为 YYYY-MM-DD。")
            return
        try:
            output = output_directory(self.directory().strip())
        except (OSError, ValueError):
            self.notice.set("请先在下载页选择已有行情的本机保存目录。")
            return
        name = self.series.get() + self.slot.get()
        spot = "etf" if self.spot.get() == "ETF 折算" else "index"
        field = f"{spot}_annualized_pct" if self.units.get() == "年化 %" else f"{spot}_basis_points"
        label = f"{name}  {self.spot.get()}基差（{self.units.get()}）"
        self.button.configure(state="disabled")
        self.notice.set("正在读取本地分钟基差")
        Thread(target=self.read, args=(output, first, last, name, field, label), daemon=True).start()
        self.after(80, self.poll)

    def read(self, output, first, last, name, field, label):
        try:
            frame = select_series(output, first, last, name, field)
            frame["minute_end"] = pd.to_datetime(frame.minute_end, utc=True).dt.tz_convert(TIMEZONE)
            frame = frame.rename(columns={field: "value"}).sort_values("minute_end").reset_index(drop=True)
            frame["value"] = pd.to_numeric(frame.value, errors="coerce").replace(
                [float("inf"), -float("inf")], float("nan"))
        except (OSError, KeyError, ValueError, TypeError) as exc:
            self.events.put((f"本地基差读取失败（{type(exc).__name__}）。", None))
        else:
            self.events.put((label, frame))

    def poll(self):
        try:
            label, frame = self.events.get_nowait()
        except Empty:
            self.after(80, self.poll)
            return
        self.button.configure(state="normal")
        self.points, self.chart_title = frame, label
        self.draw()
        if frame is None:
            self.notice.set(label)
        elif frame.empty:
            self.notice.set("所选日期内未找到该档位的本地数据。")
        else:
            valid = frame.value.notna().sum()
            rolls = max(0, frame.contract.ne(frame.contract.shift()).sum() - 1)
            self.notice.set(f"{valid:,} / {len(frame):,} 个有效分钟  ·  {rolls} 次换月  ·  末日合约 {frame.contract.iloc[-1]}")

    def draw(self, _event=None):
        canvas = self.canvas
        canvas.delete("all")
        frame = self.points
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if frame is None or frame.empty or width < 160 or height < 120:
            canvas.create_text(width / 2, height / 2, text="选择范围后绘制本地分钟基差", fill="#506777")
            return
        values = frame.value
        if not values.notna().any():
            canvas.create_text(width / 2, height / 2, text="所选范围内该口径暂无有效基差", fill="#506777")
            return
        x0, x1, y0, y1 = 62, width - 24, 36, height - 42
        lower, upper = values.min(), values.max()
        padding = (upper - lower) * 0.08 if upper > lower else max(abs(lower) * 0.05, 0.01)
        lower, upper = lower - padding, upper + padding

        def x(position):
            return x0 + position / max(1, len(frame) - 1) * (x1 - x0)

        def y(value):
            return y1 - (value - lower) / (upper - lower) * (y1 - y0)

        canvas.create_text(x0, 12, text=self.chart_title, anchor="nw", fill="#182a3b")
        for tick in range(5):
            value = lower + (upper - lower) * tick / 4
            yy = y(value)
            canvas.create_line(x0, yy, x1, yy, fill="#e5ecf3")
            canvas.create_text(x0 - 7, yy, text=f"{value:.3g}", anchor="e", fill="#506777")
        if lower < 0 < upper:
            canvas.create_line(x0, y(0), x1, y(0), fill="#a4b6c8", dash=(3, 3))
        one_day = frame.minute_end.dt.date.nunique() == 1
        ticks = sorted({round(i * (len(frame) - 1) / 4) for i in range(5)})
        for position in ticks:
            xx = x(position)
            timestamp = frame.minute_end.iloc[position]
            label = timestamp.strftime("%H:%M" if one_day else "%m-%d %H:%M")
            canvas.create_text(xx, y1 + 15, text=label, anchor="n", fill="#506777")
        separated = (frame.minute_end.diff().ne(pd.Timedelta(minutes=1))
                     | frame.contract.ne(frame.contract.shift()) | values.shift().isna())
        for _, run in frame.loc[values.notna()].groupby(separated.cumsum()):
            indices = downsample(run.value, max(4, round(len(run) / len(frame) * (x1 - x0) * 3)))
            xy = [coordinate for i in indices for coordinate in (x(i), y(values.iloc[i]))]
            if len(xy) == 2:
                px, py = xy
                canvas.create_oval(px - 2, py - 2, px + 2, py + 2, fill="#205d9c", outline="", tags="curve")
            else:
                canvas.create_line(*xy, width=1.6, fill="#205d9c", tags="curve")
        for position in frame.index[frame.contract.ne(frame.contract.shift())][1:]:
            xx = x(position)
            canvas.create_line(xx, y0, xx, y1, fill="#9a6f36", dash=(3, 3), tags="roll")


def downsample(values, cap):
    """Keep first/last and extremes in each bucket, avoiding a smoothed-over peak."""
    if len(values) <= cap:
        return values.index.to_list()
    stride = max(1, (len(values) * 4 + cap - 1) // cap)
    keep = []
    for offset in range(0, len(values), stride):
        block = values.iloc[offset:offset + stride]
        keep.extend(sorted({block.index[0], block.idxmin(), block.idxmax(), block.index[-1]}))
    return keep
