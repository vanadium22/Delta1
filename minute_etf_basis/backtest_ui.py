"""Tk adapter for the same offline backtest used from Python."""
import os
from queue import Queue, Empty
from threading import Thread
import tkinter as tk
from tkinter import ttk, filedialog

import pandas as pd

from .app_settings import output_directory
from .backtest import Settings, export_results, run_backtest
from .signals import EXAMPLE, normalize_signals, write_signals


PARAMETERS = [
    ("quota", "融券额度（万元）", .0001), ("share_unit", "ETF 拆单单位（份）", 1),
    ("etf_limit", "TWAP ETF 上限（%）", 100), ("fast_rate", "快速补单（%）", 100),
    ("etf_fee", "ETF 费（万分之）", 10000), ("open_fee", "开仓费（万分之）", 10000),
    ("close_fee", "平昨费（万分之）", 10000), ("today_fee", "平今费（万分之）", 10000),
    ("etf_slip", "ETF 滑点（万分之）", 10000), ("future_slip", "期货滑点（万分之）", 10000),
    ("etf_tax", "ETF 卖出税（万分之）", 10000), ("future_tax", "期货卖出税（万分之）", 10000),
]


def display(key, value):
    if pd.isna(value):
        return "—"
    if key.endswith(("率", "回撤")):
        return f"{value:.3%}"
    if isinstance(value, float):
        return f"{value:,.6f}".rstrip("0").rstrip(".")
    return str(value)


