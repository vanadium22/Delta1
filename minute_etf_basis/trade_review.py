"""Execution-minute ETF and index basis and actual-contract FIFO review."""
from collections import defaultdict, deque
import tkinter as tk
from tkinter import ttk

import numpy as np
import pandas as pd

from .execution import MULTIPLIER
from .research import read_minutes
from .signals import ETF, TIMES


def prepare(root, result, *, archived=None):
    fills = result["成交"]
    futures = fills.loc[~fills.实际标的.isin(ETF)].copy()
    days = result["每日"].日期
    curves = {}
    review = result.get("分位复核")
    products = futures.实际标的.str[:2].unique() if review is None else [result["初步信号"].期货.iloc[0][:2]]
    for product in products:
        raw = archived.copy() if archived is not None else read_minutes(root,product,days.iloc[0],days.iloc[-1],"00" if review is not None else None,
                           columns=["minute_end","contract","index_basis_points","index_annualized_pct","etf_basis_points","etf_annualized_pct"])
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
            curves[code] = series[["index_basis_points","index_annualized_pct","etf_basis_points","etf_annualized_pct"]]
    points = []
    for code, t in zip(futures.实际标的, futures.日期+" "+futures.分钟):
        series = curves[code]
        stamp = pd.Timestamp(t, tz=series.index.tz)
        points.append((stamp,*series.loc[stamp].tolist()))
    futures["时刻"] = [p[0] for p in points]
    futures["绝对基差点"] = [p[1] for p in points]
    futures["年化基差%"] = [p[2] for p in points]
    futures["ETF基差点"] = [p[3] for p in points]
    futures["ETF年化基差%"] = [p[4] for p in points]
    # Keep the original keys for old archives and FIFO accounting.
    futures["指数基差点"] = futures["绝对基差点"]
    futures["指数年化基差%"] = futures["年化基差%"]
    for k in ("绝对基差点","年化基差%","指数基差点","指数年化基差%","ETF基差点","ETF年化基差%"):
        fills[k] = futures[k]
    result["开平基差"] = match(futures, paired_cash(fills),result["分红"])
    result["开平基差"]["基差口径"] = "指数"
    quota = result["每日"].额度本金.iloc[0]
    result["周期"]["底仓贡献率"] = result["周期"].净损益 / quota
    result["开平基差"]["双腿底仓贡献率"] = result["开平基差"].双腿净损益元 / quota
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


def envelope(indices, values, scale):
    """Preserve min/max in chronological order, even on multi-year charts."""
    if len(indices) < 4 or scale >= .5:
        return indices
    pixels = (indices*scale).astype(int)
    if len(indices) <= 2*(pixels[-1]-pixels[0]+1):
        return indices
    series = pd.Series(values[indices], index=indices).groupby(pixels, sort=False)
    return np.unique(np.r_[indices[0], series.idxmin(), series.idxmax(), indices[-1]])


def positions(fills):
    """Gross futures lots after each fill, preserving exchange order within a minute."""
    rows = fills.copy()
    delta = rows.数量.where(rows.方向.str.endswith("开"),-rows.数量).astype("int64")
    rows["余仓"] = delta.groupby(rows.实际标的,sort=False).cumsum()
    rows["动作"] = np.where(delta.gt(0),np.where(rows.余仓.eq(delta),"开仓","加仓"),
                          np.where(rows.余仓.eq(0),"平仓","减仓"))
    return rows


def reasons(result):
    audit = result.get("决策")
    if audit is None or "交易组" not in audit:
        return {}
    by_order = {}
    for row in audit.dropna(subset=["交易组"]).itertuples():
        if not str(row.交易组).strip():
            continue
        groups = getattr(row,"指令组",None)
        keys = groups.split(",") if isinstance(groups,str) else [f"{int(row.交易组):03}"]
        for key in keys:
            by_order[row.日期,key] = (row.时间,row.处理)
    trace = result.get("策略判断")
    notes = {}
    if trace is not None and "原因" in trace:
        active = trace.loc[trace.合约.ne(""),["日期","时间","原因"]]
        notes = {(d,t):reason for d,t,reason in active.itertuples(index=False,name=None)}
    return {key:f"{t} · {notes.get((key[0],t),'')} {why}" for key,(t,why) in by_order.items()}


