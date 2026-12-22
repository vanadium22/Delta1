"""Desktop adapters. All Tk updates run on the main thread."""
import json
import os
from queue import Empty, Queue
from threading import Event, Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from .. import benchmark
from .. import diagnostics as diag
from ..app_settings import local_path, output_directory, stored_password
from ..backtest_ui import PARAMETERS
from ..execution import Settings
from ..strategy_ui import editor
from . import experiment as lab
from . import provider
from .rules import plugin_parameters
from .feedback import DIRECTIONS, LONG_ONLY, annual_text, reasons
from .monitor import Monitor
from . import performance, screen, regimes


class Logs(ttk.Frame):
    def __init__(self, parent, settings, directory):
        super().__init__(parent, padding=8)
        self.settings = settings
        self.directory = directory
        diag.configure(settings)
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        debug = self.debug = tk.BooleanVar(value=settings.data.get("debug", False))
        ttk.Checkbutton(bar, text="Debug", variable=debug, command=self.toggle).pack(side="left")
        self.area, self.level = tk.StringVar(), tk.StringVar()
        self.modules = ttk.Combobox(bar, textvariable=self.area, width=16, state="readonly")
        self.modules.pack(side="left")
        ttk.Combobox(bar, textvariable=self.level, values=["", "INFO", "DEBUG", "ERROR"],
                     width=7, state="readonly").pack(side="left")
        for title, command in [("复制最近错误", self.copy), ("导出诊断包", self.export), ("日志目录", self.open)]:
            ttk.Button(bar, text=title, command=command).pack(side="left", padx=3)
        button(bar, "检查月度索引", self.audit)
        ttk.Label(self, text="本次运行最近 2,000 条，可筛选后导出。磁盘保留当前及上一份日志，每份约 2 MB。").pack(anchor="w", pady=6)
        self.box = ScrolledText(self, height=14, state="disabled", wrap="word")
        self.box.pack(fill="both", expand=True)
        self.last = None
        self.refresh()

    def audit(self):
        root = local_path(output_directory(self.directory())/"parquet")
        files = sorted(root.glob("[0-9][0-9][0-9][0-9]-[01][0-9].json"))
        summary = diag.inspect_indexes(lab.load(p) for p in files)
        self.area.set("行情")
        self.level.set("")
        messagebox.showinfo("月度索引（未核对明细）",
            f"{summary['首日']} 至 {summary['末日']}，{summary['交易日数']} 日，完整 {summary['完整日']} 日。\n"
            f"日期断点 {len(summary['日期断点'])} 处，缺净值或无记录 {len(summary['缺净值或无记录'])} 日。\n详情见行情日志。")

    def toggle(self):
        self.settings.update(debug=self.debug.get())
        diag.configure(self.settings)

    def open(self):
        path = local_path(self.settings.home/"diagnostics")
        path.mkdir(parents=True, exist_ok=True)
        os.startfile(path)

    def copy(self):
        errors = diag.read(level="ERROR")
        if not errors:
            return messagebox.showinfo("诊断", "本次运行暂无错误")
        data = diag.read()
        self.clipboard_clear()
        i = max(j for j, item in enumerate(data) if item["级别"] == "ERROR")
        self.clipboard_append(json.dumps(data[max(0, i-8):i+1], ensure_ascii=False, indent=2))

    def export(self):
        path = filedialog.asksaveasfilename(defaultextension=".zip", initialfile="minute-diagnostics.zip")
        if path:
            diag.export(path, diag.read(self.area.get(), self.level.get()))
            messagebox.showinfo("诊断", "已导出筛选的运行记录和版本信息。")

    def refresh(self):
        if self.winfo_ismapped():
            self.modules.configure(values=[""]+sorted({r["模块"] for r in diag.read()}))
            items = diag.read(self.area.get(), self.level.get())
            if items != self.last:
                self.last = items
                self.box.configure(state="normal")
                self.box.delete("1.0", "end")
                self.box.insert("end", "\n".join(json.dumps(r, ensure_ascii=False) for r in items))
                self.box.see("end")
                self.box.configure(state="disabled")
        self.after(900, self.refresh)


