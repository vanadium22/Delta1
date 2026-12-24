"""One desktop workflow for a reviewed Python file, editor or rule form."""
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from ..equity_view import Equity
from ..strategy_ui import Panel, table, show
from ..trade_review import Review
from . import manual as model, studio as api
from .evaluation import NAMES
from . import environment_ui as settings
from .studio_ui import put


class Workbench(Panel):
    def __init__(self,parent,directory):
        super().__init__(parent,directory)
        self.link = self.last = self.spec = self.path = None
        self.saved = self.checked = ""
        self.fields = {}
        self.files = {}
        self.button("新建模板",self.new)
        self.button("打开 .py",self.open_file)
        self.files_box = ttk.Combobox(self.bar,state="readonly",width=23,postcommand=self.catalog)
        self.files_box.set("从策略库载入…")
        self.files_box.pack(side="left",padx=4)
        self.files_box.bind("<<ComboboxSelected>>",self.open_choice)
        self.button("保存新版本",self.save)
        self.button("历史版本",self.history)
        self.button("一键回测",self.run,"Primary.TButton")
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both",expand=True)
        self.code = self.tab("1  写策略")
        self.config = self.tab("2  调参数")
        self.equity = Equity(self.tabs,self.day)
        self.tabs.add(self.equity,text="3  收益与回撤")
        self.review_page = self.tab("持仓开平")
        self.review = None
        self.orders = self.tab("信号与成交")
        self.diff = ScrolledText(self.tabs,width=1,height=2,wrap="word",padx=15,pady=10)
        self.tabs.add(self.diff,text="两次对比")
        self.previous = self.tab("版本记录")
        self.rule = self.tab("条件搭建")
        row = self.line(self.code)
        self.button("检查并调参数",self.configure_params,bar=row)
        self.button("不用写代码",lambda:self.tabs.select(self.rule),bar=row)
        self.button("重读文件",self.reload_file,bar=row)
        self.origin = tk.StringVar()
        ttk.Label(row,textvariable=self.origin).pack(side="left",padx=5)
        self.editor = ScrolledText(self.code,width=1,height=3,font=("Consolas",11),bg="#10263d",
                                   fg="#edf5ff",insertbackground="white",selectbackground="#365e82",
                                   undo=True,wrap="none",tabs=("1c",),padx=14,pady=9)
        self.editor.bind("<Tab>",self.indent)
        self.editor.bind("<Control-s>",lambda e:self.shortcut(self.save))
        self.editor.bind("<F5>",lambda e:self.shortcut(self.run))
        horizontal = ttk.Scrollbar(self.code,orient="horizontal",command=self.editor.xview)
        horizontal.pack(side="bottom",fill="x")
        self.editor.configure(xscrollcommand=horizontal.set)
        self.editor.pack(fill="both",expand=True)
        self.editor.bind("<FocusIn>",self.external)
        self.editor.bind("<Control-Return>",lambda e:self.shortcut(self.configure_params))
        self.editor.bind("<<Modified>>",self.modified)
        row = self.line(self.config)
        self.product = self.combo(row,"指数",self.products(api.UNIVERSE),17)
        self.product.set(self.products(["IF"])[0])
        self.custom_env = api.carry3.environment("窗口日内")
        self.mode = self.combo(row,"成交",(*model.MODES,settings.CUSTOM),11)
        self.button("环境设置",self.edit_environment,bar=row)
        self.scope = self.combo(row,"区间",model.SCOPES,10)
        self.scope.bind("<<ComboboxSelected>>",self.dates)
        self.button("恢复默认",lambda:self.parse(True),bar=row)
        self.range_row = self.line(self.config)
        self.first,self.last_day = tk.StringVar(),tk.StringVar()
        for name,var in (("开始",self.first),("结束",self.last_day)):
            ttk.Label(self.range_row,text=name).pack(side="left",padx=5)
            ttk.Entry(self.range_row,textvariable=var,width=13).pack(side="left")
        ttk.Label(self.range_row,text="  YYYY-MM-DD").pack(side="left")
        self.environment_label = ttk.Label(self.config,foreground="#096778")
        self.environment_label.pack(anchor="w",padx=7)
        self.explain = ttk.Label(self.config,wraplength=700)
        self.explain.pack(anchor="w",padx=7,pady=5)
        self.dates()
        self.view = tk.Canvas(self.config,width=1,height=1,highlightthickness=0)
        scroll = ttk.Scrollbar(self.config,command=self.view.yview)
        scroll.pack(side="right",fill="y")
        self.view.configure(yscrollcommand=scroll.set)
        self.view.pack(fill="both",expand=True)
        self.form = ttk.Frame(self.view)
        self.view.create_window(0,0,window=self.form,anchor="nw")
        self.form.bind("<Configure>",lambda e:self.view.configure(scrollregion=self.view.bbox("all")))
        row = self.line(self.orders)
        self.kind = self.combo(row,"查看",("初步信号","指令","订单","成交","策略判断","决策","机会窗口","每日","组合","开平基差","绩效"),13)
        self.base_kinds = self.tk.splitlist(self.kind.cget("values"))
        self.kind.bind("<<ComboboxSelected>>",self.rows)
        self.query = tk.StringVar()
        ttk.Entry(row,width=18,textvariable=self.query).pack(side="left",padx=5)
        self.button("按日期或分钟筛选",self.rows,bar=row)
        self.button("清空",self.clear_query,bar=row)
        self.button("完整回测页",self.details,bar=row)
        self.grid_view = table(self.orders)
        self.grid_view.bind("<Double-1>",self.jump_from_row)
        self.result_name = tk.StringVar(value="运行后可在收益图点击日期，查看当天的持仓和成交。")
        result_bar = ttk.Label(self,textvariable=self.result_name,anchor="w",wraplength=760)
        result_bar.pack(before=self.tabs,fill="x")
        self.tabs.bind("<<NotebookTabChanged>>",lambda e:self.refresh_header())
        self.context_label = result_bar
        self.history_view = table(self.previous)
        self.history_view.bind("<Double-1>",self.recover)
        row = self.line(self.rule)
        self.factor = self.combo(row,"择时指标",list(model.FACTORS),13)
        self.contract = self.combo(row,"开仓合约",model.CONTRACTS,9)
        self.extra = tk.BooleanVar(value=True)
        ttk.Checkbutton(row,text="同时要求绝对贴水达到开仓分位",variable=self.extra).pack(side="left")
        ttk.Label(self.rule,text="卖 ETF、买期货。贴水达到历史低分位时开仓，回到高分位或贴水消失时平仓。\n下一步可改历史天数、开平分位和仓位，也可以返回源码继续编辑。").pack(anchor="w",padx=8,pady=12)
        self.button("生成策略并调参数",self.build,bar=self.rule)
        self.new()
        self.bind("<Map>",self.external)
        for box in (self.product,self.mode,self.scope):
            box.bind("<<ComboboxSelected>>",lambda e:self.run_settings(),add="+")

    def environment(self):
        return self.custom_env if self.mode.get()==settings.CUSTOM else api.carry3.environment(self.mode.get())

    def edit_environment(self):
        def apply(env):
            self.custom_env = env
            self.mode.set(settings.CUSTOM)
            self.run_settings()
        settings.editor(self,self.environment(),apply)

    def run_settings(self):
        self.environment_label.configure(text=settings.summary(self.environment()))
        self.origin.set(f"{self.product.get()}  ·  {self.mode.get()}  ·  {self.scope.get()}")

    def refresh_header(self):
        if self.tabs.select()==str(self.previous) and not self.busy:
            self.shortcut(self.read_history)
        if self.tabs.select() in (str(self.code),str(self.config),str(self.rule),str(self.previous)):
            self.context_label.pack_forget()
        else:
            self.context_label.pack(before=self.tabs,fill="x")

    def tab(self,label):
        page = ttk.Frame(self.tabs)
        self.tabs.add(page,text=label)
        return page

    @staticmethod
    def line(page):
        row = ttk.Frame(page)
        row.pack(fill="x",pady=6)
        return row

    @staticmethod
    def combo(row,label,values,width):
        ttk.Label(row,text=label).pack(side="left",padx=5)
        box = ttk.Combobox(row,state="readonly",values=values,width=width)
        box.current(0)
        box.pack(side="left",padx=3)
        return box

    @staticmethod
    def products(products):
        return [p+"  "+NAMES[p] for p in products]

    def dates(self,*_):
        self.range_row.pack_forget()
        if self.scope.get()=="自选日期":
            self.range_row.pack(fill="x",before=self.explain)
        self.explain.configure(text=("开发段用于手工试验。全部历史与自选日期仅供人工复核，禁止反馈给 AI。"
                                     "窗口预设计费，理想预设免手续费。"))

    def shortcut(self,command):
        if not self.busy:
            try:
                command()
            except Exception as exc:
                self.notice.set(str(exc))
        return "break"

    def indent(self,event):
        self.editor.insert("insert","    ")
        return "break"

    def text(self):
        return self.editor.get("1.0","end-1c")

    def modified(self,*_):
        if self.editor.edit_modified():
            self.editor.edit_modified(False)
            if self.dirty():
                self.origin.set("编辑中 · Ctrl+S 保存副本 · F5 运行")
                if not self.busy:
                    self.notice.set("源码有修改。检查后同步参数，结果页仍保留上次回测。")

    def dirty(self):
        return self.text()!=self.saved

    def replace_text(self,text,path=None,draft=False):
        if self.busy or self.dirty() and not messagebox.askyesno("保留编辑？","当前修改未保存。放弃修改并载入新策略？",parent=self):
            return False
        if self.path!=path or path is None:
            self.scope.set("开发段")
            self.dates()
        self.path = path
        self.saved = "" if draft else text
        self.checked = ""
        self.files_box.set(path.name if path else "从策略库载入…")
        self.editor.delete("1.0","end")
        self.editor.insert("1.0",text)
        self.editor.edit_reset()
        self.editor.edit_modified(False)
        self.tabs.select(self.code)
        self.parse(True)
        self.run_settings()
        return True

    def new(self):
        self.replace_text(model.source_file(api.SOURCES/"template.py"))

    def catalog(self):
        self.files = {p.name:p for p in api.catalog()}
        self.files_box.configure(values=list(self.files))

    def open_choice(self,*_):
        self.shortcut(lambda:self.load_file(self.files[self.files_box.get()]))

    def load_file(self,path):
        self.replace_text(model.source_file(path),path)

    def open_file(self):
        name = filedialog.askopenfilename(parent=self,initialdir=api.SOURCES,filetypes=[("Python 策略","*.py")])
        if name:
            self.load_file(api.local_path(name))

    def reload_file(self):
        if self.path is None:
            raise ValueError("请先打开一个 .py 文件")
        self.load_file(self.path)

    def external(self,*_):
        if self.path and not self.busy:
            try:
                if model.source_file(self.path)!=self.saved:
                    self.notice.set("外部文件已变化。点击「重读文件」更新，或保存当前编辑为新版本。")
            except (OSError,ValueError):
                self.notice.set("源文件已移动，可保存编辑区副本。")

    def build(self):
        text = model.make_rule(self.factor.get(),self.contract.get(),self.extra.get())
        if self.replace_text(text,draft=True):
            self.tabs.select(self.config)

    def save(self):
        self.parse()
        self.path = model.save_version(self.text())
        self.saved = self.text()
        self.origin.set(self.path.name)
        self.files_box.set(self.path.name)
        self.notice.set("已保存独立版本 · "+str(self.path))

    def configure_params(self):
        self.parse()
        self.tabs.select(self.config)

    def parse(self,reset=False):
        text = self.text()
        if not reset and self.checked==text and self.spec:
            return
        try:
            spec = model.inspect(text)
        except Exception:
            self.spec = None
            self.tabs.select(self.code)
            raise
        old = {} if reset else {k:v.get() for k,v in self.fields.items() if self.spec and
                                self.spec.params[k]==spec.params.get(k)}
        self.spec,self.checked = spec,text
        for child in self.form.winfo_children():
            child.destroy()
        self.fields.clear()
        products = self.products(spec.meta["products"])
        self.product.configure(values=products)
        if self.product.get() not in products:
            self.product.current(0)
        i = -1
        section = trade_heading = None
        for k,f in spec.params.items():
            i += 1
            if spec.meta.get("paired") and section!=k.split("_")[0]:
                section = k.split("_")[0]
                if section=="trading":
                    trade_heading = i
                title = "策略   ·   何时交易" if section=="signal" else "交易策略   ·   如何执行"
                ttk.Label(self.form,text=title,foreground="#096778",font=("Microsoft YaHei UI",11,"bold")).grid(
                    row=i,column=0,columnspan=3,sticky="w",padx=9,pady=9)
                i += 1
            var = self.fields[k] = tk.StringVar(value=str(old.get(k,f["default"])))
            ttk.Label(self.form,text=f["name"]+" "+f.get("unit","")).grid(row=i,column=0,sticky="w",padx=9,pady=6)
            choices = f.get("choices",["True","False"] if f["type"]=="bool" else [])
            widget = ttk.Combobox(self.form,values=choices,state="readonly",textvariable=var,width=15) if choices else ttk.Entry(self.form,textvariable=var,width=18)
            widget.grid(row=i,column=1,padx=8)
            note = f"{f['min']} 至 {f['max']}   步长 {f['step']}" if "min" in f else k
            ttk.Label(self.form,text=note+"    默认 "+str(f["default"])).grid(row=i,column=2,sticky="w")
        if trade_heading is not None and hasattr(self,"type_box") and self.type_box.current()==0:
            rows = [w for w in self.form.grid_slaves() if int(w.grid_info()["row"])>trade_heading]
            def toggle():
                for w in rows:
                    w.grid() if expanded.get() else w.grid_remove()
            changed = any(v.get()!=str(spec.params[k]["default"]) for k,v in self.fields.items()
                          if k.startswith("trading_"))
            expanded = tk.BooleanVar(value=changed)
            ttk.Checkbutton(self.form,text="调整交易参数",variable=expanded,command=toggle).grid(
                row=trade_heading,column=2,sticky="w")
            toggle()
        self.view.yview_moveto(0)
        self.notice.set(spec.meta["name"]+" · "+spec.sha[:10]+"   仅运行已审阅的本地代码。可直接回测或先调参数。")


    def run(self):
        if self.path and model.source_file(self.path)!=self.saved:
            raise ValueError("外部文件已改变，请重读文件或另存当前版本")
        self.parse()
        try:
            params = model.parameters(self.spec,{k:v.get() for k,v in self.fields.items()})
            scope = self.scope.get()
            first,last = model.check_range(scope,self.first.get().strip(),self.last_day.get().strip())
        except ValueError:
            self.tabs.select(self.config)
            raise
        root = self.root_path()
        args = root,self.spec,params,self.product.get().split()[0],self.mode.get(),scope,first,last
        env = self.environment() if self.mode.get()==settings.CUSTOM else None
        def task(progress):
            with api.wb._writer_lock(api.local_path(api.carry3.lab.folder(root)/"workbuddy")):
                return model.run(*args,progress,environment=env)
        self.editor.configure(state="disabled")
        self.files_box.configure(state="disabled")
        self.freeze(self.config,True)
        self.start(task,self.complete)

    def freeze(self,container,busy):
        for widget in container.winfo_children():
            if isinstance(widget,(ttk.Entry,ttk.Combobox)):
                widget.state(["disabled" if busy else "!disabled"])
            self.freeze(widget,busy)

    def enable(self):
        self.editor.configure(state="normal")
        self.files_box.configure(state="readonly")
        self.freeze(self.config,False)

    def complete(self,pair):
        path,payload = pair
        r = api.load(path/"manifest.json")
        out,review = payload
        prior = self.last
        self.last = path,r,out["每日"]
        self.payload = payload
        # Only overlay like-for-like daily paths. Never modify the archived data.
        chart_out = out
        if model.comparable(self.last,prior):
            chart_out = dict(out,每日=out["每日"].assign(上次净值=prior[2].额度净值.to_numpy()))
        self.equity.load(chart_out)
        put(self.diff,model.comparison(self.last,prior))
        if self.review is None:
            self.review = Review(self.review_page)
            self.review.pack(fill="both",expand=True)
        self.review.load(out,review)
        self.query.set("")
        self.kind.configure(values=self.base_kinds+tuple(k for k in ("仓位追踪","订单反馈") if k in out))
        self.kind.set("成交")
        self.rows()
        self.tabs.select(self.equity)
        label = f"{r['meta']['name']} · {r['sha'][:8]} · {r['product']} {r['mode']}  {r['first']} 至 {r['last']}"
        missing = r.get("missing_etf_days",[])
        if missing:
            label += f" · ETF 折算缺失 {len(missing)} 日，首日 {missing[0]}"
        self.result_name.set("当前结果   "+label)
        summary = f"信号 {len(out['初步信号'])}"
        if "仓位追踪" in out:
            trace = out["仓位追踪"]
            summary = f"有信号 {trace.信号.ne('等待').sum()} 分钟 → 目标任务 {trace.任务.max()} 个"
        self.notice.set(f"{summary} → 指令 {len(out['指令'])} → 成交 {len(out['成交'])} 行"+
                        (" · 无成交，请查决策和机会窗口" if out["成交"].empty else ""))

    def day(self,day):
        if self.review:
            self.review.code.set("全历史")
            self.review.select_code()
            self.review.day.set(day)
            self.review.reset_view()
            self.tabs.select(self.review_page)

    def jump_from_row(self,event):
        row = self.grid_view.identify_row(event.y)
        if row and "日期" in self.grid_view["columns"]:
            self.day(self.grid_view.set(row,"日期"))

    def clear_query(self):
        self.query.set("")
        self.rows()

    def rows(self,*_):
        if self.last:
            frame = self.payload[0][self.kind.get()]
            query = self.query.get().strip()
            if query and "日期" in frame:
                key = frame.日期.astype(str)
                for name in ("时间","分钟","开始"):
                    if name in frame:
                        key = key+" "+frame[name].astype(str)
                        break
                frame = frame.loc[key.str.contains(query,regex=False)]
            show(self.grid_view,frame)
            if len(frame)>2000:
                self.notice.set(f"共 {len(frame)} 行，预览前 2000 行。可输入日期或分钟缩小范围。")

    def details(self):
        if not self.last:
            raise ValueError("请先完成回测")
        from .studio_ui import display_result
        panel = self.link.backtest
        path,r,_ = self.last
        display_result(panel,path.parent.parent,r["meta"]["name"]+" · "+r["product"],self.payload)

    def history(self):
        if self.tabs.select()==str(self.previous):
            self.read_history()
        else:
            self.tabs.select(self.previous)

    def read_history(self):
        import pandas as pd
        self.records = []
        rows = []
        for path,r in api.records(self.root_path()):
            if "metrics" not in r:
                continue
            self.records.append(path)
            rows.append(dict(策略=r["meta"]["name"],源码=r["sha"][:10],指数=r["product"],
                             环境=r["mode"],区间=r["scope"],年化收益率=r["metrics"]["年化"],
                             最大回撤=r["metrics"]["回撤"],记录=path.name))
        show(self.history_view,pd.DataFrame(rows,columns=["策略","源码","指数","环境","区间","年化收益率","最大回撤","记录"]))
        self.notice.set("双击历史记录，恢复当时的源码、参数和结果。后续编辑不会覆盖历史。" if rows else "尚无回测记录，选择模板后点一键回测。")

    def recover(self,event):
        item = self.history_view.identify_row(event.y)
        if not item or self.busy:
            return
        path = self.records[self.history_view.index(item)]
        def load():
            r = api.load(path/"manifest.json")
            text = model.source_file(path/"strategy.py")
            if api.digest(text)!=r["sha"]:
                raise ValueError("历史源码摘要不一致")
            if not self.replace_text(text):
                return
            for k,v in api.load(path/"parameters.json").items():
                self.fields[k].set(str(v))
            self.product.set(self.products([r["product"]])[0])
            if r["mode"]==settings.CUSTOM:
                saved = api.load(path/"execution.json")
                self.custom_env = (api.replay.Policy(**saved["policy"]),api.replay.Settings(**saved["settings"]),saved["intraday"])
                self.mode.set(settings.CUSTOM)
            else:
                self.mode.set(r["mode"] if r["mode"] in model.MODES else model.MODES[0])
            self.scope.set("开发段" if r["scope"] in ("人工开发","训练前段") else "自选日期")
            self.first.set(r["first"])
            self.last_day.set(r["last"])
            self.dates()
            self.run_settings()
            self.start(lambda _:(path,api.restore(path)),self.complete)
        self.shortcut(load)