class Review(ttk.Frame):
    def __init__(self,parent, expanded=False):
        super().__init__(parent)
        self.popup = None
        self.bar = bar = ttk.Frame(self)
        bar.pack(fill="x")
        if not expanded:
            ttk.Button(bar,text="放大查看",command=self.expand,width=9).pack(side="left",padx=(0,5))
        else:
            ttk.Button(bar,text="返回",command=parent.destroy,width=7).pack(side="left",padx=(0,5))
        self.code = ttk.Combobox(bar,width=11,state="readonly")
        self.code.pack(side="left")
        self.code.bind("<<ComboboxSelected>>",self.select_code)
        self.day = ttk.Combobox(bar,width=11,state="readonly")
        self.day.pack(side="left",padx=3)
        self.day.bind("<<ComboboxSelected>>",self.reset_view)
        self.reference = ttk.Combobox(bar,width=6,state="readonly",values=["指数"])
        self.reference.current(0)
        self.reference.pack(side="left",padx=2)
        self.reference.bind("<<ComboboxSelected>>",self.draw)
        self.mode = tk.IntVar(value=1)
        for i,label in enumerate(("点数","年化 %")):
            ttk.Radiobutton(bar,text=label,value=i,variable=self.mode,command=self.draw).pack(side="left",padx=3)
        self.profit = ttk.Combobox(bar,width=12,state="readonly",values=["组合净损益","期货逐笔"])
        self.profit.current(0)
        self.profit.pack(side="left",padx=4)
        self.profit.bind("<<ComboboxSelected>>",self.draw)
        from .position_view import open_positions
        self.compare = ttk.Button(bar,text="仓位对照",width=9,
            command=lambda:open_positions(self,self.result["仓位追踪"],self.day.get()))
        self.info = tk.StringVar()
        details = tk.Label(self,textvariable=self.info,anchor="w",justify="left",height=2)
        details.pack(fill="x",pady=3)
        details.bind("<Configure>",lambda e: details.configure(wraplength=max(250,e.width-8)))
        self.canvas = c = tk.Canvas(self,background="white",highlightthickness=0)
        c.pack(fill="both",expand=True)
        c.bind("<Configure>",self.draw)
        c.bind("<Motion>",self.hover)
        c.bind("<Leave>",lambda _: c.delete("cursor"))
        c.bind("<MouseWheel>",self.zoom)
        c.bind("<ButtonPress-1>",self.begin_drag)
        c.bind("<B1-Motion>",self.pan)
        c.bind("<ButtonRelease-1>",self.end_drag)
        c.bind("<Double-Button-1>",self.reset_view)
        self.drag = self.pending_draw = None
        self.curves = {}
        self.scale = None

    def expand(self):
        if self.popup is not None and self.popup.winfo_exists():
            self.popup.destroy()
        self.popup = window = tk.Toplevel(self)
        window.title("开平与收益   ·   滚轮缩放   拖动平移   双击复位   Esc 返回")
        window.geometry("1180x760")
        window.minsize(740,460)
        window.bind("<Escape>",lambda _: window.destroy())
        view = Review(window, expanded=True)
        view.pack(fill="both",expand=True,padx=10,pady=8)
        view.mode.set(self.mode.get())
        view.load(self.result, (self.curves,self.fills))
        view.reference.set(self.reference.get())
        view.code.set(self.code.get())
        view.select_code()
        view.day.set(self.day.get())
        view.profit.current(self.profit.current())
        view.left, view.span = self.left, self.span
        try:
            window.state("zoomed")
        except tk.TclError:
            window.geometry(f"{window.winfo_screenwidth()}x{window.winfo_screenheight()-80}+0+0")
        view.draw()

    def reset_view(self,*_):
        self.left, self.span = 0, None
        self.drag = None
        self.draw()

    def timeline(self):
        day = self.day.get()
        if day == "全部日期":
            return self.grid_time
        return self.grid_time[self.grid_time.slice_indexer(day,day)]

    def redraw_later(self):
        if self.pending_draw is None:
            self.pending_draw = self.after(30,self.flush_draw)

    def flush_draw(self):
        self.pending_draw = None
        self.draw()

    def zoom(self,event):
        if not self.scale or not event.delta:
            return
        size = len(self.timeline())
        old = self.span or size
        fraction = min(1,max(0,(event.x-78)/max(1,self.canvas.winfo_width()-103)))
        new = min(size,max(12,round(old*(.65 if event.delta>0 else 1/.65))))
        self.left = min(size-new,max(0,round(self.left+fraction*(old-new))))
        self.span = new if new<size else None
        self.redraw_later()
        return "break"

    def begin_drag(self,event):
        if self.span and self.scale:
            self.drag = event.x,self.left,self.scale
            self.canvas.configure(cursor="fleur")

    def pan(self,event):
        if not self.drag or not self.span:
            return
        start,left,scale = self.drag
        offset = round((start-event.x)/scale)
        self.left = min(len(self.timeline())-self.span,max(0,left+offset))
        self.redraw_later()

    def end_drag(self,event=None):
        if event is not None and self.scale and (not self.drag or abs(event.x-self.drag[0])<4):
            self.inspect_fill(event)
        self.drag = None
        self.canvas.configure(cursor="")

    def inspect_fill(self,event):
        near = [(abs(a-event.x)+abs(b-event.y),i,code,text)
                for a,b,i,code,text in self.markers if abs(event.x-a)<8 and abs(event.y-b)<14]
        if not near:
            return
        _,i,code,text = min(near)
        stamp = self.times[i]
        rows = self.fills.loc[self.fills.时刻.eq(stamp)]
        if code:
            rows = rows.loc[rows.实际标的.eq(code)]
        lines = [str(stamp)[:16]+"  "+code,text,"该分钟实际成交"]
        for r in rows.itertuples():
            key = (r.日期,str(r.交易组).zfill(3))
            lines.append(f"{r.实际标的}  {r.动作} {r.方向}  {r.数量} 手  成交价 {r.成交价:.2f}  余仓 {r.余仓} 手")
            lines.append("指令组 "+key[1]+"    "+self.notes.get(key,"此记录未保存对应判断"))
        from tkinter import messagebox
        messagebox.showinfo("成交与决策", "\n".join(lines),parent=self)

    def load(self, result, review):
        if getattr(self,"pending_draw",None) is not None:
            self.after_cancel(self.pending_draw)
            self.pending_draw = None
        if getattr(self,"popup",None) is not None and self.popup.winfo_exists():
            self.popup.destroy()
        self.result = result
        if hasattr(self,"compare"):
            self.compare.pack_forget()
            if "仓位追踪" in result and not result["仓位追踪"].empty:
                self.compare.pack(side="left",padx=3)
        self.curves, fills = review
        self.fills = positions(fills)
        self.notes = reasons(result)
        self.daily = result["每日"].set_index("日期")
        self.quota = self.daily.额度本金.iloc[0]
        self.cycles = result["周期"]
        self.pairs = result["开平基差"]
        self.ranks = result.get("分位复核")
        self.basis = result["参数"].iloc[0].get("分位口径","index")
        if hasattr(self,"reference"):
            dual = bool(self.curves) and all("etf_basis_points" in f for f in self.curves.values())
            self.reference.configure(values=["指数","ETF"] if dual else ["指数"])
            self.reference.current(int(dual and (self.basis=="etf" or "策略判断" in result)))
        if self.ranks is not None:
            r = self.ranks
            self.ranks = r.set_index(pd.to_datetime(r.日期+" "+r.时间))
            self.ranks = self.ranks[~self.ranks.index.duplicated(keep="last")]
        self.code.configure(values=["全历史",*sorted(self.curves)])
        self.code.set("全历史")
        self.profit.current(0)
        self.select_code()

    def select_code(self,*_):
        code = self.code.get()
        self.parts = self.curves if code=="全历史" else {code:self.curves[code]}
        days = self.daily.index if code=="全历史" else self.parts[code].index.strftime("%Y-%m-%d").unique()
        self.day.configure(values=["全部日期",*days])
        self.day.set("全部日期")
        zone = next(iter(self.curves.values())).index.tz if self.curves else None
        offsets = pd.to_timedelta([t+":00" for t in TIMES]).to_numpy()
        grid = pd.to_datetime(days).to_numpy()[:,None]+offsets
        self.grid_time = pd.DatetimeIndex(grid.ravel()).tz_localize(zone)
        selected = self.fills.loc[self.fills.实际标的.isin(self.parts)]
        delta = selected.数量.where(selected.方向.str.endswith("开"),-selected.数量).astype("int64")
        self.lots = delta.groupby(selected.时刻).sum().reindex(self.grid_time,fill_value=0).cumsum()
        self.by_close = defaultdict(list)
        for pair in self.pairs.itertuples():
            if pair.平仓时间 != "未平" and pair.实际合约 in self.parts:
                self.by_close[pair.平仓时间,pair.实际合约].append(pair)
        self.reset_view()

    def draw(self,*_):
        c = self.canvas
        c.delete("all")
        self.markers = []
        self.scale = None
        if not hasattr(self,"grid_time"):
            return
        width, height = c.winfo_width()-25, c.winfo_height()-25
        if width<240 or height<180:
            if width>100 and height>10:
                c.create_text(width/2,height/2,text="图表空间较小，请点左上角「放大查看」",fill="#546b80",width=width-15)
            return
        times = self.timeline()
        if self.span:
            times = times[self.left:self.left+self.span]
        if not len(times):
            return
        self.times = times
        self.scale = (width-78)/max(1,len(times)-1)
        self.held = self.lots.reindex(times).to_numpy()
        x = lambda i: 78+i*self.scale
        ref = self.reference.get() if hasattr(self,"reference") else "指数"
        mode = self.mode.get() + (2 if ref=="ETF" else 0)
        self.paths = []
        for code, frame in self.parts.items():
            s = frame.iloc[:,mode].loc[times[0]:times[-1]]
            if len(s):
                self.paths.append((code,times.get_indexer(s.index),s.to_numpy(dtype=float)))
        annual = mode%2 and self.ranks is not None and (ref=="ETF")== (self.basis=="etf")
        rank = self.ranks.reindex(times.tz_localize(None)) if annual else None
        label = ref+("年化基差 %" if mode%2 else "绝对基差 点")+"    ▲ 开仓    ● 加仓    ◆ 减仓    ▼ 平仓"
        guides = []
        if annual:
            label += "    虚线为开平阈值"
            guides = [(rank[k].to_numpy(dtype=float),color) for k,color in
                      (("开仓线","#008374"),("平仓线","#c47a29"))]

        self.info.set(f"{times[0]:%Y-%m-%d %H:%M} 至 {times[-1]:%Y-%m-%d %H:%M}    ·    滚轮缩放    拖动平移    双击复位    点击标记查成交判断")
        def panel(title, values, top, bottom):
            c.create_rectangle(0,top,width+24,top+19,fill="#edf3f9",outline="")
            c.create_text(12,top+9,text=title,anchor="w",fill="#193854",font=("Microsoft YaHei UI",9,"bold"))
            top += 26
            a = np.asarray(values,dtype=float)
            valid = a[np.isfinite(a)]
            lo,hi = (valid.min(),valid.max()) if len(valid) else (-1,1)
            pad = (hi-lo)*.1 or max(.01,abs(hi)*.03)
            y = lambda v: top+(hi+pad-v)/(hi-lo+2*pad)*(bottom-top)
            for v in np.unique([lo,hi]) if y(lo)-y(hi)>14 else [(lo+hi)/2]:
                c.create_text(71,y(v),text=f"{v:,.2f}" if abs(v)<1000 else f"{v/10000:.2f}万",
                              anchor="e",fill="#617589")
                c.create_line(78,y(v),width,y(v),fill="#e7edf3")
            return y

        def line(ix, a, y, color, dash=()):
            valid = np.flatnonzero(np.isfinite(a))
            cuts = np.flatnonzero(np.diff(ix[valid])>1)+1
            for run in np.split(valid,cuts):
                if not len(run):
                    continue
                take = run[envelope(np.arange(len(run)),a[run],self.scale)] if len(run)>2 else run
                coords = [(x(ix[i]),y(a[i])) for i in take]
                if len(coords)>1:
                    c.create_line(*coords,fill=color,width=1.4,dash=dash)
                else:
                    u,v = coords[0]
                    c.create_oval(u-1,v-1,u+1,v+1,fill=color)

        values = [a for _,_,a in self.paths]+[a for a,_ in guides]
        y = panel(label,np.concatenate(values) if values else [],0,height*.43)
        for a,color in guides:
            line(np.arange(len(a)),a,y,color,(5,4))
        for j,(code,ix,a) in enumerate(self.paths):
            if self.ranks is not None and ix[0]>0:
                c.create_line(x(ix[0]),26,x(ix[0]),height*.43,fill="#becbd7",dash=(2,4))
            line(ix,a,y,("#2468b6","#7661a8","#438898")[j%3])
        if height>=320:
            self.position_step(x,panel,height)
        elif width>660:
            c.create_text(width-4,9,text="放大查看持仓阶梯",anchor="e",fill="#546b80")
        self.draw_profit(x,panel,height)
        # Merge fills only within a few screen pixels. Single-day views
        # keep the original minutes and weighted prices.
        visible = self.fills.loc[self.fills.实际标的.isin(self.parts) &
                                 self.fills.时刻.isin(times)].copy()
        visible["像素组"] = times.get_indexer(visible.时刻)//max(1,int(6/self.scale))
        for (code,_,side,action),g in visible.groupby(["实际标的","像素组","方向","动作"]):
            t = g.时刻.iloc[-1]
            if code not in self.parts or t not in times:
                continue
            i = times.get_loc(t)
            v = self.parts[code].loc[t].iloc[mode]
            if not np.isfinite(v):
                continue
            a,b = x(i),y(v)
            d = 1 if side.endswith("开") else -1
            mid = b+5*d
            if action=="加仓":
                c.create_oval(a-4,mid-4,a+4,mid+4,fill="#2463bb",outline="white")
            elif action=="减仓":
                c.create_polygon(a,mid-5,a+5,mid,a,mid+5,a-5,mid,fill="#dd8b0b",outline="white")
            else:
                c.create_polygon(a,b,a-6,b+10*d,a+6,b+10*d,fill="#008374" if d==1 else "#bc483b",outline="white")
            desc = f"{action} {side} {g.数量.sum()} 手 · 均价 {np.average(g.成交价,weights=g.数量):.2f}"
            if g.时刻.nunique()>1:
                desc = f"{str(g.时刻.iloc[0])[:16]} 起合计 " + desc
            rows = [row for stamp in g.时刻.unique()
                    for row in self.by_close.get((str(stamp)[:16],code),())]
            if rows:
                desc += f" · 期货净损益 {sum(r.期货净损益元 for r in rows):+,.0f} 元"
                if all(pd.notna(r.双腿净损益元) for r in rows):
                    desc += f" · 双腿 {sum(r.双腿净损益元 for r in rows):+,.0f} 元"
            self.markers.append((a,b+4*d,i,code,desc))

        days = times.normalize().tz_localize(None)
        closes = np.flatnonzero(np.r_[days[:-1]!=days[1:],True])
        self.nav = self.daily.reindex(days[closes].strftime("%Y-%m-%d"))
        base = "基准净值" in self.nav
        cols = ["额度净值"]+(["基准净值"] if base else [])
        gains = (self.nav[cols]-1)*100
        title = "日终累计收益 %    策略"+("    ·    金色为 03 贴水基准" if base else "")
        if len(closes)==1:
            title = f"当日收盘累计    策略 {gains.iloc[0,0]:+.3f}%"
            if base and pd.notna(gains.iloc[0,1]):
                title += f"    03 基准 {gains.iloc[0,1]:+.3f}%"
        show_dd = height>=500 and "额度回撤" in self.nav and len(closes)>1
        y = panel(title,gains.to_numpy(),height*(.78 if height>=320 else .70),height*.89 if show_dd else height)
        if show_dd:
            dd = -100*self.nav.额度回撤.to_numpy()
            if times[-1].strftime("%H:%M") != TIMES[-1]:
                dd = dd[:-1]
            y_dd = panel("底仓回撤 %",np.r_[0,dd],height*.90,height)
            if len(dd):
                points = [(x(closes[j]),y_dd(v)) for j,v in enumerate(dd)]
                c.create_polygon((points[0][0],y_dd(0)),*points,(points[-1][0],y_dd(0)),fill="#fae3de",outline="")
                if len(dd)>1:
                    c.create_line(*points,fill="#b64b3a",width=1.6)
        for k,color in reversed(list(zip(cols,["#087b78","#cd902d"]))):
            a = gains[k].to_numpy()
            if times[-1].strftime("%H:%M") != TIMES[-1]:
                # A zoomed interval can stop before the daily close.
                a = a[:-1]
            for run in np.split(np.arange(len(a)),np.flatnonzero(~np.isfinite(a))+1):
                run = run[np.isfinite(a[run])]
                if len(run)>1:
                    c.create_line(*[(x(closes[j]),y(a[j])) for j in run],fill=color,width=2)
                elif len(run):
                    j = run[0]
                    c.create_oval(x(closes[j])-3,y(a[j])-3,x(closes[j])+3,y(a[j])+3,fill=color)
        ticks = np.linspace(0,len(times)-1,min(7,max(2,int(width/139))),dtype=int)
        fmt = "%H:%M" if len(closes)==1 else "%m-%d %H:%M" if len(closes)<len(ticks) else "%Y-%m-%d"
        for i in ticks:
            c.create_text(x(i),height+13,text=times[i].strftime(fmt),
                          anchor="w" if i==0 else "e" if i==len(times)-1 else "center",fill="#52677b")

    def position_step(self,x,panel,height):
        values = self.held
        y = panel("期货持仓 · 手  /  多空合计",np.r_[0,values],height*.44,height*.575)
        coords = [(x(0),y(values[0]))]
        for i in np.flatnonzero(np.diff(values))+1:
            coords.extend([(x(i),y(values[i-1])),(x(i),y(values[i]))])
        coords.append((x(len(values)-1),y(values[-1])))
        self.canvas.create_polygon((x(0),y(0)),*coords,(x(len(values)-1),y(0)),fill="#d7f2eb",outline="")
        self.canvas.create_line(*coords,fill="#007c78",width=2)
        changes = np.flatnonzero(np.diff(values))+1
        if len(changes)<self.canvas.winfo_width()//16:
            for i in changes:
                u,v = x(i),y(values[i])
                color = "#007c78" if values[i]>values[i-1] else "#cc523b"
                self.canvas.create_oval(u-4,v-4,u+4,v+4,fill=color,outline="white")

    def draw_profit(self,x,panel,height):
        c = self.canvas
        bars = []
        times = self.times
        single = self.profit.current()==1
        if single:
            for (end,code),pairs in self.by_close.items():
                pnl = sum(r.期货净损益元 for r in pairs)
                size = sum(r.手数 for r in pairs)
                bars.append((end,code,pnl,f"期货 {size} 手 · 首开 {pairs[0].开仓时间}"))
        else:
            for r in self.cycles.itertuples():
                bars.append((r.平仓日+" "+r.结束,"",r.净损益,f"组合 · 开仓 {r.开仓日} {r.开始}"))
        visible = []
        for end,code,pnl,label in bars:
            t = pd.Timestamp(end,tz=times.tz)
            if t in times:
                visible.append((times.get_loc(t),code,pnl,label))
        title = "期货净损益 元 · 按平仓分钟汇总" if single else "组合净损益 元 · 完整开平周期"
        top,bottom = (.59,.77) if height>=320 else (.44,.69)
        y = panel(title,[0]+[r[2] for r in visible],height*top,height*bottom)
        zero = y(0)
        c.create_line(78,zero,x(len(times)-1),zero,fill="#abbccc")
        if not visible:
            c.create_text(95,height*(top+bottom)/2+10,text="本段暂无平仓记录" if single else "本段暂无完整周期",
                          fill="#687e91",anchor="w")
        last = -100
        for i,code,pnl,label in sorted(visible):
            a,b = x(i),y(pnl)
            color = "#087d72" if pnl>=0 else "#c85439"
            c.create_rectangle(a-3,zero,a+3,b,fill=color,outline=color)
            if a-last>82 and height>380 and a<x(len(self.times)-1)-30:
                c.create_text(a,b,text=f"{pnl:+,.0f}",anchor="s" if pnl>=0 else "n",fill=color)
                last = a
            desc = f"{label} · 平仓损益 {pnl:+,.2f} 元 · 底仓贡献 {pnl/self.quota:+.4%}"
            self.markers.append((a,b,i,code,desc))
            self.markers.append((a,(zero+b)/2,i,code,desc))

    def hover(self,event):
        if not self.scale:
            return
        i = max(0,min(len(self.times)-1,round((event.x-78)/self.scale)))
        near = [(abs(a-event.x)+abs(b-event.y),j,code,text) for a,b,j,code,text in self.markers
                if abs(a-event.x)<7 and abs(b-event.y)<14]
        code = desc = ""
        if near:
            _,i,code,desc = min(near)
        c = self.canvas
        c.delete("cursor")
        x = 78+i*self.scale
        c.create_line(x,0,x,c.winfo_height()-24,fill="#8598a9",dash=(3,3),tags="cursor")
        t = self.times[i]
        parts = [str(t)[:16],f"期货 {self.held[i]:g} 手"]
        for symbol,frame in self.parts.items():
            if (not code or code==symbol) and t in frame.index:
                vals = frame.loc[t].tolist()
                text = f"{symbol} 指数 {vals[0]:.2f}点 / {vals[1]:.2f}%"
                if len(vals)>=4:
                    text += (f" · ETF {vals[2]:.2f}点 / {vals[3]:.2f}%" if pd.notna(vals[2]) else " · ETF 缺值")
                parts.append(text)
                if len(parts)>=4:
                    break
        if desc:
            parts.append(desc)
        if self.ranks is not None and t.tz_localize(None) in self.ranks.index:
            row = self.ranks.loc[t.tz_localize(None)]
            if pd.notna(row.get("处理")) and not desc:
                parts.append(str(row.处理))
            parts.append(f"持仓 {row.成交后手数} 手")
            if pd.notna(row.开仓线):
                parts.append(f"{'ETF' if self.basis=='etf' else '指数'} 分位 {row['当前分位%']:.1f}%   开 {row.开仓线:.2f}% / 平 {row.平仓线:.2f}%")
        nav = self.nav.loc[str(t)[:10]]
        parts.append(f"日终累计 {nav.额度净值-1:+.3%}")
        if "额度回撤" in nav:
            parts.append(f"日终回撤 {-nav.额度回撤:.2%}")
        if pd.notna(nav.get("基准净值")):
            parts.append(f"基准 {nav.基准净值-1:+.3%}")
        self.info.set("    ".join(parts))
