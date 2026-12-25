# Library of Python strategies and immutable run snapshots. Browsing never imports a strategy.
from difflib import unified_diff
import json
import os
import tkinter as tk
from tkinter import ttk, filedialog
from tkinter.scrolledtext import ScrolledText

import pandas as pd

from ..backtest_ui import PARAMETERS
from ..trade_review import Review
from . import evaluation
from .evaluation_ui import Overview
from ..strategy_ui import Panel
from . import performance, studio as api


def put(widget, text):
    widget.configure(state="normal")
    widget.delete("1.0","end")
    widget.insert("1.0",text)
    widget.configure(state="disabled")


def display_result(panel, root, title, payload):
    if panel.busy:
        raise ValueError("普通回测正在运行，请稍后在策略库查看结果")
    panel.picker.set("")
    panel.config_box.pack_forget()
    panel.output = root
    panel.kind = "策略库"
    panel.context.set(title)
    panel.ready(payload)
    panel.master.select(panel)


def parts(out, spans):
    days = out["每日"].日期
    spans = dict(spans)
    spans["训练前"] = ["",max((d for d in days if d<spans["训练"][0]),default="")]
    spans["留出"] = [next((d for d in days if d>spans["验证"][1]),"9999-12-31"),days.iloc[-1]]
    return api.replay.summarize(out,spans)


def custom(panel, mode):
    p = panel.simulation.policy(panel.policy.values())
    options = {k:float(panel.inputs[k].get())/scale for k,_,scale in PARAMETERS if k not in ("quota","share_unit")}
    cfg = api.replay.Settings(**options,sync=panel.sync.get(),fast=panel.fast.get(),
                              twap_at_close=panel.twap_at_close.get())
    return p,panel.simulation.settings(cfg),mode.endswith("日内")


