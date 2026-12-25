"""Desktop reader for human-only packages, separate from optimization and its records."""
import ast
import gc
import json
from types import SimpleNamespace
import tkinter as tk
from tkinter import filedialog, ttk
from tkinter.scrolledtext import ScrolledText

from ..strategy_ui import Panel, table, show
from ..trade_review import Review
from . import evaluation as ev, results as model
from .evaluation_ui import Overview
from .studio_ui import put

METRICS = {"年化超额":"excess","策略年化":"annual","基准年化":"benchmark","最大回撤":"drawdown",
           "手续费（元）":"fees","平均峰值占用率":"usage"}


def describe(source, params):
    lines = ["冻结参数", json.dumps(params,ensure_ascii=False,indent=2)]
    for node in ast.walk(ast.parse(source)):
        if isinstance(node,ast.Assign) and any(isinstance(n,ast.Name) and n.id=="sources" for n in node.targets):
            signal,trading = ast.literal_eval(node.value)
            return "\n".join(lines+["\n策略",signal,"\n交易策略",trading])
    return "\n".join(lines+[source])


class Results(Panel):
    def __init__(self,studio):
        window = tk.Toplevel(studio)
        window.title("研究成果   ·   人工复核")
        window.geometry(f"{min(1280,window.winfo_screenwidth()-50)}x{min(860,window.winfo_screenheight()-105)}")
        super().__init__(window,studio.directory)
        self.pack(fill="both",expand=True)
        self.studio = studio
        self.package = self.current = self.payload = self.review = None
        window.protocol("WM_DELETE_WINDOW", self.close)
        self.button("导入研究成果",self.browse,"Primary.TButton")
        self.files = ttk.Combobox(self.bar,state="readonly",width=24)
        self.files.pack(side="left",padx=5)
        self.files.bind("<<ComboboxSelected>>",lambda _:self.reload())
        self.button("刷新目录",self.scan)
        self.button("载入工作台",self.open_workbench)
        ttk.Label(self.bar,text="仅供人工复核，验证与留出结果不得用于选参或反馈给 AI。").pack(side="left",padx=10)
        filters = ttk.Frame(self)
        filters.pack(fill="x",pady=3)
        def choice(values,width):
            box = ttk.Combobox(filters,state="readonly",values=values,width=width)
            box.current(0)
            box.pack(side="left",padx=3)
            box.bind("<<ComboboxSelected>>",lambda _:self.apply())
            return box
        self.universe = choice(["全部指数",*ev.NAMES],10)
        self.mode = choice([*ev.MODES,"两种环境"],10)
        self.category = choice(["常用和原版","常用","原版"],12)
        self.winners = choice(["开发段跑赢","全部组合"],12)
        self.metric = choice(list(METRICS),15)
        self.search = tk.StringVar()
        ttk.Label(filters,text="搜索").pack(side="left")
        entry = ttk.Entry(filters,textvariable=self.search,width=16)
        entry.pack(side="left")
        entry.bind("<Return>",lambda _:self.apply())
        self.button("筛选",self.apply,bar=filters)
        self.count = tk.StringVar()
        ttk.Label(filters,textvariable=self.count).pack(side="left",padx=6)
        cols = ("指数","环境","组合",*model.PERIODS)
        grid = ttk.Frame(self)
        grid.pack(fill="x")
        self.gridlist = ttk.Treeview(grid,columns=cols,show="headings",height=6,selectmode="browse")
        for col in cols:
            self.gridlist.heading(col,text=col)
            self.gridlist.column(col,width=300 if col=="组合" else 86,minwidth=56,
                                 anchor="w" if col=="组合" else "center")
        scroll = ttk.Scrollbar(grid,command=self.gridlist.yview)
        scroll.pack(side="right",fill="y")
        self.gridlist.configure(yscrollcommand=scroll.set)
        self.gridlist.pack(fill="x")
        self.gridlist.bind("<<TreeviewSelect>>",self.choose)
        self.note = tk.StringVar()
        ttk.Label(self,textvariable=self.note,foreground="#096778").pack(anchor="w",pady=3)
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both",expand=True)
        self.overview = Overview(self.tabs,self)
        self.review_page = ttk.Frame(self.tabs)
        self.detail_page = ttk.Frame(self.tabs)
        self.source = ScrolledText(self.tabs,wrap="none",height=3,font=("Consolas",10))
        for tab,title in ((self.overview,"四指数收益"),(self.overview.stats,"分段绩效"),
                          (self.review_page,"持仓开平图"),(self.detail_page,"交易与决策"),(self.source,"冻结参数与源码")):
            self.tabs.add(tab,text=title)
        row = ttk.Frame(self.detail_page)
        row.pack(fill="x")
        self.kind = ttk.Combobox(row,state="readonly",width=14)
        self.kind.pack(side="left")
        self.kind.bind("<<ComboboxSelected>>",self.rows)
        self.query = ttk.Entry(row,width=24)
        self.query.pack(side="left",padx=6)
        self.query.bind("<Return>",self.rows)
        self.button("按日期或分钟筛选",self.rows,bar=row)
        self.detail_label = tk.StringVar()
        ttk.Label(row,textvariable=self.detail_label).pack(side="left")
        self.tree = table(self.detail_page)
        self.tabs.bind("<<NotebookTabChanged>>",self.open_tab)
        self.scan()

    def close(self):
        if self.busy:
            self.notice.set("请等待本次读取结束")
            return
        self.clear()
        self.studio.results = None
        self.winfo_toplevel().destroy()

    def clear(self):
        if self.review is not None:
            if self.review.pending_draw is not None:
                self.review.after_cancel(self.review.pending_draw)
            if self.review.popup is not None and self.review.popup.winfo_exists():
                self.review.popup.destroy()
            self.review.destroy()
            self.review = None
        self.loaded = self.payload = None
        self.tree.configure(columns=())
        self.kind.set("")
        self.kind.configure(values=[])
        self.tree.delete(*self.tree.get_children())
        self.detail_label.set("")
        self.tabs.select(self.overview)
        self.notice.set("超额单位为百分点。开发后包含训练剩余、验证和留出。筛选依据仅为冻结时的开发段结果。")

    def open_workbench(self):
        if not self.current:
            raise ValueError("请先选择冻结记录")
        ref = self.overview.choices.get(self.overview.pick.get())
        r = self.package.by_id[ref.name if ref else self.current]
        spec = model.local_spec(r)
        page = self.studio.workbench
        if page.busy:
            raise ValueError("请等待工作台回测完成")
        if page.replace_text(spec.source):
            for k,v in r["params"].items():
                page.fields[k].set(str(v))
            page.product.set(page.products([r["p"]])[0])
            page.mode.set(r["m"])
            page.scope.set("自选日期")
            page.first.set(r["first"])
            page.last_day.set(r["last"])
            page.dates()
            page.run_settings()
            page.tabs.select(page.config)
            page.master.select(page)
            self.close()

    def browse(self):
        file = filedialog.askopenfilename(parent=self,filetypes=[("人工成果包","*.zip")])
        if file:
            self.import_file(file)

    def import_file(self,file):
        root = self.root_path()
        self.start(lambda progress:model.install(root,file,progress),lambda package:self.scan(package))

    def scan(self,focus=None):
        if self.busy:
            return
        self.folder = model.directory(self.root_path())
        self.paths = sorted(self.folder.glob("*.zip"),key=lambda p:p.stat().st_mtime,reverse=True)
        self.files.configure(values=[p.stem for p in self.paths])
        if self.paths:
            self.files.current(self.paths.index(focus.path) if focus and focus.path in self.paths else 0)
            self.reload()
        else:
            self.files.set("")
            self.package = None
            self.apply()
            self.notice.set("请导入可信的成果 ZIP，或复制到 "+str(self.folder)+" 后刷新。")

    def reload(self):
        if self.busy:
            return
        self.package = None
        try:
            self.package = model.Package(self.paths[self.files.current()])
        except Exception as exc:
            self.apply()
            self.notice.set("读取失败 · "+str(exc))
            return
        self.apply()

    def apply(self):
        if self.busy:
            return
        self.current = None
        self.clear()
        self.note.set("")
        self.overview.load(None,None)
        put(self.source,"")
        tree = self.gridlist
        tree.delete(*tree.get_children())
        self.count.set("")
        if not self.package:
            return
        metric = METRICS[self.metric.get()]
        def fmt(v):
            if v is None:
                return "缺数据"
            if metric=="fees":
                return f"{v:,.0f}"
            if metric=="excess":
                return f"{100*v:+.3f}"
            return f"{v:.3%}"
        for r in self.package.rows:
            p,m = r["p"],r["m"]
            if self.universe.current() and p!=self.universe.get():
                continue
            if self.mode.get() in ev.MODES and m!=self.mode.get():
                continue
            if self.winners.current()==0 and not r["devwin"]:
                continue
            original = r["t"].startswith("legacy_")
            if self.category.current() and original!=(self.category.get()=="原版"):
                continue
            label = ("原版 · "+r["n"]) if original else r["name"]
            if self.search.get().strip().lower() not in " ".join([label,r["name"],r["n"],r["t"]]).lower():
                continue
            values = [fmt(r["stats"][key][metric]) for key in model.PERIODS]
            tree.insert("","end",iid=r["record"],values=(p,m,label,*values))
        items = tree.get_children()
        self.count.set(f"{len(items)} 条")
        if items:
            tree.selection_set(items[0])

    def choose(self,*_):
        ids = self.gridlist.selection()
        if self.busy or not ids or self.current==ids[0]:
            return
        self.clear()
        self.current = ids[0]
        r = self.package.by_id[self.current]
        try:
            rows,data,source = self.package.group(self.current)
            self.overview.load(self.root_path(),SimpleNamespace(meta={"name":r["name"],"products":list(rows)}),frozen=(rows,data))
            self.overview.pick.set(r["p"]+" "+r["m"])
            put(self.source,describe(source,r["params"]))
            self.note.set(f"{r['name']}    {r['first']} 至 {r['last']}    ETF 折算缺失 {len(r['missing'])} 日")
        except Exception as exc:
            self.current = None
            self.overview.load(None,None)
            put(self.source,"")
            self.note.set("读取失败 · "+str(exc))

    def open_tab(self,*_):
        tab = self.tabs.select()
        if self.busy or tab not in (str(self.review_page),str(self.detail_page)):
            return
        ref = self.overview.choices.get(self.overview.pick.get())
        if not self.current or not ref:
            self.tabs.select(self.overview)
            self.notice.set("请先选择一条记录和对应指数")
            return
        if ref.name!=self.loaded:
            self.tabs.select(self.overview)
            try:
                self.overview.open(tab==str(self.detail_page))
            except ValueError as exc:
                self.notice.set(str(exc))

    def open_archive(self,path,title,details):
        if self.busy:
            return
        package = self.package
        rid = path.name
        if self.loaded==rid:
            self.tabs.select(self.detail_page if details else self.review_page)
            return
        def done(payload):
            self.clear()
            self.loaded,self.payload = rid,payload
            self.overview.pick.set(package.by_id[rid]["p"]+" "+package.by_id[rid]["m"])
            out,review = payload
            self.kind.configure(values=list(out))
            self.kind.set("成交")
            self.query.delete(0,"end")
            self.rows()
            self.review = Review(self.review_page)
            self.review.pack(fill="both",expand=True)
            self.review.load(out,review)
            self.tabs.select(self.detail_page if details else self.review_page)
            self.notice.set(title+" · 人工冻结回放，开平图及明细已载入")
        def retrieve(progress):
            progress("读取成交、持仓和分钟决策")
            return package.detail(rid)
        self.start(retrieve,done)

    def start(self,task,done):
        self.gridlist.configure(selectmode="none")
        self.switch_boxes("disabled")
        # Reclaim detached Tk variable cycles on the UI thread before parquet I/O.
        gc.collect()
        super().start(task,done)

    def enable(self):
        self.gridlist.configure(selectmode="browse")
        self.switch_boxes("readonly")

    def switch_boxes(self,state):
        for box in (self.files,self.universe,self.mode,self.category,self.winners,self.metric,self.overview.pick):
            box.configure(state=state)

    def rows(self,*_):
        if not self.payload:
            return
        frame = self.payload[0][self.kind.get()]
        if self.query.get().strip() and "日期" in frame:
            key = frame.日期.astype(str)
            for col in ("时间","分钟","开始"):
                if col in frame:
                    key = key+" "+frame[col].astype(str)
                    break
            frame = frame[key.str.contains(self.query.get().strip(),regex=False)]
        show(self.tree,frame)
        self.detail_label.set(f"共 {len(frame)} 行，最多展示前 2000 行")
