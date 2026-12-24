"""Intraday ETF inventory at decision time. No interpolation between bars."""
import tkinter as tk
from tkinter import ttk
import numpy as np
from .equity_view import BLUE, TEAL, GOLD, INK, DIM, RED


def open_positions(parent,frame,day):
    win = tk.Toplevel(parent)
    win.title("ETF 底仓使用率 · 分钟决策时点")
    win.geometry("1010x540")
    win.minsize(670,380)
    win.bind("<Escape>",lambda _:win.destroy())
    days = list(frame.日期.unique())
    bar = ttk.Frame(win,padding=9)
    bar.pack(fill="x")
    pick = ttk.Combobox(bar,values=days,state="readonly",width=13)
    pick.set(day if day in days else days[0])
    pick.pack(side="left")
    def move(n):
        pick.current(min(len(days)-1,max(0,pick.current()+n)))
        draw()
    for n,label in [(-1,"上一日"),(1,"下一日")]:
        ttk.Button(bar,text=label,command=lambda n=n:move(n)).pack(side="left",padx=3)
    ttk.Label(bar,text="实仓来自成交，预计包含未成交委托。目标为本分钟决策。").pack(side="right")
    c = tk.Canvas(win,bg="white",highlightthickness=0,width=1,height=1)
    c.pack(fill="both",expand=True,padx=10)
    info = tk.StringVar()
    tk.Label(win,textvariable=info,anchor="w",justify="left",fg=INK,height=3,padx=14).pack(fill="x")
    def draw(*_):
        data = frame[frame.日期==pick.get()]
        w,h = c.winfo_width(),c.winfo_height()
        if w<400 or h<160 or data.empty:
            return
        c.delete("all")
        def x(i): return 66+i*(w-108)/max(1,len(data)-1)
        top,bottom = 51,h-45
        def y(v): return bottom-v*(bottom-top)
        for v in np.linspace(0,1,6):
            c.create_line(66,y(v),w-42,y(v),fill="#e2ebf3")
            c.create_text(55,y(v),anchor="e",text=f"{v:.0%}",fill=DIM)
        for i in np.unique(np.linspace(0,len(data)-1,w//115,dtype=int)):
            c.create_text(x(i),h-19,text=data.时间.iloc[i],fill=DIM)
        for j,(label,color,dash) in enumerate([("实际仓位",TEAL,()),("预计仓位",GOLD,(6,3)),("目标仓位",BLUE,(2,4))]):
            c.create_text(66+132*j,22,text="━  "+label,anchor="w",fill=color)
            vals = data[label].to_numpy()
            coords = [(x(0),y(vals[0]))]
            for i in np.flatnonzero(np.diff(vals))+1:
                coords.extend([(x(i),y(vals[i-1])),(x(i),y(vals[i]))])
            coords.append((x(len(data)-1),y(vals[-1])))
            if not j:
                c.create_polygon((x(0),bottom),*coords,(x(len(data)-1),bottom),fill="#e2f5f0",outline="")
            c.create_line(*coords,fill=color,width=3 if not j else 2,dash=dash)
        def show(i):
            r = data.iloc[i]
            c.delete("cursor")
            c.create_line(x(i),top,x(i),bottom,dash=(3,3),fill=DIM,tags="cursor")
            c.create_text(w-34,22,text=f"{r.时间}   在途 {r.在途仓位:+.1%}",anchor="e",fill=RED if r.在途仓位<0 else TEAL,tags="cursor")
            info.set(f"{r.时间}    实际 {r.实际仓位:.1%}    预计 {r.预计仓位:.1%}    目标 {r.目标仓位:.1%}    在途 {r.在途笔数} 笔    冻结 {r.冻结份:,} 份    可卖 {r.可卖份:,} 份\n"
                     f"{r.信号} · {r.信号依据}   →   {r.决策}   ·   {r.执行}")
        c.bind("<Motion>",lambda e:show(round(max(0,min(1,(e.x-66)/(w-108)))*(len(data)-1))))
        show(0)
    c.bind("<Configure>",draw)
    pick.bind("<<ComboboxSelected>>",draw)