class BacktestPanel(ttk.Frame):
    def __init__(self, parent, directory):
        super().__init__(parent, padding=10)
        self.directory, self.events = directory, Queue()
        self.result, self.inputs = {}, {}
        self.notice = tk.StringVar(value="选择一个或多个 CSV / Excel 文件。每行一腿，日期与交易组共同识别一组。")
        self.sync, self.fast = tk.BooleanVar(), tk.BooleanVar()
        self.end = tk.StringVar()
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 6))
        self.buttons = []
        for label, command in (("保存模板", self.template), ("导入指令", self.load),
                               ("运行回测", self.run), ("导出结果", self.export)):
            button = ttk.Button(bar, text=label, command=command)
            button.pack(side="left", padx=3)
            self.buttons.append(button)
        ttk.Label(bar, text="估值至（可选）").pack(side="left", padx=(12, 3))
        ttk.Entry(bar, width=12, textvariable=self.end).pack(side="left")
        ttk.Label(self, textvariable=self.notice, wraplength=750).pack(anchor="w", pady=4)
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True)
        params = ttk.Frame(self.tabs, padding=14)
        self.tabs.add(params, text="参数")
        defaults = Settings()
        for i, (key, label, scale) in enumerate(PARAMETERS):
            r, c = divmod(i, 2)
            value = tk.StringVar(value=f"{getattr(defaults, key)*scale:g}")
            self.inputs[key] = value
            ttk.Label(params, text=label).grid(row=r, column=2*c, sticky="w", padx=6, pady=5)
            ttk.Entry(params, textvariable=value, width=13).grid(row=r, column=2*c+1, padx=(5, 25))
        for i, (text, value) in enumerate((("两腿同步成交", self.sync), ("强制快速成交至 14:57", self.fast))):
            ttk.Checkbutton(params, text=text, variable=value).grid(row=6, column=i*2, columnspan=2,
                                                                   sticky="w", padx=5, pady=8)
        ttk.Label(params, text="GPercent 使用指令参与率。费用与滑点按万分之填写，融券利息暂不计。").grid(
            row=7, column=0, columnspan=4, sticky="w")
        self.summary = tk.StringVar()
        plot = ttk.Frame(self.tabs)
        self.tabs.add(plot, text="净值")
        ttk.Label(plot, textvariable=self.summary, wraplength=730).pack(anchor="w", pady=6)
        self.canvas = tk.Canvas(plot, background="white", height=220, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self.draw)
        self.tables = {}
        for name in ("指令", "绩效", "每日", "订单", "成交", "持仓", "周期"):
            tab = ttk.Frame(self.tabs)
            self.tabs.add(tab, text=name)
            tree = ttk.Treeview(tab, show="headings", height=8)
            x = ttk.Scrollbar(tab, orient="horizontal", command=tree.xview)
            y = ttk.Scrollbar(tab, command=tree.yview)
            tree.configure(xscrollcommand=x.set, yscrollcommand=y.set)
            x.pack(side="bottom", fill="x")
            y.pack(side="right", fill="y")
            tree.pack(fill="both", expand=True)
            self.tables[name] = tree

    def template(self):
        path = filedialog.asksaveasfilename(defaultextension=".csv", initialfile="signals_v1.csv")
        if path:
            try:
                write_signals(normalize_signals(EXAMPLE), path)
                self.notice.set("已保存示例，请用自己的指令替换样例行。")
            except (OSError, ValueError) as exc:
                self.notice.set(str(exc))

    def load(self):
        paths = filedialog.askopenfilenames(filetypes=[("标准指令", "*.csv *.xlsx")])
        if not paths:
            return
        try:
            data = normalize_signals(pd.concat([normalize_signals(p) for p in paths], ignore_index=True))
        except Exception as exc:
            self.notice.set(f"导入失败，保留原数据。{exc}")
            return
        self.result = {"指令": data}
        self.refresh()
        self.tabs.select(2)
        self.notice.set(f"已加载 {len(data)} 条指令，{data.日期.min()} 至 {data.日期.max()}。请核对参数后运行。")

    def run(self):
        if "指令" not in self.result:
            self.notice.set("请先导入指令。")
            return
        try:
            options = {k: int(self.inputs[k].get()) if scale == 1 else float(self.inputs[k].get())/scale
                       for k, _, scale in PARAMETERS}
            cfg = Settings(**options, sync=self.sync.get(), fast=self.fast.get())
            root = output_directory(self.directory().strip())
        except (ValueError, OSError) as exc:
            self.notice.set(str(exc))
            return
        for button in self.buttons:
            button.configure(state="disabled")
        self.notice.set("正在读取本地行情…")
        self.result = {"指令": self.result["指令"]}
        self.refresh()
        Thread(target=self.worker, args=(root, cfg, self.end.get().strip()), daemon=True).start()
        self.after(100, self.poll)

    def worker(self, root, cfg, end):
        try:
            result = run_backtest(self.result["指令"], root, cfg, through=end,
                                  progress=lambda d: self.events.put(("day", d)))
        except Exception as exc:
            self.events.put(("error", str(exc)))
        else:
            self.events.put(("result", (root, result)))

    def poll(self):
        while True:
            try:
                kind, value = self.events.get_nowait()
            except Empty:
                self.after(100, self.poll)
                return
            if kind == "day":
                self.notice.set(f"正在撮合 {value}")
                continue
            for button in self.buttons:
                button.configure(state="normal")
            if kind == "error":
                self.notice.set("回测中止，" + value)
            else:
                self.root_path, self.result = value
                self.refresh()
                self.tabs.select(1)
                self.notice.set("回测完成。各表预览前 2,000 行，导出包含全部记录及本次参数。")
            return

    def export(self):
        if "每日" not in self.result:
            self.notice.set("请先完成回测。")
            return
        try:
            folder = export_results(self.result, self.root_path)
            self.notice.set(f"已导出到 {folder}")
            os.startfile(folder)
        except (OSError, ValueError) as exc:
            self.notice.set(str(exc))

    def refresh(self):
        self.summary.set("")
        for key, tree in self.tables.items():
            tree.delete(*tree.get_children())
            data = self.result.get(key, pd.DataFrame())
            tree.configure(columns=list(data.columns))
            for col in data:
                tree.heading(col, text=col)
                tree.column(col, width=max(105, len(col)*18), stretch=False)
            for row in data.head(2000).itertuples(index=False, name=None):
                tree.insert("", "end", values=[display(k, v) for k, v in zip(data.columns, row)])
        if "绩效" in self.result:
            stats = self.result["绩效"].iloc[0]
            self.summary.set("    ".join(f"{k} {display(k, stats[k])}" for k in
                             ("净损益", "实际累计收益率", "额度累计收益率", "实际最大回撤", "额度最大回撤", "周期胜率")))
        self.draw()

    def draw(self, event=None):
        c = self.canvas
        c.delete("all")
        data = self.result.get("每日")
        if data is None or c.winfo_width() < 150 or c.winfo_height() < 100:
            return
        right, bottom = c.winfo_width()-30, c.winfo_height()-34
        lines = [("实际净值", "#1763aa"), ("额度净值", "#bd6323")]
        values = [1.] + [v for k, _ in lines for v in data[k]]
        low, high = min(values), max(values)
        span = high-low or .001
        for i in range(5):
            y = bottom-(bottom-34)*i/4
            c.create_line(92, y, right, y, fill="#d9e3eb")
            c.create_text(86, y, text=f"{low+span*i/4:.6f}", anchor="e")
        for i, (key, color) in enumerate(lines):
            c.create_text(100+i*130, 14, text=key, fill=color, anchor="w")
            coords = [(92+(right-92)*j/len(data), bottom-(v-low)/span*(bottom-34))
                      for j, v in enumerate([1., *data[key]])]
            c.create_line(*coords, fill=color, width=2, dash=(6, 3) if i else ())
        c.create_text(92, bottom+17, text="起点 1", anchor="w")
        c.create_text(right, bottom+17, text=data.日期.iloc[-1], anchor="e")
