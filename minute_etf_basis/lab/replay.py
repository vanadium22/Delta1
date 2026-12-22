"""Local display only. Never write replay results into experiment state."""
import ast
from datetime import date
from math import sqrt

from .. import benchmark, research
from ..backtest import annualized, market_days
from ..decision import Policy
from ..execution import Settings
from ..liquidity import volume_profile
from ..sessions import resolve
from ..signals import normalize_intents
from ..strategy import session_calendar
from ..trading.simulate import simulate
from . import carry, formula, rules
from .performance import PHASES


def summarize(out, spans):
    daily = out["每日"]
    parts = {}
    for name in ('训练前',*PHASES):
        first, last = spans[name]
        mask = daily.日期.between(first,last)
        d = daily.loc[mask]
        if d.empty:
            continue
        r = d.额度收益率
        nav = (1+r).cumprod()
        total = float(nav.iloc[-1]-1)
        m = dict(日期=d.日期.tolist(), 净值=nav.tolist(), 收益=total, 交易日=len(d),
                 年化收益=annualized(total,len(d)) if nav.min()>0 else None,
                 回撤=float((1-nav/nav.cummax().clip(lower=1)).max()),
                 夏普=float(r.mean()/r.std()*sqrt(252)) if r.std()>1e-12 else None,
                 份额使用序列=out["组合"].loc[mask,"ETF份额使用率"].tolist())
        items = [(None if v!=v else v,label) for v,label in zip(d.理论贴水收益率,d.基准档位)]
        m.update(benchmark.compare(items,m["年化收益"],None))
        parts[name] = m
    return parts


def replay(root, state, trial, product, cancel=None, *, details=False):
    def check(*_):
        if cancel is not None and cancel.is_set():
            raise InterruptedError("已切换策略")

    spans = dict(state["区间"])
    days = research.local_days(root,product)
    if not days:
        raise ValueError("无本地行情")
    rule = trial.get("规则",{})
    warmup = 0 if rule.get("factor")=="当月持有" else rule.get("days",0)
    if "脚本" in trial:
        warmup = max((node.args[1].value for node in ast.walk(formula.parse(trial["脚本"]))
                      if isinstance(node,ast.Call) and getattr(node.func,"id",None)=="q"
                      and len(node.args)==3 and isinstance(node.args[1],ast.Constant)),default=0)
    if not 0 <= warmup < len(days):
        raise ValueError("本地行情不足以完成预热")
    first,last = days[warmup],days[-1]
    spans["训练前"] = [first,max((d for d in days if d<spans["训练"][0]),default="")]
    raw = research.read_minutes(root,product,days[0],last)
    front = raw.loc[raw.slot.eq("00")].sort_values("minute_end")
    first,last = resolve(front,first,last,product)
    check()
    valid_end = spans["验证"][1]
    spans["留出"] = [next((d for d in days if d>valid_end),"9999-12-31"),last]
    policy, cfg = Policy(**({"opportunity_minutes": None} | state["交易"])), Settings(**({"sync":False} | state["撮合"]))
    calendar = session_calendar(root,front,product,date.fromisoformat(last))
    if "基准" in trial:
        frame = carry.signals(raw,product,first,last,trial["基准"],calendar,policy)
    elif "脚本" in trial:
        frame = formula.generate(raw,first,last,trial["脚本"],product,trial.get("方向值",1),trial.get("合约","00"))
    else:
        frame = rules.signals(raw,product,first,last,trial["规则"])
    check()
    if state.get("旧执行口径"):
        frame = frame.drop(columns="允许交易合约",errors="ignore")
    selected = trial.get("基准") or ("B3" if trial.get("合约","00")!="00" else "")
    history = volume_profile(front), calendar, raw.loc[raw.trade_date.ge(first)]
    out = simulate(root,normalize_intents(frame),last,carry.policy(policy,selected),cfg,check,
                   prepared=(history,market_days(root,[product],first,last)))
    if details:
        return out
    return summarize(out,spans), out["绩效"].分红覆盖.iloc[0]
