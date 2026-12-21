"""Execution-minute index basis and actual-contract FIFO review."""
from collections import defaultdict, deque
import tkinter as tk
from tkinter import ttk

import numpy as np
import pandas as pd

from .execution import MULTIPLIER
from .research import read_minutes
from .signals import ETF


def prepare(root, result):
    fills = result["成交"]
    futures = fills.loc[~fills.实际标的.isin(ETF)].copy()
    days = result["每日"].日期
    curves = {}
    review = result.get("分位复核")
    products = futures.实际标的.str[:2].unique() if review is None else [result["初步信号"].期货.iloc[0][:2]]
    for product in products:
        raw = read_minutes(root,product,days.iloc[0],days.iloc[-1],"00" if review is not None else None,
                           columns=["minute_end","contract","index_basis_points","index_annualized_pct"])
        raw["合约"] = raw.contract.str.removesuffix(".CFE")
        if review is None:
            raw = raw.loc[raw.合约.isin(futures.实际标的.unique())]
        else:
            mapping = raw.set_index(raw.minute_end.dt.strftime("%Y-%m-%d %H:%M")).合约
            time = review.日期+" "+review.时间
            review["实际合约"] = time.map(mapping)
            signed = futures.数量.where(futures.方向.str.startswith("买"),-futures.数量)
            delta = signed.groupby(futures.日期+" "+futures.分钟).sum()
            review["成交后手数"] = time.map(delta).fillna(0).cumsum().astype(int)
            actions = result["决策"]
            if not actions.empty:
                result["分位复核"] = review.merge(actions[["日期","时间","处理"]],how="left",on=["日期","时间"])
        for code, part in raw.groupby("合约"):
            series = part.sort_values("minute_end").set_index("minute_end")
            curves[code] = series[["index_basis_points","index_annualized_pct"]]
    points = []
    for code, t in zip(futures.实际标的, futures.日期+" "+futures.分钟):
        series = curves[code]
        stamp = pd.Timestamp(t, tz=series.index.tz)
        points.append((stamp,*series.loc[stamp].tolist()))
    futures["时刻"] = [p[0] for p in points]
    futures["绝对基差点"] = [p[1] for p in points]
    futures["年化基差%"] = [p[2] for p in points]
    for k in ("绝对基差点","年化基差%"):
        fills[k] = futures[k]
    result["开平基差"] = match(futures, paired_cash(fills),result["分红"])
    return curves, futures


def paired_cash(fills):
    """Allocate ETF cash only for unambiguous single-future execution groups."""
    result = {}
    for key, group in fills.groupby("组键"):
        spot = group.实际标的.isin(ETF)
        a,b = group.loc[spot],group.loc[~spot]
        if a.实际标的.nunique()!=1 or b.实际标的.nunique()!=1 or b.方向.nunique()!=1:
            continue
        etf,code = a.实际标的.iloc[0],b.实际标的.iloc[0]
        if ETF[etf] != code[:2] or a.方向.nunique()!=1:
            continue
        sign = 1 if a.方向.iloc[0]=="卖出" else -1
        if (sign==1) != b.方向.iloc[0].startswith("买"):
            continue
        cash = (sign*a.成交额-a.手续费-a.印花税).sum()
        result[key] = etf, sign*int(a.数量.sum()), int(b.数量.sum()), cash
    return result


