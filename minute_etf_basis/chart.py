"""A local minute basis chart for one product and continuous contract slot."""
from datetime import date
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import ttk

import pandas as pd

from .app_settings import output_directory
from .basis import PRODUCTS, TIMEZONE
from .liquidity import chart_data


class BasisChart(ttk.Frame):
    def __init__(self, parent, directory):
        super().__init__(parent, padding=15, style="Panel.TFrame")
        self.directory = directory
        self.events = Queue()
        self.points = None
        self.chart_title = ""
        self.series = tk.StringVar(value="IF–510300")
        self.slot = tk.StringVar(value="00")
        self.spot = tk.StringVar(value="ETF 折算")
        self.units = tk.StringVar(value="点数")
        self.first = tk.StringVar()
        self.last = tk.StringVar()
        self.notice = tk.StringVar(value="设置日期范围后，从当前保存目录读取分钟基差。")
        bar = ttk.Frame(self, style="Panel.TFrame")
        bar.pack(fill="x")
        for title, var, values, width in (
            ("组合", self.series, tuple(root+"–"+pair[1][:6] for root, pair in PRODUCTS.items()), 11),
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
        self.canvas.bind("<Motion>", self.hover)
        self.canvas.bind("<Leave>", self.clear_cursor)
        self.caption = ""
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
        name = self.series.get()[:2] + self.slot.get()
        spot = "etf" if self.spot.get() == "ETF 折算" else "index"
        field = f"{spot}_annualized_pct" if self.units.get() == "年化 %" else f"{spot}_basis_points"
        label = f"{name}  {self.spot.get()}基差（{self.units.get()}）"
        self.button.configure(state="disabled")
        self.notice.set("正在读取本地分钟基差")
        Thread(target=self.read, args=(output, first, last, name, field, label), daemon=True).start()
        self.after(80, self.poll)

    def read(self, output, first, last, name, field, label):
        try:
            frame = chart_data(output, first, last, name, field)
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
            self.caption = (f"{valid:,} / {len(frame):,} 个有效分钟  ·  {rolls} 次换月  ·  "
                            f"末日合约 {frame.contract.iloc[-1]}  ·  移动鼠标核对价格与成交量")
            self.notice.set(self.caption)

    def clear_cursor(self, _event):
        self.canvas.delete("cursor")
        if self.points is not None and not self.points.empty:
            self.notice.set(self.caption)

    def hover(self, event):
        self.canvas.delete("cursor")
        frame = self.points
        if frame is None or frame.empty:
            return
        width = self.canvas.winfo_width()-124
        if width <= 0:
            return
        ratio = min(1, max(0, (event.x-72)/width))
        i = round(ratio*(len(frame)-1))
        x = 72 + i*width/max(1, len(frame)-1)
        self.canvas.create_line(x, 24, x, self.canvas.winfo_height()-28,
                                fill="#475569", dash=(3, 2), tags="cursor")
        r = frame.iloc[i]

        def fmt(value, digits=0):
            return "—" if pd.isna(value) else f"{value:,.{digits}f}"

        self.notice.set(f"{r.minute_end:%Y-%m-%d %H:%M}  {r.contract}  期货 {fmt(r.future_close, 2)}"
                        f"  指数 {fmt(r.index_close, 2)}  ETF {fmt(r.etf_close, 3)}  基差 {fmt(r.value, 4)}"
                        f"  |  ETF {fmt(r.etf_volume_shares)} 份  3日 {fmt(r.mean3, 1)}  30日 {fmt(r.mean30, 1)}"
                        f"  期货 {fmt(r.future_volume)} 手")

    def draw(self, _event=None):
        canvas = self.canvas
        canvas.delete("all")
        frame = self.points
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if frame is None or frame.empty or width < 160 or height < 120:
            canvas.create_text(width / 2, height / 2, text="选择范围后绘制本地分钟基差", fill="#506777")
            return
        left, right, bottom = 72, width-52, height-30

        def x(index):
            return left + index/max(1, len(frame)-1)*(right-left)

        breaks = (frame.minute_end.diff().ne(pd.Timedelta(minutes=1))
                  | frame.contract.ne(frame.contract.shift()))
        panels = [(self.chart_title, [("value", "#205d9c")]),
                  ("ETF 分钟量（份）", [("etf_volume_shares", "#18796b"), ("mean3", "#b95e16"),
                                    ("mean30", "#7354ac")]),
                  ("期货分钟量（手）", [("future_volume", "#396997")])]
        for n, (title, lines) in enumerate(panels):
            top, base = int(n*bottom/3)+22, int((n+1)*bottom/3)-5
            canvas.create_text(left, top-12, text=title, anchor="w", fill=lines[0][1])
            if n == 1:
                for j, text in enumerate(("3 日同期均量", "30 日同期均量")):
                    canvas.create_text(left+160+j*145, top-12, text=text, anchor="w", fill=lines[j+1][1])
            block = frame[[key for key, _ in lines]]
            lo, hi = (0 if n else block.min().min()), block.max().max()
            if pd.isna(hi):
                canvas.create_text(width/2, (top+base)/2, text="暂无有效数据", fill="#506777")
                continue
            if hi == lo:
                hi += 1 if n else .01
            def y(v):
                return base - (v-lo)/(hi-lo)*(base-top)
            for v in (lo, (lo+hi)/2, hi):
                canvas.create_line(left, y(v), right, y(v), fill="#e5ecf3")
                canvas.create_text(left-6, y(v), text=f"{v:.4g}", anchor="e", fill="#506777")
            if lo < 0 < hi:
                canvas.create_line(left, y(0), right, y(0), fill="#94a3b8", dash=(3, 3))
            for key, color in lines:
                values = frame[key]
                valid = values.dropna()
                for _, run in valid.groupby((breaks | values.shift().isna()).cumsum()):
                    indices = downsample(run, max(4, round(len(run)/len(frame)*(right-left)*3)))
                    coords = [(x(i), y(values.iloc[i])) for i in indices]
                    if len(coords) == 1:
                        px, py = coords[0]
                        canvas.create_oval(px-1, py-1, px+1, py+1, fill=color, outline="")
                    else:
                        canvas.create_line(*coords, fill=color, width=1.3, tags="curve")
        one_day = frame.minute_end.dt.date.nunique() == 1
        for i in sorted({round(j*(len(frame)-1)/4) for j in range(5)}):
            stamp = frame.minute_end.iloc[i].strftime("%H:%M" if one_day else "%m-%d %H:%M")
            canvas.create_text(x(i), bottom+12, text=stamp, fill="#506777")
        for i in frame.index[frame.contract.ne(frame.contract.shift())][1:]:
            canvas.create_line(x(i), 22, x(i), bottom, fill="#9a6f36", dash=(3, 3), tags="roll")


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