class Studio(Panel):
    def __init__(self, parent, ctrl):
        super().__init__(parent,ctrl.directory)
        self.ctrl, self.items, self.fields = ctrl,{},{}
        self.product,self.mode = tk.StringVar(value="IC"),tk.StringVar(value=api.MODES[0])
        self.first,self.last,self.limit = tk.StringVar(),tk.StringVar(),tk.StringVar(value="12")
        self.filter = tk.StringVar()
        self.spec = self.chart_data = None
        self.button("刷新",self.refresh)
        self.run_button = self.button("运行回测",lambda:self.run(False))
        self.optimize_button = self.button("训练调参",lambda:self.run(True))
        self.detail_button = self.button("查看交易",self.details)
        self.button("复制新版本",self.copy)
        self.button("打开目录",lambda:os.startfile(self.path.parent))
        self.button("对比所选",self.compare)
        row = ttk.Frame(self)
        row.pack(fill="x")
        ttk.Label(row,text="搜索").pack(side="left")
        ttk.Entry(row,textvariable=self.filter,width=18).pack(side="left",padx=4)
        ttk.Label(row,text="Ctrl 多选，双击看源码。").pack(side="left")
        self.button("研究成果",self.human_results,"Primary.TButton",bar=row)
        self.button("研究轮次",self.history)
        self.button("编辑回测",self.to_workbench)
        self.button("四指数回放",self.full,bar=row)
        self.button("补算所选版本",lambda:self.full(True),bar=row)
        self.button("选中待补源码",self.pending,bar=row)
        self.button("本条开平图",lambda:self.details(False),bar=row)
        self.filter.trace_add("write",lambda *_: self.refresh())
        cols = ("策略","版本","作者","品种","执行","记录","年化","回撤")
        grid = ttk.Frame(self)
        grid.pack(fill="x",pady=4)
        self.tree = ttk.Treeview(grid,columns=cols,show="headings",height=6)
        for k,w in zip(cols,(180,48,80,85,92,167,65,65)):
            self.tree.heading(k,text=k)
            self.tree.column(k,width=w,minwidth=30)
        scroll = ttk.Scrollbar(grid,command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y")
        self.tree.pack(fill="x")
        self.tree.bind("<<TreeviewSelect>>",self.choose)
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both",expand=True)
        self.overview = Overview(self.tabs,self)
        self.tabs.add(self.overview,text="四指数收益")
        self.tabs.add(self.overview.stats,text="分段绩效")
        self.review_page = ttk.Frame(self.tabs)
        self.tabs.add(self.review_page,text="持仓开平图")
        self.review = None
        self.review_label = ttk.Label(self.review_page)
        self.review_label.pack(fill="x")
        self.form = ttk.Frame(self.tabs,padding=8)
        self.tabs.add(self.form,text="策略与参数")
        self.chart = tk.Canvas(self.tabs,background="#f5f8fa",highlightthickness=0)
        self.tabs.add(self.chart,text="历史收益")
        self.chart.bind("<Configure>",lambda _:self.draw())
        self.source = ScrolledText(self.tabs,wrap="none",font=("Consolas",10))
        self.tabs.add(self.source,text="策略源码")
        self.tree.bind("<Double-1>",lambda _:self.tabs.select(self.source))
        self.report = ScrolledText(self.tabs,wrap="word")
        self.tabs.add(self.report,text="优化与对比")
        self.signals = ScrolledText(self.tabs,wrap="none",font=("Consolas",10))
        self.description = tk.StringVar()
        ttk.Label(self.form,textvariable=self.description,wraplength=850).pack(anchor="w")
        row = ttk.Frame(self.form)
        row.pack(fill="x",pady=8)
        def combo(var,choices,width):
            box = ttk.Combobox(row,textvariable=var,values=choices,state="readonly",width=width)
            box.pack(side="left",padx=3)
            return box
        self.product_box = combo(self.product,api.UNIVERSE,5)
        self.mode_box = combo(self.mode,(*api.MODES,"当前设置日内","当前设置单向"),14)
        for title,var,width in (("从",self.first,12),("至",self.last,12),("候选上限",self.limit,5)):
            ttk.Label(row,text=title).pack(side="left",padx=4)
            ttk.Entry(row,textvariable=var,width=width).pack(side="left")
        ttk.Label(self.form,text="日期留空回放全部可用历史。调参仅使用训练前段。当前设置取自回测页。只运行已审阅的可信 Python。").pack(anchor="w")
        self.auto = tk.BooleanVar(value=True)
        ttk.Checkbutton(self.form,text="人工训练调参完成后自动生成四指数双环境回放（全历史仅供人工查看）",variable=self.auto).pack(anchor="w")
        self.params = ttk.Frame(self.form)
        self.params.pack(fill="both",expand=True,pady=6)
        self.stamp = None
        self.bind("<Map>",self.autoload)

    def autoload(self,*_):
        stamp = [(p,p.stat().st_mtime_ns) for p in api.catalog()]
        stamp += [(p,0) for p,_ in api.records(self.root_path())]
        if stamp != self.stamp and not self.busy:
            self.stamp = stamp
            self.refresh()

    def transfer(self, product, mode, rule):
        if self.busy:
            raise ValueError("请等待策略任务结束")
        self.ctrl.master.select(self.ctrl.library)
        self.ctrl.library.select(self)
        self.filter.set("")
        self.refresh(api.SOURCES/"carry.py")

        def set_params():
            if self.path!=api.SOURCES/"carry.py" or not self.spec:
                return
            for key,value in self.spec.values(rule).items():
                self.fields[key].set(str(value))
            self.product.set(product)
            self.mode.set(mode)
            self.tabs.select(self.form)
            self.notice.set("已载入旧研究优胜参数 · 使用当前迁移源码，旧记录没有独立源码快照。")

        self.after_idle(set_params)

    def refresh(self, focus=None):
        if self.busy:
            return
        self.clear_review()
        self.overview.load(None,None)
        self.tree.delete(*self.tree.get_children())
        self.items.clear()
        self.pending_ids = []
        self.spec = self.chart_data = None
        self.fields.clear()
        for child in self.params.winfo_children():
            child.destroy()
        put(self.source,"")
        put(self.report,"")
        self.description.set("")
        self.draw()
        key = None

        def add(path,meta,run=None,error=""):
            nonlocal key
            m = (run or {}).get("metrics",{})
            values = (meta.get("name",path.name),meta.get("version",""),meta.get("author",""),
                      run["product"] if run else "/".join(meta.get("products",[])),
                      run["mode"] if run else "源码",
                      run["scope"]+" "+path.parent.name[:15] if run else error or "可运行",
                      performance.pct(m.get("年化")),performance.pct(m.get("回撤")))
            if self.filter.get().lower() not in " ".join(values).lower():
                return
            iid = self.tree.insert("","end",values=values)
            self.items[iid] = path,run
            if not run and error.startswith("待补"):
                self.pending_ids.append(iid)
            if path==focus or key is None:
                key = iid

        for path in api.catalog():
            try:
                spec = api.Spec(path.read_text(encoding="utf-8-sig"))
                count = sum("record" in row.get(m,{}) for row in evaluation.read_report(self.root_path(),spec).values() for m in evaluation.MODES)
                total = len(set(spec.meta["products"]))*2
                status = "仅方向" if spec.output=="signals" else ("待补" if count<total else "全历史")+f" {count}/{total}"
                add(path,spec.meta,error=status)
            except Exception:
                add(path,{},error="声明错误")
        for path,run in api.records(self.root_path()):
            add(api.local_path(path/"strategy.py"),run["meta"],run)
        self.stamp = [(p,p.stat().st_mtime_ns) for p in api.catalog()]
        self.stamp += [(p,0) for p,_ in api.records(self.root_path())]
        if key:
            self.tree.selection_set(key)
            self.tree.see(key)

    def choose(self,*_):
        ids = self.tree.selection()
        self.clear_review()
        self.overview.load(None,None)
        if len(ids)!=1:
            self.spec = self.chart_data = None
            self.draw()
            put(self.source,"")
            put(self.report,"")
            self.notice.set("请选择已审阅的策略版本补算，或选两行对比。")
            return
        if ids[0] not in self.items:
            return
        self.path,self.record = self.items[ids[0]]
        self.chart_data = self.spec = None
        self.fields.clear()
        self.first.set("")
        self.last.set("")
        for child in self.params.winfo_children():
            child.destroy()
        self.draw()
        put(self.report,"尚未调参")
        put(self.source,"")
        self.description.set("")
        try:
            source = self.path.read_text(encoding="utf-8-sig")
            put(self.source,source)
            spec = api.Spec(source)
            directions = spec.output=="signals"
            self.run_button.configure(text="生成方向信号" if directions else "运行回测")
            self.mode_box.configure(state="disabled" if directions else "readonly")
            for btn in (self.optimize_button,self.detail_button):
                btn.configure(state="disabled" if directions else "normal")
            if directions:
                for tab in (self.overview,self.overview.stats,self.review_page):
                    self.tabs.hide(tab)
                self.tabs.hide(self.chart)
                self.tabs.hide(self.report)
                self.tabs.add(self.signals,text="方向信号")
                put(self.signals,"点击生成方向信号。仅输出买卖方向，不模拟成交。")
            else:
                if str(self.signals) in self.tabs.tabs():
                    self.tabs.hide(self.signals)
                for tab in (self.overview,self.overview.stats,self.review_page):
                    self.tabs.add(tab)
                self.tabs.add(self.chart)
                self.tabs.add(self.report)
            meta = spec.meta
            values = {}
            self.product_box.configure(values=meta["products"])
            if self.product.get() not in meta["products"]:
                self.product.set(meta["products"][0])
            self.mode.set(api.MODES[0])
            self.notice.set(f"{self.path.name} · {spec.sha[:12]} · 源码已载入")
            if self.record:
                r,base = self.record,self.path.parent
                if r["sha"]!=spec.sha:
                    raise ValueError("源码与快照摘要不符")
                values = api.load(base/"parameters.json")
                self.product.set(r["product"])
                self.mode.set(r["mode"])
                env = api.load(base/"execution.json")
                self.env = (api.replay.Policy(**env["policy"]),api.replay.Settings(**env["settings"]),env["intraday"])
                ranking = api.load(base/"ranking.json")
                lines = [f"{i}   年化 {performance.pct(v['年化'])}   回撤 {performance.pct(v['回撤'])}   "
                         f"评分 {performance.pct(v['评分'])}    {v['params']}" for i,v in enumerate(ranking,1)]
                if (base/"analysis.md").is_file():
                    lines.insert(0,api.local_path(base/"analysis.md").read_text(encoding="utf8"))
                put(self.report,"\n".join(lines)+"\n\n"+json.dumps(dict(执行=env,记录=r),ensure_ascii=False,indent=2))
                warning = f" · ETF 折算缺失 {len(r['missing_etf_days'])} 日" if r.get("missing_etf_days") else ""
                self.notice.set(f"{r['scope']} · {r['first']} — {r['last']} · 再运行默认全历史，沿用快照成交设置"+warning)
                if directions:
                    file = api.local_path(base/"directions.csv")
                    preview = pd.read_csv(file,dtype=str,nrows=2000)
                    put(self.signals,preview.to_string(index=False))
                    self.notice.set(f"仅方向信号 · {r['groups']} 组 {r['legs']} 行，预览前 2,000 行，完整文件见目录 directions.csv")
                elif "metrics" in r:
                    self.chart_data = parts({k:pd.read_parquet(api.local_path(base/file)) for k,file in
                                             (("每日","equity.parquet"),("组合","holdings.parquet"))},r["spans"])
                    self.draw()
                else:
                    self.notice.set("无候选达到最低占用要求，查看优化与对比。")
            self.description.set(meta["description"]+"    预热 "+str(meta["warmup"])+" 日")
            for i,(k,f) in enumerate(spec.params.items()):
                row,col = divmod(i,3)
                col *= 2
                var = tk.StringVar(value=str(values.get(k,f["default"])))
                self.fields[k] = var
                label = f["name"]+" "+f.get("unit","")
                ttk.Label(self.params,text=label).grid(row=row,column=col,sticky="w",padx=4,pady=3)
                choices = f.get("choices",["True","False"] if f["type"]=="bool" else [])
                field = (ttk.Combobox(self.params,textvariable=var,values=choices,width=12,state="readonly")
                         if choices else ttk.Entry(self.params,textvariable=var,width=14))
                field.grid(row=row,column=col+1,sticky="w",padx=(0,18))
            self.spec = spec
            if not directions:
                self.overview.load(self.root_path(),spec)
                if self.record and "metrics" in self.record:
                    self.tabs.select(self.chart)
                else:
                    self.tabs.select(self.overview)
            else:
                self.tabs.select(self.form)
        except Exception as exc:
            self.notice.set(f"无法运行 · {exc}")
            self.tabs.select(self.source)

    def draw(self):
        self.chart.delete("all")
        if self.chart_data:
            performance.draw(self.chart,dict(锁定编号=1,留出=self.chart_data.get("留出"),连续=True),
                             dict(self.chart_data,编号=1))
        else:
            self.chart.create_text(20,26,anchor="w",text="选择历史记录或先运行回测。")

    def compare(self):
        ids = self.tree.selection()
        if len(ids)!=2:
            raise ValueError("按 Ctrl 选两行")
        lines,src = [],[]
        for iid in ids:
            path,run = self.items[iid]
            src.append(path.read_text(encoding="utf-8-sig").splitlines())
            lines.append("  ".join(self.tree.item(iid,"values")))
            if run:
                lines.append(f"{run['first']} 至 {run['last']}   "+str(api.load(path.parent/"parameters.json")))
        diff = unified_diff(*src,fromfile="A",tofile="B",lineterm="")
        put(self.report,"\n".join(lines+["","请核对品种、期间和成交条件。",*diff]))
        self.tabs.select(self.report)

    def copy(self):
        dest = filedialog.asksaveasfilename(initialdir=api.SOURCES,defaultextension=".py")
        if dest:
            path = api.local_path(dest)
            if path.parent!=api.SOURCES or path.suffix!=".py" or path.name.startswith("_"):
                raise ValueError("请保存在 strategies 下并使用 .py 后缀")
            with path.open("xb") as stream:
                stream.write(self.path.read_bytes())
            self.refresh(path)

    def run(self,opt):
        if not self.spec:
            raise ValueError("请选择一个有效策略")
        mode,product = self.mode.get(),self.product.get()
        spec,root = self.spec,self.root_path()
        if spec.output=="signals":
            mode = api.MODES[0]
            env = api.carry3.environment(mode)
        elif self.record and mode==self.record["mode"]:
            env = self.env
        else:
            env = custom(self.ctrl.backtest,mode) if mode.startswith("当前") else api.carry3.environment(mode)
        values = {}
        for k,var in self.fields.items():
            kind = api.TYPES[spec.params[k]["type"]]
            values[k] = var.get()=="True" if kind is bool else kind(var.get())
        limit = int(self.limit.get()) if opt else 0
        if opt and not 1<=limit<=500:
            raise ValueError("候选数量 1–500")
        first,last = ("","") if opt else (self.first.get().strip(),self.last.get().strip())

        auto = opt and self.auto.get()
        def task(progress):
            path,out = api.run(root,spec,product,mode,values,optimize=limit,env=env,first=first,last=last,progress=progress)
            del out
            warning = ""
            if auto:
                try:
                    with api.wb._writer_lock(api.local_path(api.carry3.lab.folder(root)/"workbuddy")):
                        report = evaluation.replay(root,spec,progress)
                        if any("record" not in report[p].get(m,{}) for p in spec.meta["products"] for m in evaluation.MODES):
                            warning = "部分回放失败，请查看分段绩效"
                except Exception as exc:
                    warning = "调参已保存，人工回放失败 · "+str(exc)
            return path,warning

        def done(pair):
            path,warning = pair
            self.filter.set("")
            self.refresh(path/"strategy.py")
            def show():
                self.tabs.select(self.overview if auto else self.signals if spec.output=="signals" else self.report if opt else self.chart)
                if warning:
                    self.notice.set(warning)
            self.after_idle(show)
        self.start(task,done)

    def to_workbench(self):
        if not self.spec or self.spec.output!="target":
            raise ValueError("请选择一个目标仓位策略")
        page = self.workbench
        if page.busy:
            raise ValueError("工作台正在回测")
        page.master.select(page)
        if page.replace_text(self.spec.source,self.path):
            for k,var in self.fields.items():
                page.fields[k].set(var.get())
            page.product.set(page.products([self.product.get()])[0])
            if self.mode.get() in evaluation.MODES:
                page.mode.set(self.mode.get())
            elif self.mode.get()=="自定义日内" and self.record:
                page.custom_env = self.env
                page.mode.set(self.mode.get())
            page.scope.set("开发段")
            page.dates()
            page.run_settings()

    def pending(self):
        if not self.pending_ids:
            raise ValueError("当前列表没有待补的仓位源码")
        self.tree.selection_set(self.pending_ids)
        self.tree.see(self.pending_ids[0])
        self.after_idle(lambda:self.notice.set(f"已选 {len(self.pending_ids)} 份待补源码，请仅对已审阅的策略执行补算。"))

    def human_results(self):
        from .results_ui import Results
        dialog = getattr(self,"results",None)
        if dialog is not None and dialog.winfo_exists():
            dialog.winfo_toplevel().lift()
            return
        self.results = Results(self)

    def history(self):
        put(self.report,evaluation.history(self.root_path()))
        self.tabs.add(self.report)
        self.tabs.select(self.report)

    def full(self,batch=False):
        ids = self.tree.selection()
        if not ids or (not batch and len(ids)!=1):
            raise ValueError("请选择一个策略，或按 Ctrl 多选后补算")
        jobs = {}
        root = self.root_path()
        for iid in ids:
            path,record = self.items[iid]
            spec = api.Spec(path.read_text(encoding="utf-8-sig"))
            if record and spec.sha!=record["sha"]:
                raise ValueError("快照源码不一致")
            if spec.output!="target":
                raise ValueError("只选择已审阅的目标仓位策略")
            if not batch and (not self.spec or self.spec.sha!=spec.sha):
                raise ValueError("源码已改变，请刷新并重新审阅")
            selected = (path.parent,record["product"]) if record and not batch else None
            jobs[spec.sha] = (spec,selected,path)

        def task(progress):
            errors = []
            with api.wb._writer_lock(api.local_path(api.carry3.lab.folder(root)/"workbuddy")):
                for spec,selected,path in jobs.values():
                    try:
                        result = evaluation.replay(root,spec,progress,selected)
                        for product in set(spec.meta["products"]):
                            row = result[product]
                            if any("record" not in row.get(m,{}) for m in evaluation.MODES):
                                errors.append(spec.meta["id"]+" "+product)
                    except Exception as exc:
                        errors.append(spec.meta["id"]+" "+str(exc))
            return errors

        def done(errors):
            self.filter.set("")
            self.refresh(next(iter(jobs.values()))[2])
            def show():
                self.tabs.select(self.overview)
                self.notice.set("未完成 · "+" / ".join(errors) if errors else f"已核对 {len(jobs)} 个版本 · 仅人工评价")
            self.after_idle(show)
        self.start(task,done)

    def clear_review(self):
        if self.review is not None:
            if self.review.pending_draw is not None:
                self.review.after_cancel(self.review.pending_draw)
            if self.review.popup is not None and self.review.popup.winfo_exists():
                self.review.popup.destroy()
            self.review.destroy()
            self.review = None
        self.review_label.configure(text="从四指数收益选择品种及环境，或选择一条快照后点「本条开平图」。")

    def open_archive(self,path,title,details):
        panel = self.ctrl.backtest
        if details and panel.busy:
            raise ValueError("请等待普通回测完成")
        root = self.root_path()
        source = self.path
        def done(pair):
            if self.path!=source or not self.spec or self.root_path()!=root:
                self.notice.set("选择已变化，请重新打开")
                return
            if details:
                display_result(panel,root,title,pair)
                panel.nav.selection_set("基差图")
                panel.nav.see("基差图")
            else:
                self.clear_review()
                self.review_label.configure(text=title+" · "+path.name)
                self.review = Review(self.review_page)
                self.review.pack(fill="both",expand=True)
                self.review.load(*pair)
                self.tabs.select(self.review_page)
            self.notice.set(title+" · 已读取成交快照")
        self.start(lambda _:api.restore(path),done)

    def details(self,details=True):
        if not self.spec or not self.record or "metrics" not in self.record:
            raise ValueError("请选择已完成的回测记录")
        path,title = self.path.parent,self.spec.meta["name"]
        self.open_archive(path,title+" · "+self.record["product"]+" "+self.record["mode"],details)
