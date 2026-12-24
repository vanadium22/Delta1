"""Post-match snapshots for the minute simulator. No reference to mutable Order or Book escapes."""
from dataclasses import dataclass
from types import SimpleNamespace


@dataclass(frozen=True)
class OrderView:
    day: str
    group: str
    code: str
    side: str
    size: int
    filled: int
    remaining: int
    start: str
    end: str
    algo: str
    rate: float
    status: str
    reason: str
    submitted: str
    task_id: int
    average: float | None = None

    @property
    def signed(self):
        return self.remaining if self.side.startswith("买") else -self.remaining


def working(o,t,cfg):
    return not o.cancelled_at and o.filled<o.size and (t<o.end or cfg.fast and t<o.fast_end)


class Feedback:
    def __init__(self):
        self.live = {}
        self.events = []
        self.prices = {}
        self.reason = ""

    def submit(self,orders,t,task_id):
        for o in orders:
            key = o.day,o.group,o.code
            self.live[key] = o,t,task_id,None
            self.record(key,"SUBMITTED")

    def record(self,key,status):
        o,start,task_id,prior = self.live[key]
        price = self.prices.get(key,0)/o.filled if o.filled else None
        view = OrderView(*key,o.side,o.size,o.filled,o.size-o.filled,o.start,o.end,o.algo,
                         o.rate,status,o.reason,start,task_id,price)
        if prior!=view:
            self.events.append(view)
        self.live[key] = o,start,task_id,view
        return view

    def rejected(self,day,t,code,reason,task_id):
        self.events.append(OrderView(day,"",code,"",0,0,0,t,t,"",0,"REJECTED",reason,t,task_id))

    def snapshot(self,book,etf,day,t,cfg,base,available,lots,fills,forced,goal,*,closing=False):
        for f in fills:
            key = f["日期"],f["交易组"],f["实际标的"]
            if key in self.live:
                self.prices[key] = self.prices.get(key,0)+f["数量"]*f["成交价"]
        active = []
        pending = {}
        frozen = 0
        for key,(o,*_) in list(self.live.items()):
            if o.filled>=o.size:
                status = "FILLED"
            elif o.cancelled_at:
                status = "CANCELLED"
            elif closing or not working(o,t,cfg):
                status = "EXPIRED"
            else:
                status = "PARTIAL" if o.filled else "WORKING"
            v = self.record(key,status)
            if status in ("PARTIAL","WORKING"):
                active.append(v)
                pending[v.code] = pending.get(v.code,0)+v.signed
                if v.code==etf and v.signed<0:
                    frozen -= v.signed
            else:
                del self.live[key]
                self.prices.pop(key,None)
        projected = dict(lots)
        for code,n in pending.items():
            if code!=etf:
                projected[code] = projected.get(code,0)+n
        positions = {}
        for code in lots.keys() | projected.keys():
            n = lots.get(code,0)
            entries = book.lots.get((code,1),())
            old = sum(q for d,q,_ in entries if d<day)
            closes = sum(v.remaining for v in active if v.code==code and v.side.endswith("平"))
            positions[code] = SimpleNamespace(lots=n,prior=old,today=n-old,closable=max(0,n-closes),
                average=sum(q*price for _,q,price in entries)/n if n else None,
                pending=pending.get(code,0),projected=projected[code])
        stock = base+book.net(etf)
        actual = (base-stock)/base
        change = -pending.get(etf,0)/base
        account = SimpleNamespace(base_shares=base,current_shares=stock,available_shares=available,
            frozen_shares=frozen,free_shares=max(0,available-frozen),position_ratio=actual,
            pending_ratio=change,projected_ratio=actual+change,fees=book.fees)
        orders = SimpleNamespace(active=tuple(active),events=tuple(self.events))
        self.events.clear()
        return dict(account=account,positions=positions,orders=orders,projected_lots=projected,
                    fills=tuple(dict(f) for f in fills),position_ratio=actual,forced=forced,
                    goal_lots=None if goal is None else dict(goal),last_decision=self.reason)
