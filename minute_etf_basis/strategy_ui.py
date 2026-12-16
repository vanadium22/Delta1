"""Offline adapters shared by the three desktop workspaces."""
from queue import Queue, Empty
from threading import Thread
from tkinter import ttk, filedialog
import tkinter as tk

import pandas as pd

from .app_settings import local_path, output_directory
from .basis import PRODUCTS
from .decision import Policy
from .signals import read_inputs, read_table, write_signals, ratio
from .strategy import Strategy, generate, SNAPSHOT, snapshot, decide_at


def display(key, value):
    if pd.isna(value):
        return "—"
    if key.endswith(("率", "回撤")):
        return f"{value:.3%}"
    if isinstance(value, float):
        return f"{value:,.6f}".rstrip("0").rstrip(".")
    return str(value)


def table(parent):
    box = ttk.Frame(parent)
    box.pack(fill="both", expand=True)
    tree = ttk.Treeview(box, show="headings", height=4)
    x = ttk.Scrollbar(box, orient="horizontal", command=tree.xview)
    y = ttk.Scrollbar(box, command=tree.yview)
    tree.configure(xscrollcommand=x.set, yscrollcommand=y.set)
    x.pack(side="bottom", fill="x")
    y.pack(side="right", fill="y")
    tree.pack(fill="both", expand=True)
    return tree


def show(tree, data):
    tree.delete(*tree.get_children())
    tree.configure(columns=list(data))
    for col in data:
        tree.heading(col, text=col)
        tree.column(col, width=max(115, len(col)*18), stretch=False)
    for row in data.head(2000).itertuples(index=False, name=None):
        tree.insert("", "end", values=[display(k, v) for k, v in zip(data.columns, row)])


def editor(parent, rows):
    fields = {}
    for r, specs in enumerate(rows):
        for i, (key, label, value) in enumerate(specs):
            ttk.Label(parent, text=label).grid(row=r, column=2*i, sticky="w", pady=3)
            choices = isinstance(value, list)
            var = tk.StringVar(value=value[0] if choices else value)
            fields[key] = var
            widget = (ttk.Combobox(parent, values=value, textvariable=var, width=11, state="readonly")
                      if choices else ttk.Entry(parent, textvariable=var, width=11))
            widget.grid(row=r, column=2*i+1, sticky="ew", padx=(4, 14))
            parent.columnconfigure(2*i+1, weight=1)

    return fields


