"""Two task groups; old panels remain reachable from the tools menu."""
import tkinter as tk
from tkinter import ttk
import pandas as pd
from . import research
from .basis import PRODUCTS
from .strategy_ui import Panel,table,show


class Navigation(tk.Frame):
    def __init__(self,root,title):
        super().__init__(root,bg="#eff4fa")
        self.rail = tk.Frame(self,bg="#132f49",width=158)
        self.rail.pack(side="left",fill="y")
        self.rail.pack_propagate(False)
        self.active = None
        self.title = title
        self.pages = {}
        self.tools = tk.Menubutton(self.rail,text="其他工具    ▾",bg="#132f49",fg="#d2e3ef",
                                   font=("Microsoft YaHei UI",10),anchor="w",padx=18,pady=9)
        self.menu = tk.Menu(self.tools,tearoff=False)
        self.tools.configure(menu=self.menu)
        self.tools.pack(side="bottom",fill="x")

    def group(self,label):
        tk.Label(self.rail,text=label,bg="#132f49",fg="#84bbcc",anchor="w",
                 font=("Microsoft YaHei UI",10,"bold"),padx=17,pady=9).pack(fill="x",pady=(7,1))

    def add(self,page,text,action=None,tool=False):
        def choose():
            self.select(page)
            if action:
                action()
        if tool:
            self.menu.add_command(label=text,command=choose)
            button = None
        else:
            button = tk.Button(self.rail,text=text,anchor="w",padx=13,pady=7,font=("Microsoft YaHei UI",10),
                fg="#e6f0fa",bg="#132f49",relief="flat",bd=0,activebackground="#235577",
                activeforeground="white",cursor="hand2",command=choose)
            button.pack(fill="x",padx=7,pady=1)
        self.pages[page] = text,button
        if self.active is None:
            self.select(page)

    def select(self,page=None):
        if page is None:
            return str(self.active)
        if self.active is not None:
            old = self.pages[self.active][1]
            if old:
                old.configure(bg="#132f49")
            self.active.pack_forget()
        self.active = page
        title,button = self.pages[page]
        if button:
            button.configure(bg="#126b82")
        self.title.set(title)
        page.pack(fill="both",expand=True,padx=9,pady=6)


FIELDS = {
    "trade_date":("交易日","日"),"minute_end":("上海时间，分钟收盘标签","分钟"),
    "product":("品种","代码"),"slot":("当月、次月、近季、远季","00–03"),
    "series":("连续档位","代码"),"contract":("实际期货","合约"),"expiry":("到期日","日"),
    "remaining_days":("剩余期限","自然日"),"index":("指数","代码"),"etf":("基金","代码"),
    "index_close":("指数收盘","点"),"future_close":("期货收盘","点"),"etf_close":("ETF 收盘","元"),
    "etf_volume_shares":("ETF 同分钟各档共享，不累加","份"),"future_volume":("该合约成交量","手"),
    "anchor_date":("换算基准日","日"),"index_anchor_close":("基准日收盘","点"),
    "etf_unit_nav":("基准日单位净值","元"),"etf_scale":("ETF 折算系数","点/元"),
    "etf_spot_points":("ETF 折算现货","点"),"index_basis_points":("期货减指数","点"),
    "etf_basis_points":("期货减折算现货","点"),"index_annualized_pct":("指数年化基差","%"),
    "etf_annualized_pct":("ETF 年化基差","%")}


def preview(root,product,day,slot):
    if not day:
        days = research.local_days(root,product)
        if not days:
            raise ValueError("当前指数没有行情，请先下载")
        day = days[-1]
    from datetime import date
    day = date.fromisoformat(day).isoformat()
    part = None if slot=="全部" else slot
    data = research.read_minutes(root,product,day,day,part)
    if data.empty:
        raise ValueError("当天没有可用数据")
    info = []
    for k in data:
        name,unit = FIELDS.get(k,(k,"—"))
        timing = "基准日数据发布后" if k in ("anchor_date","index_anchor_close","etf_unit_nav","etf_scale") else "当分钟结束后使用"
        info.append(dict(字段=k,含义=name,单位=unit,类型=str(data[k].dtype),空值数=data[k].isna().sum(),可用时点=timing))
    return data,pd.DataFrame(info),day


class DataView(Panel):
    def __init__(self,parent,directory):
        super().__init__(parent,directory)
        self.product = ttk.Combobox(self.bar,values=list(PRODUCTS),state="readonly",width=6)
        self.product.current(0)
        self.product.pack(side="left")
        self.date = ttk.Entry(self.bar,width=15)
        self.date.pack(side="left",padx=6)
        self.slot = ttk.Combobox(self.bar,values=["全部","00","01","02","03"],state="readonly",width=6)
        self.slot.current(0)
        self.slot.pack(side="left")
        self.button("读取本地行情",self.read,"Primary.TButton")
        self.button("复制 Python 示例",self.copy)
        self.notice.set("日期用 YYYY-MM-DD，留空显示最近交易日。每分钟每档一行，ETF 成交量不要跨档相加。")
        tabs = ttk.Notebook(self)
        tabs.pack(fill="both",expand=True)
        self.grids = []
        for label in ("原始数据","字段与单位"):
            page = ttk.Frame(tabs)
            tabs.add(page,text=label)
            self.grids.append(table(page))
        self.example = tk.Text(tabs,wrap="word",padx=16,pady=12,font=("Consolas",11))
        tabs.add(self.example,text="Python 读取")
        self.snippet = ""

    def read(self):
        root,p,d,k = self.root_path(),self.product.get(),self.date.get().strip(),self.slot.get()
        def done(result):
            data,info,date = result
            for grid,frame in zip(self.grids,(data,info)):
                show(grid,frame)
                for col in frame:
                    grid.column(col,width=max(158,11*len(col)+25,242 if col in ("minute_end","含义") else 0))
            self.snippet = ("from minute_etf_basis.research import read_minutes\n"
                            f"data = read_minutes({str(root)!r}, {p!r}, {date!r}, {date!r}, {None if k=='全部' else k!r})\n"
                            "print(data.head())\n")
            self.example.configure(state="normal")
            self.example.delete("1.0","end")
            self.example.insert("1.0",self.snippet)
            self.example.configure(state="disabled")
            self.notice.set(f"{p}  {date}  {k} · {len(data)} 行 · Parquet  {research._path(root,p,date[:7])}")
        self.start(lambda _:preview(root,p,d,k),done)

    def copy(self):
        if self.snippet:
            self.clipboard_clear()
            self.clipboard_append(self.snippet)
            self.notice.set("已复制上次预览对应的 Python 代码")
        else:
            self.notice.set("请先读取本地行情")
