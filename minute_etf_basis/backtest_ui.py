"""Two offline replay paths with grouped results."""
import os
from dataclasses import replace
import tkinter as tk
from tkinter import ttk, filedialog

import pandas as pd

from . import dividends, trade_review
from .backtest import Settings, export_results, run_backtest
from .basis import PRODUCTS
from .strategy import TRIGGERS, BatchStrategy, Strategy, run_intents
from .strategy_runner import BATCH, available, run_saved
from .strategy_ui import RESEARCH_START, RESEARCH_END, SimulationMenu, interval, Panel, PolicyForm, display, show, table
from .plugins.forms import PluginForm, toolbar
from .plugins.runner import generate_plugin, metadata
from .signals import EXAMPLE, normalize_signals, write_signals, ratio


PARAMETERS = [
    ("quota", "底仓金额（万元）", .0001), ("share_unit", "ETF 拆单单位（份）", 1),
    ("etf_limit", "TWAP 分钟上限（%）", 100), ("fast_rate", "快速补单（%）", 100),
    ("etf_fee", "ETF 费（万分之）", 10000), ("open_fee", "开仓费（万分之）", 10000),
    ("close_fee", "平昨费（万分之）", 10000), ("today_fee", "平今费（万分之）", 10000),
    ("etf_slip", "ETF 滑点（万分之）", 10000), ("future_slip", "期货滑点（万分之）", 10000),
    ("etf_tax", "ETF 卖出税（万分之）", 10000), ("future_tax", "期货卖出税（万分之）", 10000),
]


GROUPS = {
    "回测设置": {"输入": "信号导入", "参数": "回测参数", "费用": "成交与费用"},
    "收益分析": {"绩效": "绩效总览", "净值": "净值曲线", "每日": "每日收益", "分红": "分红明细", "周期": "周期统计", "组合": "组合表现"},
    "交易明细": {"基差图": "开平与收益", "机会窗口": "机会窗口", "开平基差": "开平仓配对", "指令": "交易指令", "订单": "委托订单", "成交": "实际成交"},
    "持仓分析": {"持仓": "持仓明细", "资金": "资金占用", "敞口": "净敞口"},
    "决策追溯": {"策略判断": "逐分钟判断", "初步信号": "初步信号", "决策": "决策记录", "分位": "每日分位线", "分位复核": "分钟分位复核"},
}