def match(futures, cash, dividends):
    queues = defaultdict(deque)
    rows = []
    def record(a,b,n):
        code = a.实际标的
        row = dict(实际合约=code,方向=a.方向,手数=n,开仓时间=str(a.时刻)[:16],
                   开仓基差点=a.绝对基差点,开仓年化百分比=a["年化基差%"],开仓组=a.组键)
        if b is not None:
            change = b.绝对基差点-a.绝对基差点
            profit = (b.成交价-a.成交价)*(1 if a.方向=="买开" else -1)*MULTIPLIER[code[:2]]
            cost = sum((x.手续费+x.印花税)/x.数量 for x in (a,b))
            if a.组键 in cash and b.组键 in cash:
                etf,q,lots,opened = cash[a.组键]
                other,r,closed,received = cash[b.组键]
                if etf==other and q*closed == -r*lots:
                    ex = dividends.loc[(dividends.ETF==etf) & (dividends.除息日>a.日期)
                                       & (dividends.除息日<=b.日期),"每份分红"].sum()
                    row["双腿净损益元"] = n*(profit-cost+(opened-q*ex)/lots+received/closed)
            row.update(平仓时间=str(b.时刻)[:16],平仓基差点=b.绝对基差点,平仓年化百分比=b["年化基差%"],
                       变化点=change,年化变化百分点=b["年化基差%"]-a["年化基差%"],
                       期货净损益元=n*(profit-cost),平仓组=b.组键)
        else:
            row.update(平仓时间="未平")
        rows.append(row)
    for _,r in futures.iterrows():
        buy = r.方向.startswith("买")
        if r.方向.endswith("开"):
            queues[r.实际标的,buy].append([r,r.数量])
            continue
        q = queues[r.实际标的,not buy]
        remaining = r.数量
        while remaining:
            a,size = q[0]
            n = min(remaining,size)
            record(a,r,n)
            remaining -= n
            q[0][1] -= n
            if not q[0][1]:
                q.popleft()
    for q in queues.values():
        for r,n in q:
            record(r,None,n)
    frame = pd.DataFrame(rows)
    columns = ["实际合约","方向","手数","开仓时间","开仓基差点","开仓年化百分比","平仓时间",
               "平仓基差点","平仓年化百分比","变化点","年化变化百分点","双腿净损益元","期货净损益元","开仓组","平仓组"]
    return frame.reindex(columns=columns)


