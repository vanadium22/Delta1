"""Offline adapters shared by the three desktop workspaces."""
from queue import Queue, Empty
import json
from threading import Thread
from tkinter import ttk, filedialog
import tkinter as tk

import pandas as pd

from .app_settings import local_path, output_directory
from .basis import PRODUCTS
from .decision import Policy
from .diagnostics import log
from .research import coverage, interval
from .execution import Settings
from dataclasses import replace
from .plugins.forms import OPTIONS, PluginForm, advanced, policy_args
from .plugins.runner import generate_plugin, metadata
from .strategy_runner import available
from .trading.portfolio import Inventory
from .trading.simulate import point
from .signals import read_inputs, read_table, write_signals, ratio
from .strategy import TRIGGERS, Strategy, generate, SNAPSHOT, snapshot, decide_at


RESEARCH_START, RESEARCH_END = "2023-01-01", "2026-12-01"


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


class SimulationMenu:
    labels = ("零手续费", "零滑点", "无限流动性", "保证成交", "即时成交", "忽略交易机会窗口")

    def __init__(self, master=None):
        self.flags = [tk.BooleanVar(master, value=label=="零滑点") for label in self.labels]
        self.full = tk.BooleanVar(master, value=True)
        self.title = tk.StringVar(master, value="模拟条件 · 零滑点 ▾")

    def mount(self, bar, invalidate):
        button = ttk.Menubutton(bar, textvariable=self.title)
        menu = tk.Menu(button, tearoff=False)
        button.configure(menu=menu)
        button.pack(side="left", padx=4)
        menu.add_command(label="一键理想化", command=self.toggle)
        menu.add_separator()
        for label, flag in zip(self.labels, self.flags):
            menu.add_checkbutton(label=label, variable=flag)
        full = ttk.Checkbutton(bar, text="满仓交易", variable=self.full)
        full.pack(side="left")
        def changed(*_):
            n = sum(v.get() for v in self.flags)
            if n == 1:
                label = next(k for k,v in zip(self.labels,self.flags) if v.get())
                self.title.set(f"模拟条件 · {label} ▾")
            else:
                self.title.set(f"模拟条件 {n}/{len(self.flags)} ▾" if n else "模拟条件 ▾")
            invalidate()
        for flag in [*self.flags, self.full]:
            flag.trace_add("write", changed)
        return [button, full]

    def toggle(self):
        enable = not all(v.get() for v in self.flags)
        if enable:
            self.previous = [v.get() for v in self.flags]
        for i,flag in enumerate(self.flags):
            flag.set(True if enable else getattr(self, "previous", [False]*len(self.flags))[i])

    def policy(self, policy):
        return replace(policy, ignore_opportunity=self.flags[-1].get())

    def settings(self, cfg):
        free, slip, volume, fill, instant = [flag.get() for flag in self.flags[:5]]
        if free:
            cfg = replace(cfg, etf_fee=0., open_fee=0., close_fee=0., today_fee=0.)
        if slip:
            cfg = replace(cfg, etf_slip=0., future_slip=0.)
        return replace(cfg, unlimited=volume, guaranteed=fill, instant=instant,
                       full_position=self.full.get(), fast=cfg.fast and not instant)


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
            (("forecast", "TWAP 参与 %", "33"), ("balance", "期货配平参与 %", "30")),
            (("no_open", "禁开提前交易日", "2"), ("force", "强平提前交易日", "1")),
            (("time", "强平首分钟", "14:30"),),
            (("min", "ETF 最低持仓 %", "0"), ("max", "ETF 最高持仓 %", "200")),
            (("opportunity", "交易机会窗口 分钟", "10"), ("history_days", "同期历史 交易日", "30")),
        ])
        def duration_labels(*_):
            for key, col, label in (("open", 0, "开仓"), ("close", 2, "平仓")):
                suffix = "备用分钟" if self.fields[key].get() == "TWAP" else "执行分钟"
                self.grid_slaves(row=5, column=col)[0].configure(text=label+suffix)

        for key in ("open", "close"):
            self.fields[key].trace_add("write", duration_labels)
        self.add = tk.BooleanVar(value=True)
        for key, value in OPTIONS.items():
            self.fields[key] = tk.StringVar(value=value[0] if isinstance(value, list) else value)
        ttk.Button(self, text="多合约、频率与方案", command=lambda: advanced(self)).grid(row=12, columnspan=4)
        ttk.Checkbutton(self, text="允许同向加仓", variable=self.add).grid(row=8, column=2, columnspan=2)
        ttk.Label(self, wraplength=510, text="买基差＝买 ETF、卖期货（−1），卖基差＝卖 ETF、买期货（1）。"
                  "0–100 只卖，100–200 只买，100–100 禁开。\n同期均量 × 参与率限制每窗委托，满仓也分批。历史不足暂停下单。").grid(row=11, column=0, columnspan=4, sticky="w")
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
        return Policy(**policy_args(self.fields), initial_cash=float(v["cash"] or 10000)*10000,
                        initial_shares=int(v["shares"]) if v["shares"] else None,
                        order_cash=float(v["amount"] or 10000)*10000, lots=int(v["lots"]) if v["lots"] else None,
                        fraction=ratio(v["fraction"]+"%"), reduce=ratio(v["reduce"]+"%"), add=self.add.get(),
                        opportunity_minutes=int(v["opportunity"]), volume_days=int(v["history_days"]),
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
                log(type(self).__name__, label, error=exc)
                self.notice.set(f"操作失败 · {exc}")
        widget = ttk.Button(bar or self.bar, text=label, command=guarded, style=style)
        widget.pack(side="left", padx=3)
        self.buttons.append(widget)
        return widget

    def root_path(self):
        return output_directory(self.directory().strip())

    def coverage(self, product):
        root = self.root_path()
        self.start(lambda _: coverage(root, product), self.notice.set)

    def start(self, task, done):
        queue = Queue()

        def work():
            try:
                log(type(self).__name__, "任务启动")
                result = task(lambda day: queue.put(("progress", day)))
                log(type(self).__name__, "任务完成")
                queue.put(("result", result))
            except Exception as exc:
                log(type(self).__name__, "操作中止", error=exc)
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
        self.notice.set("日期留空使用全部本地行情，默认卖ETF买期货。新版脚本可自行指定合约。")
        controls = ttk.Frame(self)
        controls.pack(fill="x")
        self.picker = ttk.Combobox(controls, state="readonly", width=25)
        self.picker.set("原有 00 分位策略")
        self.picker.configure(postcommand=self.refresh)
        self.picker.pack(side="left")
        self.picker.bind("<<ComboboxSelected>>", self.choose)
        self.button("导入初步信号", self.load, bar=controls)
        self.button("查看行情范围", lambda: self.coverage(self.fields["pair"].get()[:2]), bar=controls)
        form = ttk.Frame(self)
        form.pack(fill="x")
        pairs = [key+" / "+value[1][:6] for key, value in PRODUCTS.items()]
        self.plugin = PluginForm(self, self.invalidate)
        self.plugin.pack(fill="x")
        self.form = form
        self.fields = editor(form, [
            (("pair", "组合", pairs), ("spot", "年化口径", ["指数", "ETF 折算"]), ("window", "窗口（日）", "60")),
            (("first", "起始日", RESEARCH_START), ("last", "结束日", RESEARCH_END), ("entry", "开仓分位", "15")),
            (("exit", "平仓分位", "80"), ("trigger","触发模式",list(TRIGGERS))),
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

        self.chart = tk.Canvas(tabs, background="white")
        tabs.add(self.chart, text="指标与信号")
        self.chart.bind("<Configure>", self.draw)

    def refresh(self):
        names = ["原有 00 分位策略"]
        for name in available():
            try:
                if metadata(name):
                    names.append(name)
            except (ValueError, SyntaxError) as exc:
                self.notice.set(f"{name} · {exc}")
        self.picker.configure(values=names)

    def choose(self, *_):
        self.invalidate()
        self.plugin.select(None if self.picker.get() == "原有 00 分位策略" else self.picker.get())
        for w in self.form.winfo_children():
            info = w.grid_info()
            if not info:
                w.grid()
                info = w.grid_info()
            if self.plugin.name and (int(info["row"]), int(info["column"])//2) not in ((0, 0), (1, 0), (1, 1)):
                w.grid_remove()

    def receive(self, kind, data):
        if kind != "初步信号":
            raise ValueError("请导入初步信号")
        self.ready((data, data))

    def draw(self, *_):
        c = self.chart
        c.delete("all")
        if self.data.empty:
            return
        series = pd.to_numeric(self.data.get("指标", self.data.信号), errors="coerce").reset_index(drop=True)
        lo, hi = series.min(), series.max()
        last = None
        step = max(1, len(series)//max(1, c.winfo_width()*2))
        for i, val in series.iloc[::step].items():
            if pd.isna(val):
                last = None
                continue
            x = 15+(c.winfo_width()-30)*i/max(1, len(series)-1)
            y = 15+(c.winfo_height()-30)*(hi-val)/(hi-lo or 1)
            if last:
                c.create_line(*last, x, y, fill="#29718e")
            last = x, y
            flag = self.data.信号.iloc[i]
            if pd.notna(flag):
                c.create_oval(x-3, y-3, x+3, y+3, fill={1:"#bd452f", -1:"#168256", 0:"#7050a4"}[flag])

    def invalidate(self, *_):
        self.revision += 1
        if not self.data.empty:
            self.data = pd.DataFrame()
            self.chart.delete("all")
            for view in self.views:
                show(view, self.data)
            self.enable()
            self.notice.set("参数已更改，请重新生成初步信号。")

    def enable(self):
        for b in self.buttons[1:5]:
            b.configure(state="disabled" if self.data.empty else "normal")

    def run(self):
        v = {k: f.get().strip() for k, f in self.fields.items()}
        strategy = (Strategy(v["pair"][:2]) if self.plugin.name else
                    Strategy(v["pair"][:2], "index" if v["spot"] == "指数" else "etf",
                             int(v["window"]), float(v["entry"]), float(v["exit"]), v["trigger"]))
        root = self.root_path()
        self.data = pd.DataFrame()
        self.chart.delete("all")
        for view in self.views:
            show(view, self.data)
        revision = self.revision

        def ready(result):
            if revision == self.revision:
                self.ready(result)
            else:
                self.notice.set("参数已更改，请重新生成初步信号。")

        name, params = self.plugin.name, self.plugin.values()
        def task(_):
            v["first"], v["last"] = interval(root, strategy.product, v["first"], v["last"])
            if not name:
                return generate(root, v["first"], v["last"], strategy)
            frame = generate_plugin(root, name, strategy.product, v["first"], v["last"], params)
            return frame, frame
        self.start(task, ready)

    def ready(self, result):
        self.data, self.lines = result
        events = self.data.dropna(subset=["信号"])
        show(self.views[0], events)
        show(self.views[1], self.lines)
        self.draw()
        warning = "历史不足，未计算阈值。" if "样本数" in self.lines and self.lines.样本数.eq(0).all() else ""
        if self.data.attrs.get("预热缺少"):
            warning = f"预热少 {self.data.attrs['预热缺少']} 个交易日，开始阶段可能无信号。"
        counts = events.信号.value_counts()
        adjustment = self.data.attrs.get("日期调整", "")
        period = f"实际 {self.data.日期.min()} 至 {self.data.日期.max()}"
        if adjustment:
            period += f"（{adjustment}）"
        self.notice.set(f"{period}，买基差 {counts.get(-1, 0)} 行，卖基差 {counts.get(1, 0)} 行，减平 {counts.get(0, 0)} 行。"
                        f"预览前 2,000 行，导出共 {len(self.data)} 行。{warning}")
        self.enable()


class TradePanel(Panel):
    def __init__(self, parent, directory, backtest):
        super().__init__(parent, directory)
        self.data = self.orders = pd.DataFrame()
        self.revision = 0
        self.simulation = backtest.simulation
        self.button("导入初步信号", self.load)
        self.button("生成交易信号", self.run, "Primary.TButton")
        self.button("发送到回测", lambda: backtest.receive("指令", self.orders))
        self.button("导出指令 v1", lambda: self.save("指令", self.orders))
        self.simulation.mount(self.bar, self.invalidate)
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
        data = self.data.loc[self.data.日期.eq(self.day.get())]
        if self.data.attrs.get("触发模式") in ("成交确认","持续条件") and "条件" in data:
            data = data.assign(信号=data.条件)
            if "条件仓位" in data:
                data = data.assign(目标仓位=data.条件仓位)
        if "分位配置" in data.attrs and data.attrs["分位配置"]["trigger"] != "原始穿越":
            from .strategy import attach_conditions
            from .research import read_minutes
            from .liquidity import history_start
            from datetime import date
            config = Strategy(**data.attrs["分位配置"])
            day = self.day.get()
            front = read_minutes(self.root_path(),config.product,history_start(date.fromisoformat(day),config.window),day,"00")
            enriched = attach_conditions(data,front,config)
            data = data.assign(信号=enriched.条件.to_numpy())
        self.rows = data.set_index("时间", drop=False)
        self.minute.configure(values=list(self.rows.index.unique()))
        events = self.rows.dropna(subset=["信号"])
        self.minute.set((events if len(events) else self.rows).index[0])
        self.select_minute()

    def select_minute(self, event=None):
        self.multi_snapshot = None
        row = self.rows.loc[[self.minute.get()]].iloc[0]
        self.notice.set("请填写所选分钟的持仓快照。切换时点会清空原快照。")
        self.event.set(f"{row.期货} / {row.ETF} · 信号 {display('信号', row.信号)}")
        for k, var in self.fields.items():
            var.set("0" if k in ("日内方向", "在途") else "")
        self.invalidate()

    def load_snapshot(self):
        path = filedialog.askopenfilename(filetypes=[("持仓快照", "*.csv *.xlsx")])
        if path:
            data = read_table(path)
            for _, part in data.groupby(data.index):
                snapshot(part[SNAPSHOT])
            for k, v in data[SNAPSHOT].iloc[0].items():
                self.fields[k].set(str(v))
            self.multi_snapshot = data if len(data) > 1 or len(data.columns) > len(SNAPSHOT) else None
            self.notice.set("快照已载入，请确认与所选分钟一致。")

    def run(self):
        self.invalidate()
        frame = pd.DataFrame([{k: v.get() for k, v in self.fields.items()}])
        contract, pos = snapshot(frame)
        rows = self.rows.loc[[self.minute.get()]]
        row = rows.iloc[0]
        root, policy, revision = self.root_path(), self.simulation.policy(self.policy.values()), self.revision

        def ready(decision):
            if revision != self.revision:
                self.notice.set("输入已更改，请重新生成。")
                return
            self.orders = decision.orders()
            show(self.view, self.orders)
            self.enable()
            self.notice.set(f"{row.日期} {row.时间} · {decision.reason} · {len(self.orders)} 条指令。"
                            "直接回测从空仓开始，不带入持仓快照。")

        cfg = self.simulation.settings(Settings())
        if cfg.full_position:
            policy = replace(policy, fraction=1., reduce=1., batch_by_base=True, lots=None)
        if (self.multi_snapshot is not None or len(rows.columns) > 5 or not rows.期货.str.endswith("00").all()
                or any(getattr(policy, k) != getattr(Policy(), k) for k in policy_args(self.policy.fields))):
            data = self.multi_snapshot if self.multi_snapshot is not None else frame
            if self.multi_snapshot is not None and any(str(data.iloc[0][k]) != frame.iloc[0][k] for k in SNAPSHOT):
                raise ValueError("多行快照已修改，请更新文件后重新导入，以保持各行一致")
            positions = [snapshot(data.loc[[i], SNAPSHOT]) for i in data.index]
            lots = {c: v.futures for c, v in positions}
            if len(lots) != len(data) or any((v.base, v.shares, v.traded) != (pos.base, pos.shares, pos.traded)
                                           for _, v in positions):
                raise ValueError("请核对重复合约及共享 ETF 快照")
            info = data.iloc[0]
            working = json.loads(info.get("委托明细", "") or "[]")
            completed = json.loads(info.get("档位已成交份额", "") or "{}")
            prior = (dict(zip(data.实际合约, data.昨仓手数.astype(int))) if "昨仓手数" in data else None)
            inv = Inventory(pos.base, pos.shares, lots, pos.traded,
                            int(data.可用份额.iloc[0]) if "可用份额" in data else None,
                            any(v.pending for _, v in positions) and not working,
                            prior_lots=prior, progress=completed, working=tuple(working))
            self.start(lambda _: point(root, rows, policy, inv, cfg), ready)
        else:
            self.start(lambda _: decide_at(root, row, policy, contract, pos, cfg.instant), ready)
