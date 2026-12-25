"""Linked, read-only views of the archived human evaluations."""
from bisect import bisect_left
from itertools import groupby
import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

from . import evaluation as ev
from ..basis import PRODUCTS

COLORS = ("#1065bb","#ce6207","#546476")
BANDS = {"训练前":"#f3f4f6","训练":"#e6f0fa","开发":"#e6f0fa","训练剩余":"#eff4fb",
         "验证":"#e0f4ed","留出":"#fff0db"}


def pct(v):
    return "—" if v is None else f"{v:.2%}"


class Overview(ttk.Frame):
    def __init__(self,parent,studio):
        super().__init__(parent)
        self.studio = studio
        self.data,self.rows,self.days,self.plots = {},{},[],{}
        self.choices = {}
        self.zoom = None
        self.focus_product = None
        tools = ttk.Frame(self)
        tools.pack(fill="x")
        for color,name in zip(COLORS,("窗口","理想","最远月理论贴水")):
            tk.Label(tools,text="━ "+name,fg=color).pack(side="left")
        self.scale_label = ttk.Label(tools)
        self.scale_label.pack(side="left",padx=6)
        self.pick = ttk.Combobox(tools,state="readonly",width=15)
        self.pick.pack(side="left")
        studio.button("持仓开平图",lambda:self.open(False),bar=tools)
        studio.button("交易与决策",lambda:self.open(True),bar=tools)
        self.status = tk.StringVar()
        ttk.Label(self,textvariable=self.status).pack(fill="x")
        self.gridbox = box = ttk.Frame(self)
        box.pack(fill="both",expand=True)
        for i in range(2):
            box.columnconfigure(i,weight=1,uniform="c")
            box.rowconfigure(i,weight=1,uniform="r")
        self.charts = {}
        for i,p in enumerate(ev.NAMES):
            c = self.charts[p] = tk.Canvas(box,width=1,height=1,background="white",highlightthickness=0)
            c.grid(row=i//2,column=i%2,sticky="nsew",padx=2,pady=2)
            c.bind("<Configure>",lambda e,k=p:self.draw(k))
            c.bind("<Motion>",lambda e,k=p:self.cursor(e,k))
            c.bind("<Leave>",lambda e:self.clear_cursor())
            c.bind("<Button-1>",lambda e,k=p:self.select(k))
            c.bind("<Double-1>",lambda e,k=p:self.expand(k))
            c.bind("<MouseWheel>",lambda e,k=p:self.wheel(e,k))
        self.stats = ScrolledText(parent,wrap="none",font=("Consolas",10))

    def load(self,root,spec,*,frozen=None):
        self.root,self.spec = root,spec
        label = "额度复利" if frozen is not None else "固定额度累计收益"
        self.scale_label.configure(text=label+" · 双击放大 / 返回 · 滚轮缩放")
        self.rows,self.data,self.plots,self.days = {},{},{},[]
        self.zoom = None
        if self.focus_product:
            self.expand(self.focus_product)
        lines,choices = [],{}
        if frozen is not None:
            self.rows,self.data = frozen
        elif spec and spec.output=="target":
            self.rows = ev.read_report(root,spec)
            self.data = ev.curves(root,spec,self.rows)
        all_days = set()
        for p,name in ev.NAMES.items():
            row = self.rows.get(p,{})
            lines.append(f"\n{name} {p}   {row.get('状态',row.get('来源','待回放'))}   {row.get('参数','')}")
            if "引擎" in row:
                lines.append(f"引擎 {row['引擎'][:12]}   分红 {row['分红']}")
            for j,mode in enumerate(ev.MODES):
                if (p,mode) not in self.data:
                    lines.append(mode+"  "+row.get(mode,{}).get("error","未生成"))
                    continue
                path,d,spans = self.data[p,mode]
                choices[p+" "+mode] = path
                all_days.update(d.日期)
                plot = self.plots.setdefault(p,dict(curves={},spans=spans))
                values = ((1+d.额度收益率).cumprod()-1 if frozen is not None else
                          d.净损益.cumsum()/d.额度本金.iloc[0])
                plot["curves"][j] = dict(zip(d.日期,values))
                if d.理论贴水收益率.notna().all():
                    plot["curves"][2] = dict(zip(d.日期,d.理论贴水收益率.cumsum()))
                lines.append(mode+"  "+path.name)
                if frozen is not None:
                    from .results import split_metrics
                    for key,r in split_metrics(d,spans,row["开发"]).items():
                        diff = "—" if r["excess"] is None else f"{r['excess']*100:+.3f} 个百分点"
                        lines.append(f"  {key}  {r['first']} 至 {r['last']}  {r['days']} 天  策略年化 {pct(r['annual'])}"
                                     f"  基准 {pct(r['benchmark'])}  超额 {diff}  回撤 {pct(r['drawdown'])}"
                                     f"  手续费 {r['fees']:,.0f} 元  平均峰值占用 {pct(r['usage'])}")
                    continue
                for metrics in ev.summarize(d,spans,row.get("开发")):
                    lines.append("  ".join(f"{k} {pct(v) if k in ('固定收益','固定年化','固定回撤','复利收益','理论贴水') else f'{v:,.2f}' if k.endswith('元') else v}" for k,v in metrics.items()))
        self.choices = choices
        self.pick.configure(values=list(choices))
        self.pick.set(next(iter(choices),""))
        self.days = sorted(all_days)
        self.stats.configure(state="normal")
        self.stats.delete("1.0","end")
        heading = ("策略按额度日收益复利，最远月基准按日累加，均按 252 日年化。" if frozen is not None
                   else "固定收益按累计净损益 / 初始额度，复利收益按日连乘。")
        self.stats.insert("end",heading+"分段只重置统计，不重置持仓。\n"+"\n".join(lines))
        self.stats.configure(state="disabled")
        self.status.set("已归档的人工回放 · 详见分段绩效，行情更新后请补算" if choices else "选择已审阅的策略，点击「四指数回放」生成结果")
        if frozen is not None:
            self.status.set("冻结回放 · 仅供人工复核 · 分段不重置持仓")
        self.redraw()

    def open(self,details):
        path = self.choices.get(self.pick.get())
        if not path:
            raise ValueError("请先选择已完成的回放")
        if self.root!=self.studio.root_path():
            raise ValueError("行情目录已变化，请刷新")
        self.studio.open_archive(path,self.spec.meta["name"]+" · "+self.pick.get(),details)

    def select(self,p):
        self.pick.set("")
        for mode in ev.MODES:
            if p+" "+mode in self.choices:
                self.pick.set(p+" "+mode)
                break

    def expand(self,p):
        self.focus_product = None if self.focus_product else p
        self.zoom = None
        for i,(k,c) in enumerate(self.charts.items()):
            c.grid_remove()
            if not self.focus_product:
                c.grid(row=i//2,column=i%2,rowspan=1,columnspan=1)
            elif k==p:
                c.grid(row=0,column=0,rowspan=2,columnspan=2)
        self.redraw()

    def redraw(self):
        for p in self.charts:
            self.draw(p)

    def visible(self):
        return self.days[slice(*self.zoom)] if self.zoom else self.days

    def index(self,c,x):
        return round(min(1,max(0,(x-58)/max(1,c.winfo_width()-73)))*(len(self.visible())-1))

    def wheel(self,e,p):
        if not self.days:
            return
        old = self.visible()
        n = min(len(self.days),max(10,round(len(old)*(.7 if e.delta>0 else 1/.7))))
        i = self.index(self.charts[p],e.x)
        left = bisect_left(self.days,old[i])-round(i*n/len(old))
        left = max(0,min(left,len(self.days)-n))
        self.zoom = (left,left+n) if n<len(self.days) else None
        self.redraw()

    def clear_cursor(self):
        for c in self.charts.values():
            c.delete("cursor")

    def cursor(self,e,p):
        days = self.visible()
        if not days or p not in self.plots:
            return
        self.clear_cursor()
        i = self.index(self.charts[p],e.x)
        day = days[i]
        plot = self.plots[p]
        self.status.set(f"{p}  {day}  "+ev.phase(day,plot["spans"],self.rows[p].get("开发"))+"   "+
                        "    ".join(label+" "+pct(plot["curves"].get(j,{}).get(day))
                                    for j,label in enumerate(("窗口","理想","理论贴水"))))
        for k,c in self.charts.items():
            if k in self.plots:
                x = 58+i*(c.winfo_width()-73)/max(1,len(days)-1)
                c.create_line(x,26,x,c.winfo_height()-19,fill="#45586c",dash=(3,3),tags="cursor")

    def draw(self,p):
        c = self.charts[p]
        c.delete("all")
        w,h = c.winfo_width(),c.winfo_height()
        if w<160 or h<85:
            return
        row = self.rows.get(p,{})
        title = f"{ev.NAMES[p]}   {PRODUCTS[p][1][:6]} + {p}"
        c.create_text(9,12,text=title,anchor="w",fill="#19324b",font=("Microsoft YaHei UI",10,"bold"))
        if p not in self.plots:
            msg = row.get("状态") or ("回放失败 · 见分段绩效" if row else "尚未回放")
            if self.spec and p not in self.spec.meta["products"]:
                msg = "策略未声明该品种"
            c.create_text(w/2,h/2,text=msg,width=w-30,fill="#65758a")
            return
        plot,days = self.plots[p],self.visible()
        curves = plot["curves"]
        missing = [name for j,name in enumerate(("窗口","理想","基准")) if j not in curves]
        if missing:
            c.create_text(w-7,12,anchor="e",text="缺 "+"、".join(missing),fill="#af4923")
        vals = [0]+[s[d] for s in curves.values() for d in days if d in s]
        low,high = min(vals),max(vals)
        pad = max(.0001,(high-low)*.08)
        low,high = low-pad,high+pad
        bottom = h-20
        dx = (w-73)/max(1,len(days)-1)
        def x(i): return 58+dx*i
        def y(v): return bottom-(bottom-42)*(v-low)/(high-low)
        phases = [ev.phase(d,plot["spans"],row.get("开发")) for d in days]
        i = 0
        for label,g in groupby(phases):
            j = i+len(list(g))
            a,b = max(58,x(i-.5)),min(w-15,x(j-.5))
            c.create_rectangle(a,26,b,bottom,fill=BANDS[label],outline="")
            if b-a>len(label)*13:
                c.create_text((a+b)/2,33,text=label,fill="#45586c")
            i = j
        for v in (high,0,low):
            c.create_line(58,y(v),w-15,y(v),fill="#c8d2dd")
            c.create_text(54,y(v),anchor="e",text=f"{v:.1%}",fill="#566779")
        for j in (2,1,0):
            s = curves.get(j,{})
            pts = [(x(i),y(s[d])) for i,d in enumerate(days) if d in s]
            if len(pts)>1:
                c.create_line(*pts,fill=COLORS[j],width=2,dash=(5,3) if j==2 else ())
            if pts:
                a,b = pts[-1]
                c.create_oval(a-2,b-2,a+2,b+2,fill=COLORS[j],outline="")
        for a,d,anchor in ((58,days[0],"w"),(w-15,days[-1],"e")):
            c.create_text(a,h-10,text=d,anchor=anchor,fill="#566779")