def button(parent, label, action):
    def guarded():
        try:
            action()
        except Exception as exc:
            diag.log("研究", label, error=exc)
            messagebox.showerror(label, str(exc))
    b = ttk.Button(parent, text=label, command=guarded)
    b.pack(side="left", padx=3)
    return b


class Lab(ttk.Frame):
    def __init__(self, tabs, directory, settings, backtest):
        super().__init__(tabs, padding=10)
        self.directory, self.settings, self.backtest = directory, settings, backtest
        self.running, self.seed = False, None
        self.active, self.events = None, []
        self.stop, self.queue = Event(), Queue()
        self.seed_end = ""
        self.status = tk.StringVar(value="先在设置中验证企业模型，再选择研究范围。")
        ttk.Label(self, text="自动研究  ·  按时间切分样本，锁定参数后仅做一次留出检验",
                  style="Heading.TLabel").pack(anchor="w")
        form = ttk.Frame(self)
        form.pack(fill="x", pady=6)
        self.fields = editor(form, [
            (("品种","组合",["IF","IH","IC","IM",screen.ALL]), ("起始","起始日",""), ("结束","结束日","")),
            (("方向","研究方向",[LONG_ONLY,*DIRECTIONS[:-1]]),
             ("轮次","最多轮次","6"), ("分钟","每次运行分钟","60")),
            (("训练%","训练 %","60"), ("验证%","验证 %","20"), ("调用上限","总调用上限","12")),
            (("最少成交日","每段最少成交日","3"), ("回撤上限","最大回撤 %","5"), ("并行","并行回测","2")),
            (("候选数","每轮候选","6"), ("保留数","排名保留","3"), ("探索%","探索 %","50")),
            (("Token预算","Token预算 0不限","0"), ("停滞轮数","无改善停止 0关","4"))
        ])
        row = ttk.Frame(self)
        row.pack(fill="x")
        self.model = self.combo(row, "主模型", 23)
        self.effort = self.combo(row, "推理", 8)
        self.review = self.combo(row, "交叉复核", 20)
        self.model.bind("<<ComboboxSelected>>", self.levels)
        self.models(settings.data.get("research_models", {}))
        self.note = tk.StringVar(value="新建研究沿用回测页的两腿同步开关、交易参数和模拟费用。")
        ttk.Label(self, textvariable=self.note, wraplength=770).pack(anchor="w", pady=5)
        ttk.Label(self, text=lab.dividends.STATUS+"。企业模型仅接收规则和训练脱敏统计。验证、留出不反馈。网络调用可能计费，暂停在当前请求或交易日结束后生效。",
                  wraplength=770).pack(anchor="w")
        front = ttk.Frame(self)
        front.pack(fill="x", pady=3)
        ttk.Label(front,text="自主目标（发至企业 API）").pack(side="left")
        self.goal = tk.StringVar(value="优先卖ETF买期货吃贴水，寻找低换手机会，比较满仓持有和择时，检验近期及不同贴水环境下的稳定性")
        ttk.Entry(front,textvariable=self.goal).pack(side="left",expand=True,fill="x")
        button(front,"一键自主研究",self.autonomous)
        button(front,"续跑自主研究",lambda: self.autonomous(True))
        button(front,"自主报告",self.front_report)
        ttk.Label(self,text="自主研究与 WorkBuddy 共库 · 固定四品种双向、原训练区间和交易参数 · 仅沿用主模型、推理、轮次、分钟、调用、Token 和停滞上限。请勿输入敏感信息。",wraplength=930).pack(anchor="w")
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=6)
        button(bar, "开始连续研究", self.begin)
        button(bar, "暂停并保存", self.stop.set)
        button(bar, "清除起点", self.clear)
        button(bar, "查看行情范围", self.coverage)
        button(bar, "查看策略库", lambda: tabs.select(self.library))
        button(bar, "Python 策略与调参", lambda: (tabs.select(self.library),self.library.select(self.studio)))
        button(bar, "监控与提示词", lambda: Monitor(self))
        ttk.Label(self, textvariable=self.status, wraplength=765).pack(anchor="w", pady=3)
        self.trace = ScrolledText(self, height=6, state="disabled")
        self.trace.pack(fill="both", expand=True)
        from .studio_ui import Studio
        self.library = ttk.Notebook(tabs)
        backtest.library_tab = self.library
        self.studio = Studio(self.library,self)
        self.archive = Library(self.library,self)
        self.library.add(self.studio,text="Python 策略")
        self.library.add(self.archive,text="历史研究与公式")
        self.fields["品种"].trace_add("write", self.scope_tip)
        self.after(200, self.poll)

    @staticmethod
    def combo(parent, label, width):
        ttk.Label(parent, text=label).pack(side="left")
        box = ttk.Combobox(parent, width=width, state="readonly")
        box.pack(side="left", padx=5)
        return box

    def models(self, names):
        self.catalog = names
        self.model.configure(values=list(names))
        self.review.configure(values=["无"]+list(names))
        self.review.set("无")
        default = self.settings.data.get("research_model")
        self.model.set(default if default in names else next((m for m in names if m=="kimi-k3.1-pro"), next(iter(names), "")))
        self.levels()

    def levels(self, *_):
        values = self.catalog.get(self.model.get(), ["default"])
        self.effort.configure(values=values)
        self.effort.set("max" if "max" in values else values[0])

    def credentials(self, parent):
        box = ttk.Frame(parent, padding=14)
        ttk.Label(box, text="公司 CodeBuddy API 密钥", style="Heading.TLabel").pack(anchor="w")
        key = tk.StringVar()
        ttk.Entry(box, textvariable=key, width=58, show="●").pack(anchor="w", pady=8)
        row = ttk.Frame(box)
        row.pack(anchor="w")
        def connect():
            if self.running:
                raise ValueError("请等待当前任务结束")
            value = key.get()
            key.set("")
            self.launch(lambda: ("models", provider.connect(self.settings, value)))
            self.status.set("正在获取企业授权模型…")

        def remove():
            if self.running:
                raise ValueError("请先暂停研究")
            if messagebox.askyesno("本机凭据", "删除当前 Windows 用户保存的研究密钥？"):
                provider.key_file(self.settings).unlink(missing_ok=True)
                self.settings.update(research_models={})
                self.models({})
                self.status.set("已删除研究密钥")

        button(row, "验证并加密保存 / 刷新模型", connect)
        button(row, "删除密钥", remove)
        ttk.Label(box, textvariable=self.status, wraplength=690).pack(anchor="w", pady=12)
        ttk.Label(box, text="验证成功才保存。留空使用已保存密钥。凭据仅供当前 Windows 用户使用。\n若提示缺少 SDK，请在公司电脑运行 install_research_sdk.cmd 后重启。").pack(anchor="w")
        return box

    def scope_tip(self, *_):
        if self.fields["品种"].get()==screen.ALL:
            self.note.set("全部逐标的双向筛选，单向模式仅卖ETF。仅训练和验证，不终检。结束日最晚 2026-05-13。")
        elif not self.seed:
            self.note.set("新建研究沿用回测页的两腿同步开关、交易参数和模拟费用。")

    def clear(self):
        self.seed = None
        self.seed_end = ""
        self.scope_tip()

    def coverage(self):
        from ..research import coverage
        if self.running:
            return
        root, product = self.directory(), self.fields["品种"].get()
        products = list(screen.PRODUCTS) if product==screen.ALL else [product]
        self.launch(lambda: ("coverage", "  ".join(coverage(root,p) for p in products)))

    def config(self):
        v = {k: field.get().strip() for k, field in self.fields.items()}
        for k in ("轮次", "分钟", "调用上限", "训练%", "验证%", "最少成交日", *lab.DEFAULTS):
            v[k] = int(v[k])
        v["回撤上限"] = float(v["回撤上限"])/100
        return dict(v, 模型=self.model.get(), 推理=self.effort.get(),
                    复核模型="" if self.review.get() == "无" else self.review.get(), 起点=self.seed, 已看至=self.seed_end)

    def front_report(self):
        from . import autonomous
        root = output_directory(self.directory())
        path = local_path(autonomous.load(root).get("报告",""))
        if path.parent!=local_path(root/"workbuddy"/"reports") or path.suffix!=".md" or not path.is_file():
            raise ValueError("当前任务暂无报告")
        os.startfile(path)

    def carry3(self):
        from .carry3_view import open_viewer
        open_viewer(self, self.directory())

    def autonomous(self, resume=False):
        from . import autonomous
        if self.running:
            raise ValueError("已有任务正在执行")
        root = output_directory(self.directory())
        if resume:
            cfg = autonomous.load(root)["配置"]
        else:
            cfg = {k:int(self.fields[k].get()) for k in ("轮次","分钟","调用上限","Token预算","停滞轮数")}
            cfg.update(目标=self.goal.get().strip(),模型=self.model.get(),推理=self.effort.get())
        if not cfg["模型"] or cfg["模型"] not in self.catalog:
            raise ValueError("请先在设置中获取可用企业模型")
        self.goal.set(cfg["目标"])
        key = stored_password(provider.key_file(self.settings))
        self.active, self.events = None, []
        self.front_goal = cfg["目标"]
        def ask(settings, prompt):
            return provider.request(key,settings["模型"],settings["推理"],prompt,system=provider.autonomous_prompt(),timeout=settings["请求秒数"])
        def work():
            def report(path, text):
                self.queue.put(("progress",(path,text)))
            autonomous.run(root,cfg,ask,self.stop,report,resume)
            return "done",screen.wb_path(root)
        self.launch(work)

    def begin(self, resume=None):
        if self.running:
            raise ValueError("已有任务正在执行")
        root = output_directory(self.directory())
        self.front_goal = ""
        previous = lab.load(resume) if resume else {}
        if previous.get("来源") == "WorkBuddy":
            raise ValueError("WorkBuddy 任务请使用命令行继续训练或按已锁定名单续验")
        cfg = previous["配置"] if resume else self.config()
        if not cfg["模型"] or cfg["模型"] not in self.catalog:
            raise ValueError("请先在设置中获取可用模型")
        key = stored_password(provider.key_file(self.settings))
        self.settings.update(research_model=cfg["模型"])
        panel = self.backtest
        p = panel.policy.values()
        options = {k: float(panel.inputs[k].get())/scale for k, _, scale in PARAMETERS if k not in ("quota","share_unit")}
        settings = Settings(**options, sync=panel.sync.get(), fast=panel.fast.get(), twap_at_close=panel.twap_at_close.get())
        settings = panel.simulation.settings(settings)
        from time import monotonic
        deadline = monotonic()+cfg["分钟"]*60
        def ask(name, question):
            level = cfg["推理"] if cfg["推理"] in self.catalog.get(name, []) else "default"
            return provider.request(key, name, level, question, timeout=min(provider.seconds(level),max(1,int(deadline-monotonic()))))
        self.active, self.events = None, []
        self.trace.configure(state="normal")
        self.trace.delete("1.0", "end")
        self.trace.configure(state="disabled")
        def report(path, text):
            self.queue.put(("progress", (path, text)))
        runner = screen.api_run if cfg["品种"]==screen.ALL else lab.run
        self.launch(lambda: ("done", runner(root, cfg, p, settings, ask, report, self.stop, resume)))
        self.master.select(self)
        self.status.set("读取行情，检查样本区间…")

    def launch(self, work):
        self.running = True
        self.stop.clear()
        def worker():
            try:
                self.queue.put(work())
            except Exception as exc:
                diag.log("研究", "任务中止", error=exc)
                self.queue.put(("error", str(exc)))
        Thread(target=worker, daemon=True).start()

    def poll(self):
        try:
            while True:
                kind, data = self.queue.get_nowait()
                if kind == "progress":
                    self.active, data = data
                    self.events = self.events[-199:]+[data]
                    self.trace.configure(state="normal")
                    self.trace.insert("end", data+"\n")
                    self.trace.see("end")
                    self.trace.configure(state="disabled")
                    self.status.set(data)
                else:
                    self.running = False
                    if kind == "models":
                        self.models(data)
                        self.status.set(f"已验证并保存，可选模型 {len(data)} 个。")
                    elif kind == "coverage":
                        self.status.set(data)
                    elif kind == "error":
                        self.status.set("操作中止 · "+data)
                    elif kind == "done":
                        self.archive.refresh(data)
        except Empty:
            pass
        finally:
            self.after(200, self.poll)


