"""Edit one manual run's policy without changing the fixed research environments."""
from dataclasses import replace
from decimal import Decimal, InvalidOperation
import tkinter as tk
from tkinter import ttk
from . import carry3

CUSTOM = "自定义日内"
# Field, label, display multiplier. Rates in the engine are fractions.
GROUPS = [
    ("底仓与交易", [
        ("initial_cash","底仓金额（万元）",.0001),("initial_shares","指定份额（可留空）",1),
        ("opportunity_minutes","机会窗口（分钟）",1),("volume_days","历史同期量（交易日）",1),
        ("forecast_rate","预计参与率（%）",100),("etf_limit","ETF 分钟上限（%）",100),
        ("open_start","最早开仓",1),("open_end","最晚开仓",1),
        ("no_open_days","提前禁开（交易日）",1),("force_days","提前强平（交易日）",1),
        ("force_time","强平开始",1),("roll","换月方式",1)]),
    ("算法与费用", [
        ("open_algo","开仓算法",1),("close_algo","平仓算法",1),
        ("open_minutes","开仓执行 / 备用分钟",1),("close_minutes","平仓执行 / 备用分钟",1),
        ("open_rate","开仓 GPercent（%）",100),("close_rate","平仓 GPercent（%）",100),
        ("etf_fee","ETF 费率（万分之）",10000),("open_fee","开仓费率（万分之）",10000),
        ("close_fee","平昨费率（万分之）",10000),("today_fee","平今费率（万分之）",10000),
        ("etf_slip","ETF 滑点（万分之）",10000),("future_slip","期货滑点（万分之）",10000)]),
    ("成交限制", [
        ("ignore_opportunity","忽略历史窗口额度",1),("unlimited","忽略分钟量",1),
        ("instant","允许同分钟成交",1),("guaranteed","有报价即全部成交",1),
        ("twap_at_close","TWAP 免滑点",1),("balance_rate","配平参与率（%）",100),
        ("cooldown","开仓冷却分钟",1),("daily_count","每日开仓批次上限",1),
        ("daily_ratio","日累计开仓上限（%）",100),("min_ratio","保留 ETF 下限（%）",100)])]
CHOICES = {"open_algo":["TWAP","GPercent"],"close_algo":["TWAP","GPercent"],
           "roll":["同步","先平后开","先开后平","独立"]}


def configure(env,values):
    p,cfg,intraday = env
    policy,settings = {},{}
    for _,fields in GROUPS:
        for key,label,scale in fields:
            if key not in values:
                continue
            raw = values[key]
            old = getattr(p if hasattr(p,key) else cfg,key)
            try:
                if key=="initial_shares":
                    value = int(raw) if str(raw).strip() else None
                elif isinstance(old,bool):
                    if type(raw) is not bool:
                        raise ValueError()
                    value = raw
                elif isinstance(old,str):
                    value = raw.strip()
                elif isinstance(old,int) and scale==1:
                    value = int(raw)
                else:
                    value = float(Decimal(str(raw))/Decimal(str(scale)))
            except (ValueError,TypeError,InvalidOperation):
                raise ValueError("请检查"+label) from None
            (policy if hasattr(p,key) else settings)[key] = value
    return replace(p,**policy),replace(cfg,**settings),intraday


def summary(env):
    p,c,_ = env
    qty = f"{p.initial_shares:,} 份" if p.initial_shares else f"{p.initial_cash/10000:g} 万元"
    window = "不限历史额度" if p.ignore_opportunity else f"{p.opportunity_minutes} 分钟 / {p.volume_days} 日量"
    match = "有价全成" if c.guaranteed else "不限分钟量" if c.unlimited else f"ETF 分钟上限 {c.etf_limit:.0%}"
    return f"{qty}  ·  {window}  ·  {match}  ·  "+("同分钟" if c.instant else "下一分钟起")


def editor(owner,env,apply):
    win = tk.Toplevel(owner)
    win.title("回测环境 · 仅影响人工回测")
    win.transient(owner.winfo_toplevel())
    tabs = ttk.Notebook(win)
    tabs.pack(padx=15,pady=12)
    fields = {}
    for title,items in GROUPS:
        page = ttk.Frame(tabs,padding=10)
        tabs.add(page,text=title)
        for j,(key,label,scale) in enumerate(items):
            row,col = divmod(j,2)
            ttk.Label(page,text=label).grid(row=row,column=col*2,sticky="w",pady=8,padx=6)
            if isinstance(getattr(env[0],key,getattr(env[1],key,None)),bool):
                var = tk.BooleanVar(win)
                box = ttk.Checkbutton(page,variable=var)
            else:
                var = tk.StringVar(win)
                box = (ttk.Combobox(page,values=CHOICES[key],state="readonly",textvariable=var,width=12)
                       if key in CHOICES else ttk.Entry(page,textvariable=var,width=14))
            fields[key] = var,scale
            box.grid(row=row,column=col*2+1,padx=(4,15),sticky="w")
    tip = tk.StringVar(win)
    ttk.Label(win,textvariable=tip,wraplength=600).pack(padx=12,pady=4)
    row = ttk.Frame(win)
    row.pack(fill="x",padx=16,pady=12)
    def fill(base):
        nonlocal env
        env = base
        p,c,_ = env
        for k,(var,scale) in fields.items():
            v = getattr(p,k,getattr(c,k,None))
            if v is not None and type(v) in (int,float):
                v = f"{v*scale:.14g}"
            var.set("" if v is None else v)
        tip.set("指定份额优先，金额仍是收益分母。日限额和冷却填 0 表示关闭。有价全成会跳过分钟量约束。")
    def confirm():
        try:
            result = configure(env,{k:v.get() for k,(v,_) in fields.items()})
        except ValueError as exc:
            tip.set(str(exc))
            return
        apply(result)
        win.destroy()
    for mode in ("窗口日内","理想日内"):
        ttk.Button(row,text="载入"+mode,command=lambda m=mode:fill(carry3.environment(m))).pack(side="left",padx=3)
    ttk.Button(row,text="应用为自定义",command=confirm,style="Primary.TButton").pack(side="right")
    fill(env)
    win.grab_set()
