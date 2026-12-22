"""Long index futures against ETF inventory. Decisions see only lagged statistics and current marks."""
from collections import defaultdict, deque
from dataclasses import dataclass
from functools import lru_cache
from math import isfinite

import numpy as np
import pandas as pd

from ..execution import MULTIPLIER
from ..signals import TIMES
from ..strategy import restrictions


@dataclass(frozen=True)
class Rule:
    family: int
    days: int = 45
    low: int = 20
    high: int = 90
    size: float = 1.
    # Independent overrides allow new combinations of entry, sizing, exit and selection.
    entry: str = ""
    allocation: str = ""
    selection: str = ""
    exit: str = ""
    capture: float = .65

    def __post_init__(self):
        choices = ((self.entry, ("", "annual","points","ratio","both")),
                   (self.allocation, ("","fixed","ladder","core")),
                   (self.selection, ("","front","best","roll")),
                   (self.exit, ("","annual","points","ratio","time","split")))
        if (type(self.size) not in (int,float) or type(self.capture) not in (int,float)
                or type(self.family) is not int or not 0 <= self.family <= 9
                or any(type(x) is not int for x in (self.days,self.low,self.high))
                or not 5 <= self.days <= 90 or not 0 < self.low < self.high < 100
                or not .05 <= self.size <= 1 or not .1 <= self.capture <= .95
                or any(k not in options for k,options in choices)):
            raise ValueError("候选规则超出范围")


class Market:
    def __init__(self, raw, calendar, policy):
        self.days = sorted(raw.trade_date.unique())
        self.offset = {d:i*240 for i,d in enumerate(self.days)}
        self.product = raw["product"].iloc[0]
        slots = [raw.loc[raw.slot.eq(f"{i:02}")].sort_values("minute_end") for i in range(4)]
        for bars in slots:
            if (bars.trade_date.tolist() != np.repeat(self.days,240).tolist()
                    or bars.minute_end.dt.strftime("%H:%M").tolist() != list(TIMES)*len(self.days)
                    or not bars.groupby("trade_date").contract.nunique().eq(1).all()
                    or bars.anchor_date.iloc[240::240].tolist() != self.days[:-1]):
                raise ValueError("四档行情不完整或历史交易日断档")
        self.codes = [tuple(s.contract.iloc[i].removesuffix(".CFE") for s in slots)
                      for i in range(0,len(slots[0]),240)]
        self.allowed = np.array([[not restrictions(calendar,d,s.expiry.iloc[i*240],policy)[1]
                                  for s in slots] for i,d in enumerate(self.days)])
        def column(name):
            return np.column_stack([s[name].to_numpy(dtype=float,na_value=np.nan) for s in slots])
        self.tenor = column("remaining_days")
        self.spot = column("etf_spot_points")
        self.points = column("etf_basis_points")
        self.annual = column("etf_annualized_pct")
        self.ratio = 10000*self.points/np.where(self.spot>0,self.spot,np.nan)
        self.valid = np.isfinite(self.annual) & np.isfinite(self.ratio) & (column("future_close")>0)
        self.fields = ("points", "annual", "ratio", "spot", "tenor", "valid", "future_close",
                       "index_close", "etf_close", "future_volume", "etf_volume_shares")
        for name in self.fields[6:]:
            setattr(self, name, column(name) if name in raw else np.full_like(self.points,np.nan))
        self.lines = lru_cache(maxsize=36)(self._lines)

    def _lines(self, field, days, q):
        x = getattr(self,field)
        out = np.full((len(self.days),4),np.nan)
        for i in range(days,len(out)):
            # No current-session observations, including for intraday confirmations.
            sample = x[(i-days)*240:i*240]
            for j in range(4):
                col = sample[:,j]
                clean = col[np.isfinite(col)]
                if len(clean):
                    out[i,j] = np.percentile(clean,q)
        return out