class PolicyForm(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, padding=6)
        self.profiles = {}
        self.product = None
        self.fields = editor(self, [
            (("cash", "底仓额 万元", "10000"), ("shares", "或指定份额", "")),
            (("amount", "单次 万元", "10000"), ("lots", "或固定手数", "")),
            (("fraction", "方向比例 %", "100"), ("reduce", "减仓比例 %", "100")),
            (("open", "开仓算法", ["TWAP", "GPercent"]), ("close", "平仓算法", ["TWAP", "GPercent"])),
            (("op", "开仓参与 %", "10"), ("cp", "平仓参与 %", "10")),
            (("on", "开仓备用分钟", "10"), ("cn", "平仓备用分钟", "10")),
            (("forecast", "TWAP 预计 %", "33"), ("balance", "期货配平参与 %", "30")),
            (("no_open", "禁开提前交易日", "2"), ("force", "强平提前交易日", "1")),
            (("time", "强平首分钟", "14:30"),),
            (("min", "ETF 最低持仓 %", "0"), ("max", "ETF 最高持仓 %", "200")),
        ])
        def duration_labels(*_):
            for key, col, label in (("open", 0, "开仓"), ("close", 2, "平仓")):
                suffix = "备用分钟" if self.fields[key].get() == "TWAP" else "执行分钟"
                self.grid_slaves(row=5, column=col)[0].configure(text=label+suffix)

        for key in ("open", "close"):
            self.fields[key].trace_add("write", duration_labels)
        self.add = tk.BooleanVar(value=True)
        ttk.Checkbutton(self, text="允许同向加仓", variable=self.add).grid(row=8, column=2, columnspan=2)
        ttk.Label(self, wraplength=510, text="买基差＝买 ETF、卖期货（−1），卖基差＝卖 ETF、买期货（1）。"
                  "0–100 只卖，100–200 只买，100–100 禁开。\nTWAP 用历史量估时，历史不足或仅期货才用备用分钟。GPercent 用固定执行分钟。").grid(row=10, column=0, columnspan=4, sticky="w")
        self.batch_hidden = [w for w in self.grid_slaves()
                             if int(w.grid_info()["row"]) in (1, 2)]
        self.batch_hint = ttk.Label(self, wraplength=490)
        self.staged = False

    def batch_mode(self, product=None):
        self.staged = bool(product)
        for w in self.batch_hidden:
            if product:
                w.grid_remove()
            else:
                w.grid()
        if product:
            self.batch_hint.configure(text="加减仓比例在信号导入页设置。指定份额固定为初始底仓，金额用于计算底仓收益率。")
            self.batch_hint.grid(row=1, column=0, columnspan=4, sticky="w")
        else:
            self.batch_hint.grid_remove()

    def switch(self, product):
        if self.product and self.product != product:
            keys = ("cash", "shares", "amount", "lots")
            self.profiles[self.product] = [self.fields[k].get() for k in keys]
            for key, value in zip(keys, self.profiles.get(product, ("10000", "", "10000", ""))):
                self.fields[key].set(value)
        self.product = product

    def values(self):
        v = {k: f.get().strip() for k, f in self.fields.items()}
        if self.staged:
            v.update(amount="", lots="", fraction="100", reduce="100")
        return Policy(initial_cash=float(v["cash"] or 10000)*10000,
                        initial_shares=int(v["shares"]) if v["shares"] else None,
                        order_cash=float(v["amount"] or 10000)*10000, lots=int(v["lots"]) if v["lots"] else None,
                        fraction=ratio(v["fraction"]+"%"), reduce=ratio(v["reduce"]+"%"), add=self.add.get(),
                        forecast_rate=ratio(v["forecast"]+"%"), open_algo=v["open"], close_algo=v["close"],
                        open_rate=ratio(v["op"]+"%"), close_rate=ratio(v["cp"]+"%"),
                        open_minutes=int(v["on"]), close_minutes=int(v["cn"]),
                        no_open_days=int(v["no_open"]), force_days=int(v["force"]),
                        force_time=v["time"], balance_rate=ratio(v["balance"]+"%"),
                        min_ratio=float(v["min"])/100, max_ratio=float(v["max"])/100)


class Panel(ttk.Frame):
    def __init__(self, parent, directory):
        super().__init__(parent, padding=8)
        self.directory = directory
        self.notice = tk.StringVar()
        self.busy = False
        self.buttons = []
        self.bar = ttk.Frame(self)
        self.bar.pack(fill="x")
        ttk.Label(self, textvariable=self.notice, wraplength=730).pack(anchor="w", pady=5)

    def button(self, label, command, style="TButton", bar=None):
        def guarded():
            try:
                command()
            except Exception as exc:
                self.notice.set(f"操作失败 · {exc}")
        widget = ttk.Button(bar or self.bar, text=label, command=guarded, style=style)
        widget.pack(side="left", padx=3)
        self.buttons.append(widget)
        return widget

    def root_path(self):
        return output_directory(self.directory().strip())

    def start(self, task, done):
        queue = Queue()

        def work():
            try:
                result = task(lambda day: queue.put(("progress", day)))
                queue.put(("result", result))
            except Exception as exc:
                queue.put(("error", str(exc)))

        def poll():
            while True:
                try:
                    kind, value = queue.get_nowait()
                except Empty:
                    self.after(100, poll)
                    return
                if kind == "progress":
                    self.notice.set(f"正在处理 · {value}")
                    continue
                self.busy = False
                for button in self.buttons:
                    button.configure(state="normal")
                self.enable()
                if kind == "error":
                    self.notice.set(f"操作中止 · {value}")
                else:
                    done(value)
                return

        self.busy = True
        for button in self.buttons:
            button.configure(state="disabled")
        self.notice.set("正在读取本地行情…")
        Thread(target=work, daemon=True).start()
        self.after(100, poll)

    def enable(self):
        pass

    def load(self):
        paths = filedialog.askopenfilenames(filetypes=[("信号文件", "*.csv *.xlsx")])
        if paths:
            self.receive(*read_inputs(paths))

    def save(self, name, data):
        if data.empty and name != "持仓模板":
            raise ValueError("暂无可导出的记录")
        target = filedialog.asksaveasfilename(initialfile=name+".csv", defaultextension=".csv")
        if target:
            path = local_path(target)
            if path.suffix.lower() != ".csv":
                raise ValueError("请选择 CSV 文件")
            output_directory(path.parent)
            if name == "指令":
                write_signals(data, path)
            else:
                data.to_csv(path, index=False, encoding="utf-8-sig")
            self.notice.set(f"已保存 {path}")


