"""Training-only parent selection, turnover checks and reproducible modifications."""
import ast
from hashlib import sha256

import numpy as np
import pandas as pd

from . import formula
from ..backtest import annualized


def template(t):
    # Strip comments and user-chosen variable names. Only expose evaluated numeric expressions.
    tree = formula.parse(t["脚本"])
    names = {k:k for k in ("enter","leave","size","clock","basis","etf","points","dte",
                           "next_basis","regime","confirm","q","lag","abs","where")}
    for i,stmt in enumerate(tree.body):
        name = stmt.targets[0].id
        names.setdefault(name, f"v{i+1}")
        for node in ast.walk(stmt):
            if isinstance(node,ast.Name):
                if node.id not in names:
                    raise ValueError("历史模板存在未定义变量")
                node.id = names[node.id]
            elif isinstance(node,ast.Constant) and type(node.value) not in (int,float):
                raise ValueError("非数值规则")
    return {s.targets[0].id:ast.unparse(s.value) for s in tree.body}


def derive(item, parents):
    key = item["继承"]
    if type(key) is not int or key not in parents or "代码" in item:
        raise ValueError("只允许继承返回的历史模板编号，勿同时提交代码")
    spec = template(parents[key])
    changes = item.get("修改")
    if not isinstance(changes,dict) or not changes or changes.keys()-spec.keys()-{"size"}:
        raise ValueError("修改必须指向已有变量或 size")
    for name, expr in changes.items():
        if not isinstance(expr,str) or len(expr)>1000:
            raise ValueError("修改值必须是单个表达式")
        try:
            spec[name] = ast.unparse(ast.parse(expr,mode="eval").body)
        except SyntaxError:
            raise ValueError("修改值须为合法的单个表达式") from None
    source = "\n".join(f"{name} = {expr}" for name,expr in spec.items())
    if template({"脚本":source})==template(parents[key]):
        raise ValueError("继承后请实际改动表达式")
    return source


def low_score(t):
    m = t["训练"]
    # Old records lack daily turnover. Use one consistent linear proxy for all generations.
    return (m["年化收益"]-m["回撤"]-m["年化双腿成交额倍数"]*.00005)


def usable(t):
    m = t.get("训练",{})
    return (m.get("成交日",0)>0 and m.get("年化收益") is not None
            and "年化双腿成交额倍数" in m and not t.get("同成交"))


def shortlist(state):
    pool = [t for t in state["试验"] if usable(t) and "脚本" in t]
    result = {}
    for pair in sorted({(t["品种"],t["方向值"]) for t in pool}):
        group = [t for t in pool if (t["品种"],t["方向值"])==pair]
        valid = [t for t in group if not t.get("原因")] or group
        peak = max(t["训练"]["年化收益"] for t in valid)
        near = [t for t in valid if t["训练"]["年化收益"]>=.9*peak]
        if near:
            quiet = min(near,key=lambda t:t["训练"]["年化双腿成交额倍数"])
            result[quiet["编号"]] = quiet
        for key in (low_score,lambda t:t["训练"]["收益"]-t["训练"]["回撤"],
                    lambda t:t["训练"]["夏普"] if t["训练"]["夏普"] is not None else -float("inf")):
            best = max(valid,key=key)
            result[best["编号"]] = best
    return result


def fingerprint(frame):
    return sha256(pd.util.hash_pandas_object(frame,index=False).values.tobytes()).hexdigest()


def stress(net, volume, quota):
    result = {}
    for bp,label in ((.5,"半基点年化"),(1,"一基点年化")):
        nav = (1+(net-volume*(bp/10000))/quota).cumprod()
        result[label] = annualized(float(nav.iloc[-1]-1),len(nav)) if nav.min()>0 else None
    return result


def annotate(trial,frame,out):
    d,f = out["每日"],out["成交"]
    volume = f.groupby("日期").成交额.sum().reindex(d.日期,fill_value=0).astype(float)
    m = trial["训练"]
    m.update(stress(d.净损益.reset_index(drop=True),volume.reset_index(drop=True),float(d.额度本金.iloc[0])))
    m.update(periods(d.日期,d.额度收益率))
    trial["信号摘要"] = fingerprint(frame.loc[frame.信号.notna(),["日期","时间","期货","信号","目标仓位" if "目标仓位" in frame else "本次比例"]])
    if len(f):
        trial["成交摘要"] = fingerprint(f[["日期","分钟","实际标的","方向","数量","成交价","手续费","印花税"]])


def periods(dates,returns):
    seq = pd.Series(np.asarray(returns,dtype=float),index=pd.to_datetime(list(dates)))
    return {label:{str(k):float(v-1) for k,v in (1+seq).groupby(seq.index.to_period(freq)).prod().items()}
            for label,freq in (("年度累计","Y"),("季度累计","Q"))}


def compare(t,rows):
    if not usable(t):
        return
    pair = [r for r in rows if r["品种"]==t["品种"] and r["方向值"]==t["方向值"] and "训练" in r]
    for field,label in (("信号摘要","同信号"),("成交摘要","同成交")):
        same = next((r for r in pair if t.get(field) and t[field]==r.get(field)),None)
        if same:
            t[label] = same["编号"]
    parent = t.get("继承")
    if parent:
        original = next((r for r in rows if r["编号"]==parent),None)
        ref = next((r for r in pair if original and r["策略名"]==original["策略名"]),None)
        if ref:
            t["对照编号"] = ref["编号"]
            t["改变量"] = {k:t["训练"][k]-ref["训练"][k] for k in
                            ("年化收益","回撤","年化双腿成交额倍数","费用率") if ref["训练"].get(k) is not None}
