"""Daily chart for both strategy and instruction replays."""
import tkinter as tk
from tkinter import ttk
import numpy as np
import pandas as pd

INK, DIM, BLUE, GOLD = "#142e48", "#546b80", "#1861bb", "#b17812"
TEAL, RED = "#007f79", "#ba493c"


def percent(v):
    return "—" if pd.isna(v) else f"{v:+.2%}"


class Equity(ttk.Frame):
    def __init__(self,parent,open_day,expanded=False):
        super().__init__(parent)
        self.open_day = open_day
        self.data = None
        self.raw = None
        self.zoom = None
        row = ttk.Frame(self)
        row.pack(fill="x")
        self.actual = tk.BooleanVar(value=False)
        ttk.Checkbutton(row,text="峰值占用收益",variable=self.actual,command=self.draw).pack(side="left")
        ttk.Button(row,text="全部日期",command=self.reset,width=9).pack(side="right")
        if not expanded:
            ttk.Button(row,text="放大",command=self.expand,width=6).pack(side="right")
        self.info = tk.StringVar()
        ttk.Label(row,textvariable=self.info).pack(side="left",padx=5)
        self.canvas = c = tk.Canvas(self,width=1,height=1,bg="white",highlightthickness=0)
        c.pack(fill="both",expand=True)
        c.bind("<Configure>",self.draw)
        c.bind("<Motion>",self.hover)
        c.bind("<Leave>",self.leave)
        c.bind("<MouseWheel>",self.wheel)
        c.bind("<Button-1>",self.click)

    def load(self,out):
        self.zoom = None
        self.canvas.delete("all")
        self.data = None
        self.raw = out
        self.info.set("")
        if not out:
            return
        d = out["每日"].reset_index(drop=True)
        self.data = d
        self.names = [("底仓复利","额度净值",BLUE),("远月基准","基准净值",GOLD),
                      ("上次","上次净值","#607893"),("峰值占用","实际净值","#7c57ac")]
        self.usage = None
        pos = out.get("组合")
        if pos is not None and "ETF份额使用率" in pos:
            use = pos.set_index("日期").ETF份额使用率.reindex(d.日期)
            if use.notna().all():
                self.usage = use.to_numpy(dtype=float)
        self.leave()
        self.draw()

    def expand(self):
        if self.data is None:
            return
        win = tk.Toplevel(self)
        win.title("累计收益与回撤 · Esc 返回")
        win.geometry("1140x680")
        win.bind("<Escape>",lambda _:win.destroy())
        def jump(day):
            win.destroy()
            self.open_day(day)
        chart = Equity(win,jump,True)
        chart.pack(fill="both",expand=True,padx=10,pady=8)
        chart.actual.set(self.actual.get())
        chart.load(self.raw)
        chart.zoom = self.zoom
        try:
            win.state("zoomed")
        except tk.TclError:
            pass

    def reset(self):
        self.zoom = None
        self.draw()

    def index(self,event):
        l,r = self.zoom or (0,len(self.data))
        return l+round((r-l-1)*max(0,min(1,(event.x-72)/max(1,self.canvas.winfo_width()-94))))

    def wheel(self,event):
        if self.data is None:
            return
        a,b = self.zoom or (0,len(self.data))
        n = min(len(self.data),max(5,round((b-a)*(.7 if event.delta>0 else 1/.7))))
        i = self.index(event)
        left = max(0,min(len(self.data)-n,i-round((i-a)*n/(b-a))))
        self.zoom = left,left+n
        self.draw()

    def click(self,event):
        if self.data is not None and event.y>50:
            self.open_day(self.data.日期.iloc[self.index(event)])

    def leave(self,*_):
        self.canvas.delete("cursor")
        self.info.set("滚轮缩放 · 点击交易日查看持仓及开平" if self.data is not None else "")

    def hover(self,event):
        if self.data is None or not self.axis:
            return
        i = self.index(event)
        row = self.data.iloc[i]
        x = self.axis(i)
        c = self.canvas
        c.delete("cursor")
        c.create_line(x,51,x,c.winfo_height()-24,fill="#587286",dash=(3,3),tags="cursor")
        text = [row.日期,"底仓 "+percent(row.额度净值-1),"回撤 "+percent(-row.额度回撤)]
        if "基准净值" in row:
            text.append("基准 "+percent(row.基准净值-1))
        if self.usage is not None:
            text.append(f"占用 {self.usage[i]:.1%}")
        if "上次净值" in row:
            text.append("上次 "+percent(row.上次净值-1))
        self.info.set("   ".join(text))

    def draw(self,*_):
        self.axis = None
        c = self.canvas
        c.delete("all")
        d = self.data
        w,h = c.winfo_width(),c.winfo_height()
        if d is None or w<300 or h<135:
            return
        a,b = self.zoom or (0,len(d))
        right = w-22
        def x(i): return 72+(right-72)*(i-a)/max(1,b-a-1)
        self.axis = x
        dd = -d.额度回撤.to_numpy()
        total = d.额度净值.iloc[-1]-1
        base = d.基准净值.iloc[-1]-1 if "基准净值" in d else None
        cards = [("累计收益",percent(total),BLUE),("最大回撤",percent(dd.min()),RED),
                 ("净损益",f"{d.净损益.sum()/10000:+,.2f} 万",TEAL),
                 ("超额","—" if base is None else percent(total-base),INK)]
        if w<560:
            cards.pop(2)
        for j,(label,v,color) in enumerate(cards):
            left = j*w/len(cards)
            c.create_rectangle(left,0,left+w/len(cards)-3,42,fill="#f0f5fa",outline="")
            c.create_rectangle(left,0,left+3,42,fill=color,outline="")
            c.create_text(left+10,11,text="全期"+label,anchor="w",fill=DIM,font=("Microsoft YaHei UI",8))
            c.create_text(left+10,29,text=v,anchor="w",fill=color,font=("Segoe UI",11,"bold"))
        lines = [(name,d[k].to_numpy()-1,color) for name,k,color in self.names
                 if k in d and (k!="实际净值" or self.actual.get())]
        def panel(top,bottom,items,area=None):
            vals = np.concatenate([v[a:b] for _,v,_ in items]+[np.array([0.])])
            lo,hi = np.nanmin(vals),np.nanmax(vals)
            if hi==lo:
                hi += .0001
            def y(v): return bottom-(v-lo)*(bottom-top)/(hi-lo)
            if area:
                v = items[0][1]
                points = [(x(i),y(v[i])) for i in range(a,b)]
                c.create_polygon((x(a),y(0)),*points,(x(b-1),y(0)),outline="",fill=area)
            ticks = np.linspace(lo,hi,4 if bottom-top>100 else 2)
            for v in ticks:
                c.create_line(72,y(v),right,y(v),fill="#dfe8f0")
                c.create_text(66,y(v),text=f"{v:.2%}",anchor="e",fill=DIM)
            if lo<0<hi:
                c.create_line(72,y(0),right,y(0),fill="#8095ad",dash=(4,3))
            for j,(name,v,color) in enumerate(items):
                c.create_text(72+j*min(110,(w-74)/len(items)),top-13,text="━  "+name,anchor="w",fill=color)
                pts = [(x(i),y(v[i])) for i in range(a,b)]
                if b-a>1:
                    c.create_line(*pts,width=2 if j else 2.5,fill=color,dash=(5,3) if j else ())
                u,t = pts[-1]
                c.create_oval(u-3,t-3,u+3,t+3,fill=color,outline="white")
        bottom = h-26
        use = self.usage is not None and h>=310
        end = int(bottom*(.55 if use else .68)) if h>=215 else bottom
        panel(73,end,lines)
        if h>=215:
            panel(end+31,int(bottom*.78) if use else bottom,[("底仓回撤",dd,RED)],"#fbe9e5")
        if use:
            panel(int(bottom*.78)+31,bottom,[("ETF 份额使用率",self.usage,TEAL)],"#dff3ef")
        for i in np.unique(np.linspace(a,b-1,max(2,w//150),dtype=int)):
            c.create_text(x(i),h-11,text=d.日期.iloc[i],fill=DIM,anchor="w" if i==a else "e" if i==b-1 else "center")