class InitialPanel(Panel):
    def __init__(self, parent, directory, trade, backtest):
        super().__init__(parent, directory)
        self.data = pd.DataFrame()
        self.button("生成初步信号", self.run, "Primary.TButton")
        self.button("发送到交易信号", lambda: trade.receive("初步信号", self.data))
        self.button("发送到回测", lambda: backtest.receive("初步信号", self.data))
        self.button("导出初步信号", lambda: self.save("初步信号", self.data))
        self.button("导出分位", lambda: self.save("分位", self.lines))
        self.enable()
        self.notice.set("连续 00 分位策略 · 日期格式 YYYY-MM-DD，请提前准备历史窗口行情。")
        form = ttk.Frame(self)
        form.pack(fill="x")
        pairs = [key+"00 / "+value[1][:6] for key, value in PRODUCTS.items()]
        self.fields = editor(form, [
            (("pair", "组合", pairs), ("spot", "年化口径", ["指数", "ETF 折算"]), ("window", "窗口（日）", "60")),
            (("first", "起始日", ""), ("last", "结束日", ""), ("entry", "开仓分位", "15")),
            (("exit", "平仓分位", "80"),),
        ])
        self.revision = 0
        for field in self.fields.values():
            field.trace_add("write", self.invalidate)
        tabs = ttk.Notebook(self)
        tabs.pack(fill="both", expand=True, pady=5)
        self.views = []
        for title in ("触发分钟", "历史分位"):
            page = ttk.Frame(tabs)
            tabs.add(page, text=title)
            self.views.append(table(page))

    def invalidate(self, *_):
        self.revision += 1
        if not self.data.empty:
            self.data = pd.DataFrame()
            for view in self.views:
                show(view, self.data)
            self.enable()
            self.notice.set("参数已更改，请重新生成初步信号。")

    def enable(self):
        for b in self.buttons[1:]:
            b.configure(state="disabled" if self.data.empty else "normal")

    def run(self):
        v = {k: f.get().strip() for k, f in self.fields.items()}
        strategy = Strategy(v["pair"][:2], "index" if v["spot"] == "指数" else "etf",
                            int(v["window"]), float(v["entry"]), float(v["exit"]))
        root = self.root_path()
        self.data = pd.DataFrame()
        for view in self.views:
            show(view, self.data)
        revision = self.revision

        def ready(result):
            if revision == self.revision:
                self.ready(result)
            else:
                self.notice.set("参数已更改，请重新生成初步信号。")

        self.start(lambda _: generate(root, v["first"], v["last"], strategy), ready)

    def ready(self, result):
        self.data, self.lines = result
        events = self.data.dropna(subset=["信号"])
        show(self.views[0], events)
        show(self.views[1], self.lines)
        warning = "历史不足，未计算阈值。" if self.lines.样本数.eq(0).all() else ""
        self.notice.set(f"{self.data.期货.iloc[0]} · {len(events)} 次触发，预览前 2,000 行。"
                        f"发送和导出含全部 {len(self.data)} 分钟。{warning}")
        self.enable()