class BacktestPanel(Panel):
    def __init__(self, parent, directory):
        super().__init__(parent, directory)
        self.result, self.inputs = {}, {}
        self.kind, self.data = None, pd.DataFrame()
        self.sync, self.fast = tk.BooleanVar(value=Settings().sync), tk.BooleanVar()
        self.twap_at_close = tk.BooleanVar(value=False)
        self.roll_mode = tk.StringVar(value="独立")
        self.end = tk.StringVar()
        ttk.Style(self).configure("Run.Primary.TButton", padding=(17, 11),
                                  font=("Microsoft YaHei UI", 12, "bold"))
        self.button("导入信号", self.load)
        self.direct = self.button("直接回测", self.run)
        self.joint = self.button("生成交易信号并回测", self.run, "Run.Primary.TButton")
        self.export_button = self.button("导出结果", self.export)
        self.simulation = SimulationMenu()
        self.sim_controls = self.simulation.mount(self.bar, self.invalidate)
        self.notice.set("选择本地策略自动生成或复用初步信号，也可导入五列初步信号或九列 v1 指令。")
        side = ttk.Frame(self)
        side.pack(side="left", fill="y", padx=(0, 10))
        home = ttk.Button(side, text="返回回测设置", command=self.return_to_settings)
        home.pack(fill="x", pady=(0,5))
        self.buttons.append(home)
        self.nav = ttk.Treeview(side, show="tree", selectmode="browse", height=8)
        self.nav.column("#0", width=154, stretch=False)
        scroll = ttk.Scrollbar(side, command=self.nav.yview)
        self.nav.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.nav.pack(fill="both", expand=True)
        self.nav.bind("<<TreeviewSelect>>", self.select)
        self.nav.bind("<Button-1>", self.toggle_group)
        self.title = tk.StringVar()
        ttk.Label(self, textvariable=self.title, style="Heading.TLabel").pack(anchor="w", pady=4)
        self.body = ttk.Frame(self)
        self.body.pack(fill="both", expand=True)
        self.pages = {key: ttk.Frame(self.body) for key in ("输入", "参数", "费用", "净值", "绩效")}
        self.pages["基差图"] = trade_review.Review(self.body)
        self.context = tk.StringVar(value="支持多选同格式 CSV / XLSX。先核对输入，再设置参数。")
        page = self.pages["输入"]
        self.build_picker(page)
        row = ttk.Frame(page)
        row.pack(fill="x")
        self.button("保存指令模板", self.template, bar=row)
        ttk.Label(row, textvariable=self.context, wraplength=410).pack(side="left", padx=6)
        self.preview = table(page)
        self.settings()
        for var in [*self.policy.fields.values(), self.policy.add, *self.inputs.values(),
                    self.sync, self.fast, self.twap_at_close, self.end, self.roll_mode]:
            var.trace_add("write", self.invalidate)
        self.summary = tk.StringVar()
        plot = self.pages["净值"]
        for page in (plot, self.pages["绩效"]):
            ttk.Label(page, textvariable=self.summary, wraplength=540).pack(anchor="w", pady=6)
        switch = ttk.Frame(plot)
        switch.pack(fill="x")
        self.button("查看开平与收益",lambda:self.nav.selection_set("基差图"),bar=switch)
        for title,key in (("收益曲线","净值"),("开平仓配对","开平基差")):
            self.button(title,lambda k=key:self.nav.selection_set(k),bar=self.pages["基差图"].bar)
        self.canvas = tk.Canvas(plot, background="white", height=320, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self.draw)
        self.stats_view = table(self.pages["绩效"])
        self.grid_page = ttk.Frame(self.body)
        self.trace_bar = ttk.Frame(self.grid_page)
        ttk.Label(self.trace_bar,text="日期或分钟").pack(side="left")
        self.trace_filter = tk.StringVar()
        search = ttk.Entry(self.trace_bar,textvariable=self.trace_filter,width=20)
        search.pack(side="left",padx=6)
        search.bind("<Return>",self.select)
        ttk.Button(self.trace_bar,text="筛选",command=self.select).pack(side="left")
        ttk.Label(self.trace_bar,text="  例  2026-11-16 11:01").pack(side="left")
        self.grid_view = table(self.grid_page)
        self.picker.set("01_指数低分位开多")
        self.choose()
        self.navigation()
        self.enable()

    def invalidate(self, *_):
        if self.result:
            self.result = {}
            self.summary.set("")
            self.canvas.delete("all")
            self.navigation()
            self.enable()
            self.notice.set("参数已更改，请重新运行。")

    def build_picker(self, parent):
        box = ttk.Frame(parent)
        box.pack(fill="x", pady=(0, 6))
        ttk.Label(box, text="策略代码").pack(side="left")
        self.picker = ttk.Combobox(box, width=24, state="readonly")
        self.picker.configure(postcommand=lambda: self.picker.configure(values=available()))
        self.picker.pack(side="left", padx=6)
        self.picker.bind("<<ComboboxSelected>>", self.choose)
        self.button("查看行情范围", lambda: self.coverage(self.config_vars["product"].get()), bar=box)
        self.config_box = ttk.Frame(parent)
        self.config_anchor = box
        self.config_vars = {}
        self.controls = [self.picker]
        self.labels = {}
        for i, (key, label, default) in enumerate((
                ("product", "组合", "IF"), ("first", "起始日", RESEARCH_START), ("last", "结束日", RESEARCH_END),
                ("window", "窗口（日）", "60"), ("entry", "低分位", "15"), ("exit", "高分位", "80"))):
            r, c = divmod(i, 3)
            var = self.config_vars[key] = tk.StringVar(value=default)
            self.labels[key] = ttk.Label(self.config_box, text=label)
            self.labels[key].grid(row=r, column=2*c, sticky="w")
            field = (ttk.Combobox(self.config_box, width=8, textvariable=var, values=list(PRODUCTS),
                                  state="readonly") if key == "product"
                     else ttk.Entry(self.config_box, width=11, textvariable=var))
            field.grid(row=r, column=2*c+1, padx=(3, 8), pady=2)
            self.controls.append(field)
            var.trace_add("write", self.changed)
        self.trigger = self.config_vars["trigger"] = tk.StringVar(value=TRIGGERS[0])
        self.trigger.trace_add("write",self.changed)
        self.mode_box = ttk.Combobox(self.config_box, textvariable=self.trigger, values=TRIGGERS, state="readonly",width=12)
        self.controls.append(self.mode_box)
        self.extra = ttk.Frame(self.config_box)
        self.plugin = PluginForm(self.config_box, self.changed)
        self.batch_vars = {}
        for i, (key, title, default) in enumerate((
                ("sell_entry", "卖开分位", "85"), ("sell_exit", "卖平分位", "20"),
                ("start", "开仓起始", "09:32"), ("end", "开仓截止", "15:00"),
                ("add", "每次开/加仓占底仓 %", "25"), ("cut", "每次平仓占余仓 %", "50"))):
            r, c = divmod(i, 2)
            var = self.batch_vars[key] = tk.StringVar(value=default)
            ttk.Label(self.extra, text=title).grid(row=r, column=2*c, sticky="w")
            field = ttk.Entry(self.extra, textvariable=var, width=10)
            field.grid(row=r, column=2*c+1, padx=(4,12), pady=2)
            self.controls.append(field)
            var.trace_add("write", self.changed)
        ttk.Label(self.extra, text="按指数减期货的年化分位。开仓时段含两端，平仓不限时段。").grid(
            row=3, column=0, columnspan=4, sticky="w")

    def choose(self, event=None):
        self.config_box.pack(after=self.config_anchor, fill="x")
        self.plugin.select(self.picker.get())
        self.plugin.grid(row=3, columnspan=6, sticky="w")
        for w in self.controls[4:7]+[self.labels[k] for k in ("window", "entry", "exit")]:
            if self.plugin.fields:
                w.grid_remove()
            else:
                w.grid()
        if self.picker.get() in ("01_指数低分位开多","02_ETF低分位开多","03_指数高分位开空"):
            self.mode_box.grid(row=2,column=0,columnspan=2,sticky="w")
        else:
            self.mode_box.grid_remove()
        staged = self.picker.get() in BATCH
        self.policy.batch_mode(staged)
        self.labels["entry"].configure(text="买开分位" if staged else "低分位")
        self.labels["exit"].configure(text="买平分位" if staged else "高分位")
        if staged:
            self.extra.grid(row=2, column=0, columnspan=6, sticky="w")
        else:
            self.extra.grid_remove()
        self.end.set("")
        self.changed()

    def changed(self, *_):
        if not self.picker.get():
            return
        refresh = self.kind != "初步信号" or not self.data.empty or bool(self.result)
        self.kind, self.data = "初步信号", pd.DataFrame()
        self.policy.switch(self.config_vars["product"].get())
        self.context.set(self.picker.get() + " · " + self.config_vars["product"].get())
        self.notice.set("日期留空使用全部本地行情，可填 YYYY-MM-DD，核对回测参数后点击「生成交易信号并回测」。")
        self.result = {}
        show(self.preview, self.data)
        if refresh:
            self.navigation()
        self.enable()

    def settings(self):
        params = self.pages["参数"]
        row = ttk.Frame(params)
        row.pack(fill="x")
        ttk.Label(row, text="估值至（选填 YYYY-MM-DD）").pack(side="left")
        ttk.Entry(row, width=12, textvariable=self.end).pack(side="left")
        self.policy = PolicyForm(params)
        def groups():
            items = {"交易": dict(self.policy.fields, add=self.policy.add),
                     "费用": dict(self.inputs, sync=self.sync, fast=self.fast, twap_at_close=self.twap_at_close)}
            if self.picker.get() and self.plugin.fields:
                items["策略/"+self.picker.get()] = self.plugin.fields
            return items
        toolbar(row, groups)
        self.direct_fields = ttk.Frame(params)
        ttk.Label(self.direct_fields, text="回放换月方式").grid(row=1, column=0)
        ttk.Combobox(self.direct_fields, textvariable=self.roll_mode, state="readonly",
                     values=["独立", "同步", "先平后开", "先开后平"]).grid(row=1, column=1)
        defaults = Settings()
        for i, (key, label, scale) in enumerate(PARAMETERS):
            page = self.direct_fields if i < 2 else self.pages["费用"]
            r, c = divmod(i if i < 2 else i-2, 2)
            value = tk.StringVar(value=f"{getattr(defaults, key)*scale:g}")
            self.inputs[key] = value
            ttk.Label(page, text=label).grid(row=r, column=2*c, sticky="w", padx=3, pady=5)
            ttk.Entry(page, textvariable=value, width=9).grid(row=r, column=2*c+1, padx=4)
        for i, (text, value) in enumerate((("两腿同步成交", self.sync), ("强制快速成交至 14:57", self.fast))):
            ttk.Checkbutton(page, text=text, variable=value).grid(row=5, column=i*2, columnspan=2,
                                                                   sticky="w", pady=8)
        ttk.Checkbutton(page, text="TWAP 按各分钟收盘价成交，不另加滑点", variable=self.twap_at_close
                        ).grid(row=6, column=0, columnspan=4, sticky="w")
        ttk.Label(page, text=dividends.STATUS+"。默认开启「零滑点」，忽略上方滑点值。取消后按万分之计，勾选上项可单独免除 TWAP 滑点。融券利息暂不计。",
                  wraplength=510).grid(row=7, column=0, columnspan=4, sticky="w")

    def navigation(self):
        self.nav.delete(*self.nav.get_children())
        self.policy.pack_forget()
        self.direct_fields.pack_forget()
        joint = self.kind in ("初步信号","策略库")
        (self.policy if joint else self.direct_fields).pack(fill="x", pady=5)
        for group, items in GROUPS.items():
            if group != "回测设置" and (not self.result or (group == "决策追溯" and not joint)):
                continue
            self.nav.insert("", "end", iid=group, text=group, open=group == ("收益分析" if self.result else "回测设置"))
            for key, label in items.items():
                if key in ("分位","分位复核","机会窗口","策略判断") and key not in self.result:
                    continue
                if key != "组合" or joint:
                    self.nav.insert(group, "end", iid=key, text=label)
        self.nav.selection_set("净值" if self.result else "输入")

    def return_to_settings(self):
        # Navigation only. Calling choose() here would reset inputs and results.
        if self.kind=="策略库" and getattr(self,"library_tab",None):
            self.master.select(self.library_tab)
            return
        self.nav.item("回测设置", open=True)
        self.nav.selection_set("输入")
        self.nav.focus("输入")
        self.nav.see("输入")
        self.select()

    def toggle_group(self, event):
        group = self.nav.identify_row(event.y)
        if group in GROUPS:
            self.nav.item(group, open=not self.nav.item(group, "open"))
            return "break"

    def select(self, event=None):
        selected = self.nav.selection()
        if not selected:
            return
        key = selected[0]
        if key in GROUPS:
            return
        for child in self.body.pack_slaves():
            child.pack_forget()
        label = self.nav.item(key, "text")
        self.title.set(label + ("   ·   " + self.context.get() if self.kind and key != "输入" else ""))
        page = self.pages.get(key, self.grid_page)
        self.trace_bar.pack_forget()
        if key=="策略判断":
            self.trace_bar.pack(fill="x",before=self.grid_page.pack_slaves()[0],pady=4)
        if key in ("开平基差","基差图"):
            self.nav.item("交易明细",open=True)
            self.nav.see(key)
        if key not in ("输入", "参数", "费用", "净值", "基差图"):
            if key in ("资金", "敞口"):
                cols = ["最大占用", "额度本金"] if key == "资金" else ["收盘敞口"]
                data = self.result["每日"][["日期", *cols]]
            else:
                data = self.result[key]
            if key=="策略判断" and self.trace_filter.get().strip():
                data = data.loc[(data.日期+" "+data.时间).str.contains(self.trace_filter.get().strip(),regex=False)]
            if key == "开平基差":
                self.title.set("开平仓配对 · 先进先出，双腿无法等比例归属时留空，组合收益见周期统计")
            if key == "绩效":
                data = pd.DataFrame([(k, display(k, v)) for k, v in data.iloc[0].items()], columns=["指标", "数值"])
            if key == "初步信号" and "信号" in data:
                data = data.dropna(subset=["信号"])
            view = self.stats_view if key == "绩效" else self.grid_view
            show(view, data)
            if key == "开平基差":
                for col in ("开仓时间","平仓时间"):
                    view.column(col,width=155)
                for col in ("方向","手数"):
                    view.column(col,width=58)
            if data.empty:
                self.title.set(label + "   ·   暂无记录")
        page.pack(fill="both", expand=True)

    def enable(self):
        for field in self.controls + self.sim_controls:
            field.state(["!disabled"])
        self.direct.configure(state="normal" if self.kind == "指令" else "disabled")
        self.joint.configure(state="normal" if self.kind == "初步信号" else "disabled")
        if self.kind == "指令":
            self.sim_controls[1].state(["disabled"])
        self.export_button.configure(state="normal" if self.result else "disabled")

    def receive(self, kind, data):
        if self.busy:
            raise ValueError("回测进行中，请稍后发送")
        self.picker.set("")
        self.policy.batch_mode()
        self.config_box.pack_forget()
        self.kind, self.data, self.result = kind, data, {}
        if kind == "初步信号":
            self.policy.switch(data.期货.iloc[0][:2])
        self.context.set(f"{kind} · {len(data)} 行 · {data.日期.min()} 至 {data.日期.max()}")
        self.end.set("")
        show(self.preview, data)
        self.notice.set("已载入。请核对回测参数和费用。预览前 2,000 行。"
                        + ("指令数量固定，满仓和忽略机会窗口不改写指令，即时按指令起始分钟。" if kind == "指令" else "持仓按模拟成交动态更新。"))
        self.navigation()
        self.enable()
        self.master.select(self)

    def template(self):
        path = filedialog.asksaveasfilename(defaultextension=".csv", initialfile="signals_v1.csv")
        if path:
            try:
                write_signals(normalize_signals(EXAMPLE), path)
                self.notice.set("已保存示例，请用自己的指令替换样例行。")
            except (OSError, ValueError) as exc:
                self.notice.set(str(exc))

    def run(self):
        joint = self.kind == "初步信号"
        name = self.picker.get()
        policy = self.simulation.policy(self.policy.values()) if joint else None
        if name:
            v = {k: field.get().strip() for k, field in self.config_vars.items()}
            if metadata(name):
                config = self.plugin.values()
            elif name in BATCH:
                extra = {k: field.get().strip() for k, field in self.batch_vars.items()}
                config = BatchStrategy(v["product"], int(v["window"]), float(v["entry"]),
                                       float(v["exit"]), extra["start"], extra["end"],
                                       float(extra["sell_entry"]), float(extra["sell_exit"]))
                policy = replace(policy, fraction=ratio(extra["add"]+"%"), reduce=ratio(extra["cut"]+"%"))
            else:
                config = Strategy(v["product"], "index", int(v["window"]), float(v["entry"]), float(v["exit"]), v.get("trigger",TRIGGERS[0]))
        options = {k: int(self.inputs[k].get()) if scale == 1 else
                   ratio(self.inputs[k].get().strip()+"%") if scale == 100 else float(self.inputs[k].get())/scale
                   for k, _, scale in PARAMETERS if not joint or k not in ("quota", "share_unit")}
        cfg = Settings(**options, sync=self.sync.get(), fast=self.fast.get(),
                       twap_at_close=self.twap_at_close.get(), roll_mode=policy.roll if joint else self.roll_mode.get())
        cfg = self.simulation.settings(cfg)
        if not joint:
            # v1 already fixes quantity and start time.
            cfg = replace(cfg, full_position=False)
        root, end, data = self.root_path(), self.end.get().strip(), self.data
        self.output = root
        self.result = {}
        if name:
            self.data = pd.DataFrame()
            show(self.preview, self.data)
        self.navigation()
        for field in self.controls + self.sim_controls:
            field.state(["disabled"])

        def calculate(report):
            if name:
                v["first"], v["last"] = interval(root, v["product"], v["first"], v["last"])
            if name and isinstance(config, dict):
                signals = generate_plugin(root, name, v["product"], v["first"], v["last"], config)
                return run_intents(root, signals, policy, cfg, through=end, progress=report)
            if name:
                return run_saved(root, name, v["first"], v["last"], config, policy, cfg, end, report)
            if joint:
                return run_intents(root, data, policy, cfg, through=end, progress=report)
            return run_backtest(data, root, cfg, through=end, progress=report)

        def task(report):
            result = calculate(report)
            report("核对实际成交合约基差")
            return result, trade_review.prepare(root,result)

        self.start(task, self.ready)

    def ready(self, payload):
        result, review = payload
        self.trace_filter.set("")
        self.pages["基差图"].load(result,review)
        self.result = result
        source = ""
        if "已复用" in result["参数"]:
            source = "已复用保存的初步信号。" if result["参数"].已复用.iloc[0] else "已生成并保存初步信号。"
            self.data = result["初步信号"]
            show(self.preview, self.data)
        stats = result["绩效"].iloc[0]
        self.summary.set("    ".join(f"{k.replace('额度', '底仓').replace('实际', '峰值占用')} {display(k, stats[k])}" for k in
                         ("净损益", "额度年化收益率", "实际年化收益率", "额度最大回撤", "实际最大回撤", "周期胜率")))
        self.draw()
        self.navigation()
        self.enable()
        warning = ""
        if "组合" in result and result["组合"]["临期未清"].any():
            warning = ("临期仍有余仓，请核对组合及订单。" if result["组合"].临期未清.iloc[-1]
                       else "曾有临期余仓，后续已清。请在决策和订单中核对。")
        elif result["指令"].empty:
            warning = "没有生成交易指令。"
        if "组合" in result and result["组合"].临期阶段.eq("日历不足").any():
            warning += "日历不足的日期已暂停新增仓位，请补齐日历核对强平。"
        if result["订单"].撤单分钟.ne("").any():
            warning += "含中途撤单，导出后用撤单回放.csv 复核。"
        days = result["每日"].日期
        adjustment = result["参数"].iloc[0].get("日期调整", "")
        if adjustment:
            source = f"信号日期已调整，{adjustment}。"+source
        if "预热缺少" in result["参数"] and result["参数"].预热缺少.iloc[0]:
            warning += f"预热少 {result['参数'].预热缺少.iloc[0]} 个交易日。"
        self.notice.set(f"回测完成，实际 {days.min()} 至 {days.max()}，共 {len(days)} 日。{source}{warning}各表最多预览 2,000 行，导出包含全部记录。")

    def export(self):
        if "每日" not in self.result:
            self.notice.set("请先完成回测。")
            return
        try:
            folder = export_results(self.result, self.output)
            self.notice.set(f"已导出到 {folder}")
            os.startfile(folder)
        except (OSError, ValueError) as exc:
            self.notice.set(str(exc))

    def draw(self, event=None):
        c = self.canvas
        c.delete("all")
        data = self.result.get("每日")
        if data is None or c.winfo_width() < 150 or c.winfo_height() < 100:
            return
        right, bottom = c.winfo_width()-30, c.winfo_height()-34
        from .utilization import draw_usage, usage_stats
        pos = self.result.get("组合")
        if pos is not None and bottom>140:
            seq = usage_stats(pos).get("份额使用序列",[])
            lower = bottom
            bottom = int(bottom*.60)
            draw_usage(c,[(92,right-92,seq)],92,right,bottom+44,lower)
        lines = [("额度净值", "#1763aa"), ("实际净值", "#bd6323")]
        if "基准净值" in data:
            lines.append(("基准净值", "#803aa7"))
        values = [1.] + [v for k, _ in lines for v in data[k]]
        low, high = min(values), max(values)
        span = high-low or .001
        for i in range(5):
            y = bottom-(bottom-34)*i/4
            c.create_line(92, y, right, y, fill="#d9e3eb")
            c.create_text(86, y, text=f"{low+span*i/4:.6f}", anchor="e")
        for i, (key, color) in enumerate(lines):
            c.create_text(100+i*130, 14, text=key.replace("额度", "底仓").replace("实际", "峰值占用").replace("基准净值","03 贴水基准"), fill=color, anchor="w")
            coords = [(92+(right-92)*j/len(data), bottom-(v-low)/span*(bottom-34))
                      for j, v in enumerate([1., *data[key]])]
            c.create_line(*coords, fill=color, width=2, dash=(6, 3) if i else ())
        c.create_text(92, bottom+17, text="起点 1", anchor="w")
        c.create_text(right, bottom+17, text=data.日期.iloc[-1], anchor="e")