class Review(ttk.Frame):
    def __init__(self,parent):
        super().__init__(parent)
        self.bar = bar = ttk.Frame(self)
        bar.pack(fill="x")
        self.code = ttk.Combobox(bar,width=12,state="readonly")
        self.code.pack(side="left")
        self.code.bind("<<ComboboxSelected>>",self.select_code)
        self.day = ttk.Combobox(bar,width=11,state="readonly")
        self.day.pack(side="left",padx=3)
        self.day.bind("<<ComboboxSelected>>",self.draw)
        self.mode = tk.IntVar(value=1)
        for i,label in enumerate(("绝对基差（点）","年化基差（%）")):
            ttk.Radiobutton(bar,text=label,value=i,variable=self.mode,command=self.draw).pack(side="left",padx=5)
        ttk.Label(self,text="▲ 开仓    ▼ 平仓    ·    下图为同一时段的底仓净值").pack(anchor="w")
        self.info = tk.StringVar()
        ttk.Label(self,textvariable=self.info,wraplength=740).pack(anchor="w",pady=4)
        self.canvas = c = tk.Canvas(self,background="white",highlightthickness=0)
        c.pack(fill="both",expand=True)
        c.bind("<Configure>",self.draw)
        c.bind("<Motion>",self.hover)
        c.bind("<Leave>",lambda _: c.delete("cursor"))
        self.curves = {}

    def load(self, result, review):
        self.curves, self.fills = review
        self.daily = result["每日"].set_index("日期").额度净值
        self.ranks = result.get("分位复核")
        if self.ranks is not None:
            self.ranks = self.ranks.set_index(["日期","时间"])
        self.basis = result["参数"].iloc[0].get("分位口径","index")
        self.code.configure(values=list(self.curves))
        self.code.set(next(iter(self.curves),""))
        self.select_code()

    def select_code(self,*_):
        if self.curves:
            days = self.curves[self.code.get()].index.strftime("%Y-%m-%d").unique()
            self.day.configure(values=["全部日期",*days])
            self.day.set("全部日期")
        self.draw()

    def draw(self,*_):
        c = self.canvas
        c.delete("all")
        self.markers = []
        self.scale = None
        if not self.curves:
            self.info.set("暂无期货成交")
            return
        self.info.set("悬停查看成交时间、方向、数量和当日净值")
        code = self.code.get()
        s = self.curves[code].iloc[:,self.mode.get()]
        if self.day.get()!="全部日期":
            s = s.loc[self.day.get()]
        right, h = c.winfo_width()-23, c.winfo_height()-28
        if right<180 or h<110:
            return
        self.series = s
        self.scale = (right-80)/max(1,len(s)-1)
        x = lambda i: 80+i*self.scale
        def plot(values,top,bottom,color):
            a = np.asarray(values,dtype=float)
            valid = np.isfinite(a)
            if not valid.any():
                c.create_text(90,top+12,text="无有效数据",anchor="w")
                return lambda v: top
            low,high = a[valid].min(),a[valid].max()
            pad = (high-low)*.07 or .001
            y = lambda v: top+(high+pad-v)/(high-low+2*pad)*(bottom-top)
            for v in np.unique([low,high]):
                c.create_text(73,y(v),text=f"{v:.4f}",anchor="e",fill="#536779")
                c.create_line(80,y(v),right,y(v),fill="#e3ecf1")
            indices = np.flatnonzero(valid)
            for run in np.split(indices,np.where(np.diff(indices)>1)[0]+1):
                if len(run)>1:
                    c.create_line(*[(x(i),y(a[i])) for i in run],fill=color,width=1.4)
                else:
                    i = run[0]
                    c.create_oval(x(i)-1,y(a[i])-1,x(i)+1,y(a[i])+1,fill=color)
            return y
        y = plot(s,14,h*.69,"#4e719b")
        self.nav = self.daily.reindex(s.index.strftime("%Y-%m-%d")).to_numpy()
        plot(self.nav,h*.76,h,"#197968")
        for stamp,group in self.fills.loc[self.fills.实际标的.eq(code)].groupby("时刻"):
            if stamp not in s.index:
                continue
            i = s.index.get_loc(stamp)
            if not np.isfinite(s.iloc[i]):
                continue
            a,b = x(i),y(s.iloc[i])
            for side,g in group.groupby("方向"):
                d = 1 if side.endswith("开") else -1
                c.create_polygon(a,b,a-5,b+10*d,a+5,b+10*d,fill="#087960" if d==1 else "#c45a22")
                self.markers.append((a,b+5*d,i,f"{side} {g.数量.sum()} 手 · 成交均价 {np.average(g.成交价,weights=g.数量):.2f}"))
        for i,anchor in ((0,"w"),(len(s)-1,"e")):
            c.create_text(x(i),h+14,text=s.index[i].strftime("%H:%M" if self.day.get()!="全部日期" else "%Y-%m-%d"),anchor=anchor)

    def hover(self,event):
        if not self.scale:
            return
        s = self.series
        i = max(0,min(len(s)-1,round((event.x-80)/self.scale)))
        near = [(abs(x-event.x)+abs(y-event.y),j,label) for x,y,j,label in self.markers
                if abs(x-event.x)<7 and abs(y-event.y)<11]
        label = ""
        if near:
            _,i,label = min(near)
        c = self.canvas
        c.delete("cursor")
        x = 80+i*self.scale
        c.create_line(x,0,x,c.winfo_height()-23,fill="#8598a9",dash=(3,3),tags="cursor")
        value = f"{s.iloc[i]:.3f}" if pd.notna(s.iloc[i]) else "缺值"
        if self.ranks is not None:
            key = (s.index[i].strftime("%Y-%m-%d"),s.index[i].strftime("%H:%M"))
            if key in self.ranks.index:
                row = self.ranks.loc[key]
                if pd.notna(row.get("处理")):
                    label += "  "+str(row.处理)
                label += f"  持仓 {row.成交后手数} 手"
                if pd.notna(row.开仓线):
                    basis = "ETF" if self.basis=="etf" else "指数"
                    label += f"  {basis}年化分位 {row['当前分位%']:.1f}%  低/高线 {row.开仓线:.2f}% / {row.平仓线:.2f}%"
        self.info.set(f"{s.index[i]:%Y-%m-%d %H:%M}   基差 {value}   当日净值 {self.nav[i]:.5f}   {label}")