class TradePanel(Panel):
    def __init__(self, parent, directory, backtest):
        super().__init__(parent, directory)
        self.data = self.orders = pd.DataFrame()
        self.revision = 0
        self.button("导入初步信号", self.load)
        self.button("生成交易信号", self.run, "Primary.TButton")
        self.button("发送到回测", lambda: backtest.receive("指令", self.orders))
        self.button("导出指令 v1", lambda: self.save("指令", self.orders))
        self.notice.set("选择一个决策分钟，填写当时已确认的持仓。多日动态决策请直接发送初步信号到回测。")
        tabs = ttk.Notebook(self)
        tabs.pack(fill="both", expand=True)
        self.tabs = tabs
        page = ttk.Frame(tabs, padding=6)
        self.policy = PolicyForm(tabs)
        for widget in self.policy.grid_slaves(row=0):
            widget.grid_remove()
        tabs.add(page, text="决策时点与持仓")
        tabs.add(self.policy, text="交易参数")
        bar = ttk.Frame(page)
        bar.pack(fill="x")
        self.day = ttk.Combobox(bar, state="readonly", width=12)
        self.minute = ttk.Combobox(bar, state="readonly", width=8)
        self.event = tk.StringVar()
        for w in (self.day, self.minute, ttk.Label(bar, textvariable=self.event)):
            w.pack(side="left", padx=4)
        self.day.bind("<<ComboboxSelected>>", self.select_day)
        self.minute.bind("<<ComboboxSelected>>", self.select_minute)
        self.button("导入持仓", self.load_snapshot, bar=bar)
        self.button("持仓模板", lambda: self.save("持仓模板", pd.DataFrame(columns=SNAPSHOT)), bar=bar)
        form = ttk.Frame(page)
        form.pack(fill="x", pady=5)
        self.fields = editor(form, [
            (("实际合约", "实际合约", ""), ("ETF底仓", "ETF 底仓（份）", ""), ("ETF实仓", "ETF 实仓（份）", "")),
            (("期货手数", "期货净手数", ""), ("日内方向", "ETF 日内方向", ["0", "1", "-1"]), ("在途", "有在途单", ["0", "1"])),
        ])
        ttk.Label(page, text="期货多正空负。ETF 日内方向 1 买、−1 卖、0 未交易。在途 1 有、0 无。").pack(anchor="w")
        for var in [*self.fields.values(), *self.policy.fields.values(), self.policy.add]:
            var.trace_add("write", self.invalidate)
        self.view = table(page)
        self.enable()

    def enable(self):
        for b in (self.buttons[1], self.buttons[4]):
            b.configure(state="disabled" if self.data.empty else "normal")
        for b in self.buttons[2:4]:
            b.configure(state="disabled" if self.orders.empty else "normal")

    def invalidate(self, *_):
        self.revision += 1
        if not self.orders.empty:
            self.orders = pd.DataFrame()
            show(self.view, self.orders)
            self.notice.set("输入已更改，请重新生成交易信号。")
        if not self.busy:
            self.enable()

    def receive(self, kind, data):
        if self.busy or kind != "初步信号":
            raise ValueError("请在空闲时导入五列初步信号")
        self.data = data
        self.policy.switch(data.期货.iloc[0][:2])
        self.day.configure(values=list(data.日期.unique()))
        events = data.dropna(subset=["信号"])
        self.day.set((events if len(events) else data).日期.iloc[0])
        self.select_day()
        self.tabs.select(0)
        self.master.select(self)
        self.notice.set("已载入初步信号，请核对决策时点并填写对应的持仓快照。")

    def select_day(self, event=None):
        self.rows = self.data.loc[self.data.日期.eq(self.day.get())].set_index("时间", drop=False)
        self.minute.configure(values=list(self.rows.index))
        events = self.rows.dropna(subset=["信号"])
        self.minute.set((events if len(events) else self.rows).index[0])
        self.select_minute()

    def select_minute(self, event=None):
        row = self.rows.loc[self.minute.get()]
        self.notice.set("请填写所选分钟的持仓快照。切换时点会清空原快照。")
        self.event.set(f"{row.期货} / {row.ETF} · 信号 {display('信号', row.信号)}")
        for k, var in self.fields.items():
            var.set("0" if k in ("日内方向", "在途") else "")
        self.invalidate()

    def load_snapshot(self):
        path = filedialog.askopenfilename(filetypes=[("持仓快照", "*.csv *.xlsx")])
        if path:
            data = read_table(path)
            snapshot(data)
            for k, v in data.iloc[0].items():
                self.fields[k].set(str(v))
            self.notice.set("快照已载入，请确认与所选分钟一致。")

    def run(self):
        self.invalidate()
        frame = pd.DataFrame([{k: v.get() for k, v in self.fields.items()}])
        contract, pos = snapshot(frame)
        row = self.rows.loc[self.minute.get()]
        root, policy, revision = self.root_path(), self.policy.values(), self.revision

        def ready(decision):
            if revision != self.revision:
                self.notice.set("输入已更改，请重新生成。")
                return
            self.orders = decision.orders()
            show(self.view, self.orders)
            self.enable()
            self.notice.set(f"{row.日期} {row.时间} · {decision.reason} · {len(self.orders)} 条指令。"
                            "直接回测从空仓开始，不带入持仓快照。")

        self.start(lambda _: decide_at(root, row, policy, contract, pos), ready)