class Library(ttk.Frame):
    def __init__(self, tabs, ctrl):
        super().__init__(tabs, padding=9)
        self.ctrl, self.items = ctrl, {}
        self.overlays = {}
        self.loading = None
        self.completed = Queue()
        self.after(200,self.poll_overlay)
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        self.only = tk.BooleanVar()
        ttk.Checkbutton(bar, text="仅通过筛选", variable=self.only, command=self.refresh).pack(side="left")
        button(bar, "刷新", self.refresh)
        button(bar, "旧三品种报告", ctrl.carry3)
        button(bar, "续跑任务", lambda: ctrl.begin(self.chosen()[0]))
        button(bar, "以此规则继续研究", self.seed)
        button(bar, "按原设置回测", self.apply)
        button(bar, "打开结果目录", self.open)
        actions = ttk.Frame(self)
        actions.pack(fill="x")
        self.product_filter = tk.StringVar(value=screen.ALL)
        self.side_filter = tk.StringVar(value=screen.LONG)
        for title,var,choices in (("标的",self.product_filter,list(screen.PRODUCTS)+["共享资金"]),
                                  ("方向",self.side_filter,[screen.LONG,screen.SHORT])):
            ttk.Label(actions,text=title).pack(side="left")
            box = ttk.Combobox(actions,textvariable=var,values=[screen.ALL]+choices,state="readonly",width=12)
            box.pack(side="left",padx=3)
            box.bind("<<ComboboxSelected>>",lambda _: self.refresh())
        button(actions, "复制参数", self.copy_rule)
        button(actions, "导出所选结果", self.export_rule)
        button(actions, "任务监控与报告", lambda: Monitor(ctrl, self.chosen()[0]))
        cols = ("研究", "组合", "轮次", "策略", "方向", "状态", "训练年化", "验证年化", "留出年化", "留出回撤", "压力年化")
        area = ttk.Frame(self)
        area.pack(fill="x", pady=6)
        self.tree = ttk.Treeview(area, columns=cols, show="headings", height=5, selectmode="browse")
        for k in cols:
            self.tree.heading(k, text=k)
            self.tree.column(k, width={"研究":104,"策略":112,"轮次":60,"方向":104,"组合":47}.get(k,73), anchor="center", minwidth=42)
        scroll = ttk.Scrollbar(area, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="x")
        self.tree.bind("<<TreeviewSelect>>", self.show)
        detail = ttk.Notebook(self)
        detail.pack(fill="both", expand=True)
        page = ttk.Frame(detail)
        self.replay_note = tk.StringVar()
        ttk.Label(page,textvariable=self.replay_note,wraplength=850).pack(anchor="w")
        self.chart = tk.Canvas(page, background="#f5f8fa", height=410, highlightthickness=0)
        self.chart.bind("<Configure>", self.show)
        self.text = ScrolledText(detail, height=9, wrap="word")
        self.chart.pack(fill="both",expand=True)
        detail.add(page, text="全历史绩效")
        detail.add(self.text, text="原研究记录与源码")
        self.bind("<Map>", lambda _: self.refresh())

    def refresh(self, selected=None):
        if self.loading:
            self.cancel_replay.set()
        self.items.clear()
        self.overlays.clear()
        self.replay_note.set("")
        self.tree.delete(*self.tree.get_children())
        self.text.delete("1.0", "end")
        self.chart.delete("all")
        root = lab.folder(self.ctrl.directory())
        focus = None
        for path in sorted(root.glob("*.json"), reverse=True):
            try:
                state = lab.load(path)
                product = state["配置"]["品种"]
            except (OSError, KeyError, TypeError, ValueError) as exc:
                diag.log("研究", "记录不可读", error=exc)
                continue
            for trial in state["试验"] or [dict(轮次=0, 状态="尚无结果")]:
                actual = trial.get("品种",product)
                side = screen.label(trial)
                if side == "—" and state["配置"].get("方向")==LONG_ONLY:
                    side = screen.LONG
                if self.product_filter.get() not in (screen.ALL,actual) or self.side_filter.get() not in (screen.ALL,side):
                    continue
                locked = performance.is_winner(state,trial)
                status = state["状态"] if locked or not trial["轮次"] else {"未通过":"待优化","模拟异常":"失败","格式无效":"失败"}.get(trial["状态"],trial["状态"])
                if status=="已训练" and product==screen.ALL:
                    status = "待优化" if trial.get("原因") else "训练达标"
                if self.only.get() and status != "通过筛选":
                    continue
                valid = trial.get("验证", {})
                test = state.get("留出", {}) if locked else {}
                stress = state.get("压力", {}) if locked else {}
                drawdown = f"{test['回撤']:.2%}" if test else "—"
                name = trial.get("研究方向") or trial.get("策略名") or trial.get("规则", {}).get("factor","—")
                if trial.get("合约"):
                    name = trial["合约"]+" "+name
                task = "验收 "+path.stem[9:19] if path.stem.startswith("WB-check-") else path.stem[:15]
                key = self.tree.insert("", "end", values=(task, actual, str(trial["轮次"])+" #"+str(trial.get("编号","—")),
                    name, side, status, annual_text(trial.get("训练")), annual_text(valid), annual_text(test), drawdown, annual_text(stress)))
                self.items[key] = path, state, trial, test, stress
                if path == selected and locked:
                    focus = key
        if self.items:
            key = focus or next(iter(self.items))
            self.tree.selection_set(key)
            self.tree.see(key)
        else:
            self.chart.create_text(20,30,text="暂无符合条件的策略，请检查筛选条件和行情目录。",anchor="w")
            self.text.insert("end", "暂无符合条件的策略。通过筛选仅表明历史模拟达到门槛。")

    def chosen(self):
        ids = self.tree.selection()
        if not ids or ids[0] not in self.items:
            raise ValueError("请先选中一行研究记录")
        return self.items[ids[0]]

    def poll_overlay(self):
        try:
            key,values = self.completed.get_nowait()
            self.loading = None
            if key in self.items and values is not None:
                self.overlays[key] = values
            self.show()
        except Empty:
            pass
        finally:
            self.after(200,self.poll_overlay)

    def show(self, *_):
        if not self.tree.selection():
            return
        if self.loading and self.loading != self.tree.selection()[0]:
            self.cancel_replay.set()
        path, state, trial, test, stress = self.chosen()
        key = self.tree.selection()[0]
        product = trial.get("品种",state["配置"]["品种"])
        if product in screen.PRODUCTS and any(k in trial for k in ("规则","脚本","基准")):
            if key not in self.overlays and self.loading is None:
                self.loading = key
                self.cancel_replay = cancel = Event()
                def load_overlay():
                    from .replay import replay
                    try:
                        values = replay(path.parents[2],state,trial,product,cancel)
                    except InterruptedError:
                        values = None
                    except Exception as exc:
                        diag.log("研究","连续回放失败",error=exc)
                        values = None, str(exc)
                    self.completed.put((key,values))
                Thread(target=load_overlay,daemon=True).start()
            parts, note = self.overlays.get(key,(None,"正在连续回放…"))
            if parts:
                view = dict(锁定编号=1, 留出=parts.get("留出"), 连续=True)
                performance.draw(self.chart,view,dict(parts,编号=1))
                cells = list(self.tree.item(key,"values"))
                cells[6:9] = [annual_text(parts.get(k)) for k in performance.PHASES]
                cells[9] = f"{parts['留出']['回撤']:.2%}" if "留出" in parts else "—"
                self.tree.item(key,values=cells)
                self.replay_note.set("连续回放 · 仅人工查看，已看留出不再盲测 · "+str(note))
            else:
                performance.draw(self.chart,state,trial)
                self.replay_note.set("原分段记录 · "+note)
        else:
            performance.draw(self.chart,state,trial)
            self.replay_note.set("原分段记录 · 无可回放的单品种规则")
        lines = [f"任务 {state['状态']}   {trial.get('来源','旧记录')}   {trial.get('原因','')}  {trial.get('依据','')}",
                 trial.get("脚本") or f"规则   {json.dumps(trial.get('规则'), ensure_ascii=False)}",
                 f"样本   {state['区间']}    主模型 {state['配置']['模型']}    本轮 {trial.get('模型','—')}",
                 f"累计调用 {state['调用']} 次，已报告 {state['tokens']} tokens，缺少用量 {state['未报用量']} 次。"]
        if state.get("来源")=="WorkBuddy":
            lines[-1] = "WorkBuddy 客户端用量未知，前端自主任务用量见 AI 研究日志。"
        lines.extend(regimes.describe(trial))
        if trial.get("合约"):
            lines.append(f"策略合约 {trial['合约']}  ·  方向 {screen.label(trial)}")
        if trial.get("持有对照"):
            for k,change in trial["持有对照"].items():
                lines.append(f"相对 {k}  "+"  ".join(f"{key} {value:+.2%}" if key!="年化双腿成交额倍数"
                              else f"年化换手 {value:+.2f} 倍" for key,value in change.items()))
        if trial.get("继承"):
            lines.append(f"继承 #{trial['继承']}，同标的同方向对照 {trial.get('对照编号','—')}，改变量 {trial.get('改变量','—')}")
        if trial.get("同成交"):
            lines.append(f"实际成交与 #{trial['同成交']} 相同")
        for phase, s in (("训练", trial.get("训练")), ("验证", trial.get("验证")), ("留出", test), ("压力", stress)):
            if s:
                if s.get("补算说明"):
                    lines.append(phase+"　"+s["补算说明"])
                if benchmark.describe(s):
                    lines.append(f"{phase}　"+benchmark.describe(s))
                sharpe = "—" if s["夏普"] is None else f"{s['夏普']:.2f}"
                if "半基点年化" in s:
                    lines.append(f"年化双腿成交 {s['年化双腿成交额倍数']:.2f} 倍，额外 0.5 / 1 基点年化 "
                                 f"{performance.pct(s['半基点年化'])} / {performance.pct(s['一基点年化'])}")
                    lines.append(f"分年累计 {s['年度累计']}　分季累计 {s['季度累计']}")
                if "分配" in trial:
                    lines.append(f"总额度比例及来源 {trial['分配']}，净损益占总额度 {s['净损益贡献率']}")
                    continue
                lines.append(f"{phase}   年化 {annual_text(s)}   累计 {s['收益']:.3%}   回撤 {s['回撤']:.3%}   夏普 {sharpe}   成交 {s['成交日']}/{s['交易日']} 日   费用滑点 {s['费用滑点']:.2f} 元")
                if "平均份额使用率" in s:
                    lines.append(f"收盘ETF份额使用率　日均 {s['平均份额使用率']:.2%}　最高 {s['最高份额使用率']:.2%}　"
                                 f"使用日占比 {s['份额使用日占比']:.2%}　使用日平均 {performance.pct(s['使用日平均份额率'])}")
                lines.append(f"分红损益 {s.get('分红损益','旧版未计')} 元　{s.get('分红覆盖','')}")
                lines.append(f"开仓信号 {s.get('开仓信号','旧版未记')}   指令行 {s.get('指令行','—')}   成交 {s['成交笔数']} 笔   "
                             f"日峰值双腿名义占用率均值 {s.get('平均占用率','—')}   周期胜率 {s.get('周期胜率','—')}   "
                             f"{'、'.join(reasons(s,state['配置']))}   {s.get('决策摘要',{})}")
        if test:
            for label, s in state.get("对照", {}).items():
                lines.append(f"验证对照 · {label}   年化 {annual_text(s)}   累计 {s['收益']:.3%}   回撤 {s['回撤']:.3%}   峰值占用 {s['峰值占用']:,.0f} 元")
        lines += [f"报告   {path.with_suffix('.md')}", "筛选仅供研究，重复使用同一留出区间会降低独立性。"]
        self.text.delete("1.0", "end")
        if "规则" in trial:
            from . import rules
            lines.extend(["旧规则未保存独立源码，以下为当前解释器源码。",local_path(rules.__file__).read_text(encoding="utf-8-sig")])
        self.text.insert("end", "\n".join(lines))

    def copy_rule(self):
        trial = self.chosen()[2]
        rule = trial.get("脚本") or trial.get("规则") or trial.get("分配")
        if rule:
            self.clipboard_clear()
            self.clipboard_append(rule if isinstance(rule,str) else json.dumps(rule, ensure_ascii=False))

    def export_rule(self):
        _, state, trial, test, stress = self.chosen()
        path = filedialog.asksaveasfilename(initialfile="策略结果.json", defaultextension=".json")
        if path:
            target = local_path(path)
            if target.parent == lab.folder(self.ctrl.directory()):
                raise ValueError("请另选目录，避免覆盖研究记录")
            lab.save(target, dict(试验结果=trial, 区间=state["区间"], 留出=test, 压力=stress, 任务状态=state["状态"]))

    def apply(self):
        from .studio_ui import display_result
        from .replay import replay
        from .. import trade_review
        _,state,trial,_,_ = self.chosen()
        panel = self.ctrl.backtest
        product = trial.get("品种",state["配置"]["品种"])
        if panel.busy or product not in screen.PRODUCTS or not any(k in trial for k in ("规则","脚本","基准")):
            raise ValueError("请等待回测结束并选择可回放的单品种策略")
        root = output_directory(self.ctrl.directory())

        def task(report):
            report("按历史交易与撮合参数回放完整区间")
            out = replay(root,state,trial,product,details=True)
            return out,trade_review.prepare(root,out)

        self.ctrl.master.select(panel)
        panel.start(task,lambda pair:display_result(panel,root,"历史研究 · "+product,pair))

    def seed(self):
        _, state, trial, _, _ = self.chosen()
        if "规则" not in trial:
            raise ValueError("仅标准规则可作 API 起点。自定义脚本请在 WorkBuddy 策略目录继续优化")
        ctrl = self.ctrl
        ctrl.seed = lab.validate(trial["规则"])
        if ctrl.seed["side"]==-1:
            ctrl.fields["方向"].set("综合")
        elif ctrl.seed["factor"] in ("当月持有", "初步信号00") or state["配置"]["方向"] == LONG_ONLY:
            ctrl.fields["方向"].set(LONG_ONLY)
        ctrl.seed_end = state["区间"]["留出" if "留出" in state else "验证"][1]
        parts,_ = self.overlays.get(self.tree.selection()[0],(None,None))
        if parts:
            ctrl.seed_end = max(ctrl.seed_end,max(m["日期"][-1] for m in parts.values()))
        ctrl.fields["品种"].set(trial.get("品种",state["配置"]["品种"]))
        ctrl.note.set(f"第一轮复验所选规则，后续轮次继续优化。留出段须晚于 {ctrl.seed_end}。")
        ctrl.master.select(ctrl)

    def open(self):
        path, state, _, test, _ = self.chosen()
        root = output_directory(self.ctrl.directory())
        dest = local_path(state["导出"]) if test else path.parent
        if not dest.is_relative_to(root) or not dest.is_dir():
            raise ValueError("未找到本地结果目录")
        os.startfile(dest)
