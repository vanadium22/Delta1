# Independent direction events. No position sizing, balancing or implied fills.
from dataclasses import dataclass
from numbers import Integral

import pandas as pd

from ..signals import ETF, TIMES, normalize_signals, symbol, write_signals

FIELDS = ["日期","时间","交易组","标的","信号","原因"]


@dataclass(frozen=True)
class Signal:
    legs: dict
    reason: str


def rows(day, i, product, contracts, signal):
    if not isinstance(signal,Signal) or not isinstance(signal.legs,dict) or not signal.legs:
        raise ValueError("方向策略应返回非空 Signal 或 Hold")
    if not isinstance(signal.reason,str) or not signal.reason.strip():
        raise ValueError("请填写信号原因")
    seen, result = set(), []
    for name,direction in signal.legs.items():
        code = symbol(name)
        if code in ETF:
            if ETF[code]!=product:
                raise ValueError("ETF 与策略品种不符")
        elif code.startswith(product) and len(code)==4:
            code = contracts[int(code[-2:])]
        elif not code.startswith(product) or code not in contracts:
            raise ValueError(f"{day} {code} 不在当前品种挂牌合约中")
        if code in seen:
            raise ValueError("同组实际标的重复")
        if isinstance(direction,bool) or not isinstance(direction,Integral) or direction not in (-1,1):
            raise ValueError("买卖方向只能为 +1 或 -1")
        seen.add(code)
        result.append([day,TIMES[i],f"{i+1:03}",code,int(direction),signal.reason.strip()])
    return result


def export_v1(events, instructions, destination):
    # Require a complete, explicit schedule for every leg. Never interpolate a missing order.
    frame = normalize_signals(instructions)
    expected = {}
    for day,t,group,code,direction,_ in events[FIELDS].itertuples(index=False,name=None):
        key = day,group,code
        if key in expected or direction not in (1,-1):
            raise ValueError("重复或无效信号")
        expected[key] = (direction,t)
    for r in frame.itertuples():
        match = expected.pop((r.日期,r.交易组,r.标的),None)
        if not match or match[0]!=(1 if r.方向.startswith("买") else -1) or r.开始<=match[1]:
            raise ValueError("指令须与信号日期、组、合约及方向一致，且在信号之后开始")
    if expected:
        raise ValueError("存在未指定执行方案的信号腿")
    return write_signals(frame,destination)


def collect(runtime,sessions,progress):
    from .studio import Hold
    events = []
    for day,_,_ in sessions:
        progress(day)
        market = runtime.market
        codes = market.codes[market.offset[day]//240]
        for i in range(len(TIMES)):
            ctx = runtime.context(day,i,{})
            ctx.signal_only = True
            result = runtime.strategy.on_bar(ctx)
            if not isinstance(result,Hold):
                events.extend(rows(day,i,market.product,codes,result))
    return pd.DataFrame(events,columns=FIELDS)
