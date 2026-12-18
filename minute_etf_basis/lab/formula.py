"""Interpret numeric Python assignments. Never import or execute a submitted file."""
import ast
from functools import lru_cache
import operator

import numpy as np
import pandas as pd

from ..signals import TIMES
from ..basis import PRODUCTS

OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
       ast.Div: operator.truediv, ast.BitAnd: operator.and_, ast.BitOr: operator.or_,
       ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
       ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne}


def parse(source):
    if len(source.encode()) > 8192:
        raise ValueError("策略超过 8 KB")
    tree = ast.parse(source)
    if len(list(ast.walk(tree))) > 300:
        raise ValueError("表达式过长")
    return tree


def generate(raw, first, last, source, product="IM", side=1, slot="00"):
    if slot not in ("00","01","02","03"):
        raise ValueError("合约须为 00 至 03")
    tree = parse(source)
    front = raw.loc[raw.series.eq(product+slot) & raw.trade_date.le(last)].sort_values("minute_end")
    days = front.trade_date.unique().tolist()
    n = len(TIMES)
    if (first not in days or last not in days or len(front) != n*len(days)
            or front.minute_end.dt.strftime("%H:%M").tolist() != list(TIMES)*len(days)):
        raise ValueError(f"{product}{slot} 分钟不完整")
    offset = days.index(first)
    bars = front.iloc[offset*n:]
    fields = dict(basis="index_annualized_pct", etf="etf_annualized_pct",
                  points="index_basis_points", dte="remaining_days")
    history = {k: front[v].to_numpy(dtype=float, na_value=np.nan) for k,v in fields.items()}
    for key in ("basis","etf","points"):
        history[key] = side*history[key]
    values = {k:v[offset*n:] for k,v in history.items()}
    if any(isinstance(node,ast.Name) and node.id=="regime" and isinstance(node.ctx,ast.Load)
           for node in ast.walk(tree)) and not any(isinstance(node,ast.Name) and node.id=="regime"
                                                  and isinstance(node.ctx,ast.Store) for node in ast.walk(tree)):
        from .regimes import classes
        values["regime"] = bars.trade_date.map(classes(raw,product)).fillna(9).to_numpy()
    values["clock"] = (bars.minute_end.dt.hour*100 + bars.minute_end.dt.minute).to_numpy()
    values["next_basis"] = side*(raw.loc[raw.series.eq(product+"01")].set_index("minute_end")
                            .index_annualized_pct.reindex(bars.minute_end).to_numpy(dtype=float, na_value=np.nan))

    @lru_cache(12)
    def quantile(field, window, percentile):
        if not 1 <= window <= min(60, offset) or not 0 <= percentile <= 100:
            raise ValueError("分位越界或历史预热不足")
        data = history[field]
        result = []
        for i in range(offset, len(days)):
            past = data[(i-window)*n:i*n]
            valid = past[np.isfinite(past)]
            result.append(np.percentile(valid, percentile) if valid.size else np.nan)
        return np.repeat(result, n)

    def read(x):
        if isinstance(x, ast.Name) and x.id in values:
            return values[x.id]
        if isinstance(x, ast.Constant) and type(x.value) in (int, float) and abs(x.value) <= 1e6:
            return np.float64(x.value)
        if isinstance(x, ast.UnaryOp) and isinstance(x.op, ast.USub):
            return -read(x.operand)
        if isinstance(x, ast.BinOp) and type(x.op) in OPS:
            return OPS[type(x.op)](read(x.left), read(x.right))
        if isinstance(x, ast.Compare) and len(x.ops) == 1 and type(x.ops[0]) in OPS:
            return OPS[type(x.ops[0])](read(x.left), read(x.comparators[0]))
        if isinstance(x, ast.Call) and isinstance(x.func, ast.Name) and not x.keywords:
            name, args = x.func.id, x.args
            if (name=="confirm" and len(args)==2 and isinstance(args[1],ast.Constant)
                    and type(args[1].value) is int and 1<=args[1].value<=n):
                mask = np.asarray(read(args[0]))
                if mask.dtype.kind!="b" or mask.shape!=(len(bars),):
                    raise ValueError("confirm 需要逐分钟条件")
                length = args[1].value
                sums = np.cumsum(mask.reshape(-1,n),axis=1)
                sums[:,length:] -= sums[:,:-length].copy()
                return (sums==length).ravel()
            if name == "where" and len(args) == 3:
                return np.where(*(read(a) for a in args))
            if name == "abs" and len(args) == 1:
                return np.abs(read(args[0]))
            if (name in ("q","lag") and len(args) == (3 if name == "q" else 2)
                    and isinstance(args[0], ast.Name) and args[0].id in history
                    and all(isinstance(a, ast.Constant) and type(a.value) == int for a in args[1:])):
                field, length = args[0].id, args[1].value
                if name == "q":
                    return quantile(field, length, args[2].value)
                if 1 <= length < n:
                    return pd.Series(values[field]).groupby(np.arange(len(bars))//n).shift(length).to_numpy()
        raise ValueError(f"第{x.lineno}行含不支持的表达式")

    with np.errstate(over="raise", divide="raise", invalid="ignore"):
        for stmt in tree.body:
            if not (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and
                    isinstance(stmt.targets[0], ast.Name) and stmt.targets[0].id not in values):
                raise ValueError(f"第{stmt.lineno}行只允许给新变量赋值")
            values[stmt.targets[0].id] = read(stmt.value)
    for k in ("enter", "leave"):
        if k not in values or np.asarray(values[k]).dtype.kind != "b":
            raise ValueError(f"{k} 必须为布尔条件")
    target = np.broadcast_to(values.get("size", 1.), (len(bars),)).astype(float)
    if not np.all((target > 0) & (target <= 1)):
        raise ValueError("size 超出 (0,1]")
    zone = np.where(values["leave"], 0., np.where(values["enter"], target, np.nan))
    zone[~np.isfinite(values["basis"])] = np.nan
    prev = np.roll(zone, 1)
    prev[::n] = np.nan
    zone[zone == prev] = np.nan
    return pd.DataFrame({"日期":bars.trade_date.to_numpy(), "时间":bars.minute_end.dt.strftime("%H:%M").to_numpy(),
                         "期货":product+slot, "ETF":PRODUCTS[product][1][:6], "信号":side*np.sign(zone),
                         "目标仓位":zone, "允许交易合约":product+slot})