class Signals:
    def __init__(self, market, rule, cfg):
        self.m, self.rule = market,rule
        self.queue = defaultdict(deque)
        self.natural = self.extra = 0.
        self.unattributed = 0
        self.switch_cost = 10000*(cfg.open_fee+max(cfg.close_fee,cfg.today_fee)+2*cfg.future_slip)
        f = rule.family
        self.method = rule.entry or {2:"points",3:"both",8:"ratio",9:"both"}.get(f,"annual")
        self.allocation = rule.allocation or {5:"ladder",7:"core"}.get(f,"fixed")
        self.selection = rule.selection or {8:"best",9:"roll"}.get(f,"front")
        self.leave = rule.exit or {2:"points",4:"time",6:"split",8:"ratio"}.get(f,"annual")
        def threshold(field,q):
            return market.lines(field,rule.days,q)
        main = "annual" if self.method=="both" else self.method
        self.low = threshold(main,rule.low)
        self.deep = threshold(main,rule.low/2)
        self.second = threshold("points",rule.low) if self.method=="both" else None
        self.x = getattr(market,main)
        field = "annual" if self.leave in ("time","split") else self.leave
        self.y = getattr(market,field)
        self.high = threshold(field,rule.high)
        self.mid = threshold(field,50)

    def settle(self, day, fills):
        m = self.m
        for fill in fills:
            code = fill["实际标的"]
            if not code.startswith(m.product):
                continue
            i = m.offset[day]+TIMES.index(fill["分钟"])
            j = m.codes[i//240].index(code)
            n = fill["数量"]
            point, days = m.points[i,j],m.tenor[i,j]
            q = self.queue[code]
            if fill["方向"]=="买开":
                if days<=0:
                    raise ValueError("到期日禁止开仓")
                q.append([n,point,days])
            elif fill["方向"]=="卖平":
                while n:
                    lots,entry,tenor = q[0]
                    matched = min(n,lots)
                    if all(isfinite(x) for x in (point,entry,tenor)) and tenor>0 and days>0:
                        natural = -entry*(1-days/tenor)
                        mult = matched*MULTIPLIER[m.product]
                        self.natural += natural*mult
                        self.extra += (point-entry-natural)*mult
                    else:
                        # Missing anchor NAV leaves basis blank for a whole session; skip
                        # attribution instead of aborting an otherwise valid simulation.
                        self.unattributed += matched
                    n -= matched
                    q[0][0] -= matched
                    if not q[0][0]:
                        q.popleft()
            else:
                raise ValueError("发现非多头期货成交")

    def __call__(self, day, minute, lots, fills):
        if fills:
            self.settle(day,fills)
        m,r = self.m,self.rule
        i = m.offset[day]+minute
        d = i//240
        codes = m.codes[d]
        held = [j for j,c in enumerate(codes) if lots.get(c,0)>0]
        if sum(lots.values()) != sum(lots[codes[j]] for j in held):
            raise ValueError("持仓与实际合约不符")
        def event(j,target):
            return [dict(期货=codes[j],信号=int(target>0),目标仓位=target)]
        if r.family==0:
            return event(0,1.) if m.allowed[d,0] else []
        def qualifies(j):
            return (m.allowed[d,j] and m.valid[i,j] and m.points[i,j]<0
                    and self.x[i,j]<=self.low[d,j]
                    and (self.second is None or m.points[i,j]<=self.second[d,j]))
        # Compare only a common horizon; a high annual rate near expiry may have few points left.
        def value(j):
            return -m.ratio[i,j]*min(1.,10/m.tenor[i,j])
        if held:
            j = max(held,key=lambda k:lots[codes[k]])
            if not m.valid[i,j]:
                return []
            if self.leave in ("time","split"):
                q = self.queue[codes[j]]
                remaining = sum(n*b for n,b,t in q)
                expected = sum(n*b*m.tenor[i,j]/t for n,b,t in q)
                mark = m.points[i,j]*lots[codes[j]]
                captured = (mark-remaining)/(-remaining) if remaining<0 else 0.
                if captured>=r.capture or mark>=0:
                    return event(j,0.)
                if self.leave=="time" and mark-expected>=abs(remaining)*.25:
                    return event(j,0.)
                if self.leave=="split" and captured>=r.capture/2:
                    # Never add to an underfilled position on a take-profit signal.
                    return [dict(期货=codes[j],信号=0,本次比例=.5)]
            elif self.y[i,j]>=self.high[d,j] or m.points[i,j]>=0:
                return event(j,0.)
            if self.selection=="roll":
                choices = [k for k in range(4) if qualifies(k)]
                if choices:
                    best = max(choices,key=value)
                    if value(best)>value(j)+self.switch_cost+5:
                        return event(best,r.size)
            if self.allocation=="core" and self.y[i,j]>=self.mid[d,j]:
                return event(j,r.size/2) if m.allowed[d,j] else []
            if not qualifies(j):
                return []
        else:
            choices = [k for k in (range(4) if self.selection!="front" else (0,)) if qualifies(k)]
            if not choices:
                return []
            j = max(choices,key=value)
        size = r.size
        if self.allocation=="ladder" and self.x[i,j]>self.deep[d,j]:
            size /= 2
        return event(j,size)
