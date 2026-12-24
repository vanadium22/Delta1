"""Compose two reviewed, independent Python sources into one portable Studio snapshot."""
import ast
from dataclasses import dataclass,replace
from . import studio as api

BaseStrategy, Target, Hold = api.BaseStrategy,api.Target,api.Hold
ROLES = ("signal","trading")
MODES = ("首次","持续","间隔","成交后","分层","跟踪")


@dataclass(frozen=True)
class Intent:
    action: str
    contract: str = ""
    reason: str = ""
    strength: float = 1.


def Open(code,reason,strength=1.):
    return Intent("开仓",code,reason,strength)


def Close(code,reason):
    return Intent("平仓",code,reason)


def Reduce(code,reason):
    return Intent("减仓",code,reason)


@dataclass(frozen=True)
class Cancel:
    reason: str = "撤销未完成目标"


@dataclass(frozen=True)
class Task:
    id: int = 0
    target: Target | None = None
    started: int = 0
    attempts: int = 0
    complete: bool = False

    @property
    def unfinished(self):
        return self.target is not None and not self.complete


class Trigger:
    """One instance per strategy and trigger stream. Call once every bar including neutral bars."""
    def __init__(self):
        self.key = self.last = self.level = None

    def accept(self,ctx,signal,mode="成交后",interval=0,depth=0.):
        if mode not in MODES or interval<0 or depth<0:
            raise ValueError("无效触发方式、间隔或分层步长")
        key = (signal.action,signal.contract) if isinstance(signal,Intent) else None
        fresh = key!=self.key
        self.key = key
        if not key:
            return False
        if mode=="首次" and not fresh:
            return False
        if mode=="成交后" and (ctx.task.unfinished or ctx.orders.active or
                               ctx.minutes_since_last_fill<interval):
            return False
        if mode=="分层" and not fresh and self.level is not None and signal.strength<self.level+depth:
            return False
        if mode in ("间隔","成交后") and self.last is not None and ctx.bar-self.last<interval:
            return False
        self.last,self.level = ctx.bar,signal.strength
        return True


def component(text,role):
    spec = api.Spec(text)
    if role not in ROLES or spec.meta.get("role")!=role or spec.output!="target":
        raise ValueError("请选择对应类型的策略文件")
    cls = next(n for n in ast.parse(text).body if isinstance(n,ast.ClassDef) and n.name=="Strategy")
    if not any(isinstance(n,ast.FunctionDef) and n.name=="on_bar" for n in cls.body):
        raise ValueError("缺少 Strategy.on_bar")
    for method in cls.body:
        counts = {"prepare":2,"on_bar":2 if role=="signal" else 3,"on_order":3,"on_fill":3}
        if isinstance(method,ast.FunctionDef) and method.name in counts:
            a = method.args
            n = len(a.args)+len(a.posonlyargs)
            if n-len(a.defaults)>counts[method.name] or (n<counts[method.name] and not a.vararg) or None in a.kw_defaults:
                raise ValueError(f"第 {method.lineno} 行 · {method.name} 参数与{role}模板不匹配")
    return spec


def compose(signal,trading,*,original=None):
    parts = [component(text,role) for text,role in zip((signal,trading),ROLES)]
    a,b = parts
    products = [p for p in api.UNIVERSE if all(p in s.meta["products"] for s in parts)]
    if not products:
        raise ValueError("两个策略没有共同支持的指数")
    meta = dict(id=f"pair_{a.sha[:12]}_{b.sha[:12]}",name=a.meta["name"]+" × "+b.meta["name"],
                author=" / ".join(s.meta["author"] for s in parts),
                version=" / ".join(s.meta["version"] for s in parts),
                description="；".join(s.meta["description"].rstrip("。") for s in parts),
                products=products,warmup=max(s.meta["warmup"] for s in parts),paired=True)
    fields = {role+"_"+key:field for role,s in zip(ROLES,parts) for key,field in s.params.items()}
    if original is not None:
        # A shared algorithm can have different per-index defaults and search grids.
        keys = [k.split("_",1)[1] for k in fields]
        if sorted(keys)!=sorted(original.params) or not set(original.meta["products"])<=set(products):
            raise ValueError("迁移组合参数或品种与原策略不匹配")
        fields = {k:original.params[name] for k,name in zip(fields,keys)}
        meta.update(id="migrated_"+original.sha[:20],name=original.meta["name"]+" · 迁移",
                    original=original.sha,products=original.meta["products"])
    if b.meta.get("normalized"):
        # Freeze legacy conversions with the pair. New files always use unit strength.
        from .manual import source_file
        scales = {"ladder":3, "core":2, "regime":2, "confirmation":2, "carry":2}
        for key,scale in scales.items():
            if a.meta["id"]=="signal_"+key and signal==source_file(api.SOURCES/"signal"/"migrated"/(key+".py")):
                meta.update(scale=scale,legacy_signal=key)
        for key in ("signal_template","dual_rank","curve_select"):
            if a.meta["id"]==key and signal==source_file(api.SOURCES/"signal"/(key+".py")):
                meta.update(legacy_signal="binary")
    # Nest each module in its own scope. Snapshots never follow mutable paths.
    adapter = ""
    if "legacy_signal" in meta:
        adapter = f"    adapter = {meta['legacy_signal']!r}, {meta.get('scale',1)}\n"
    return (f"META = {meta!r}\nPARAMS = {fields!r}\n"
            "from minute_etf_basis.lab.pairs import Paired\n"
            f"class Strategy(Paired):\n{adapter}"
            f"    sources = ({signal!r}, {trading!r})\n")


def build(text,role,params):
    scope = dict(__name__=role,Intent=Intent,BaseStrategy=BaseStrategy,Hold=Hold,Target=Target,Open=Open,
                 Close=Close,Reduce=Reduce,Cancel=Cancel,Trigger=Trigger)
    component(text,role)
    exec(compile(text,role+".py","exec"),scope)
    if not issubclass(scope["Strategy"],BaseStrategy):
        raise ValueError("组件必须继承 BaseStrategy")
    return scope["Strategy"]({k[len(role)+1:]:v for k,v in params.items() if k.startswith(role+"_")})


class Paired(BaseStrategy):
    def __init__(self,params):
        super().__init__(params)
        self.signal,self.trader = [build(t,r,params) for t,r in zip(self.sources,ROLES)]
        self.renew_each_bar = getattr(self.trader,"renew_each_bar",False)
        self.task = Task()
        self.day = None
        self.bar = -1
        self.last_fill = None
        self.trace = False
        self.log = []
        self.events = []
        self.reached = False

    def prepare(self,history):
        for strategy,text,role in zip((self.signal,self.trader),self.sources,ROLES):
            n = component(text,role).meta["warmup"]*240
            strategy.prepare({k:v[len(v)-n:].copy() for k,v in history.items()})

    def planned(self,reason,rows):
        if self.task.unfinished:
            self.task = replace(self.task,attempts=self.task.attempts+1)
            self.reached = not rows and reason=="无需调整或不足一手"
        if self.trace and self.log:
            self.log[-1]["执行"] = reason

    def feedback(self,ctx,tail=False):
        if not tail:
            self.bar += 1
        if ctx.day!=self.day:
            self.task = Task(self.task.id)
            self.reached = False
            self.day = ctx.day
        if ctx.forced:
            self.task = Task(self.task.id)
        if ctx.fills:
            self.last_fill = self.bar
        ctx.bar = self.bar
        ctx.minutes_since_last_fill = self.bar-self.last_fill if self.last_fill is not None else float("inf")
        reached = ctx.goal_lots is not None and {c:n for c,n in ctx.goal_lots.items() if n}==ctx.lots
        if self.task.unfinished and not ctx.orders.active and (self.reached or reached):
            self.task = replace(self.task,complete=True)
        ctx.task = self.task
        ctx.account.target_ratio = self.task.target.position if self.task.target else ctx.position_ratio
        for order in ctx.orders.events:
            if self.trace:
                self.events.append(dict(日期=ctx.day,时间=ctx.time,任务=order.task_id,交易组=order.group,
                    标的=order.code,方向=order.side,状态=order.status,数量=order.size,成交=order.filled,
                    余量=order.remaining,均价=order.average,原因=order.reason))
            for s in (self.signal,self.trader):
                if hasattr(s,"on_order"):
                    s.on_order(ctx,order)
        for f in ctx.fills:
            for s in (self.signal,self.trader):
                s.on_fill(ctx,dict(f))

    def on_bar(self,ctx):
        sig = self.signal.on_bar(ctx)
        if not isinstance(sig,(Intent,Hold)) or isinstance(sig,Intent) and (
                sig.contract not in ctx.codes or sig.action not in ("开仓","减仓","平仓") or not sig.reason):
            raise ValueError("信号应返回 Open、Reduce、Close 或 Hold，合约必须当日挂牌")
        raw = getattr(sig,"strength",None)
        if getattr(sig,"action",None)=="开仓" and hasattr(self,"adapter"):
            kind,scale = self.adapter
            value = 1. if kind=="binary" else raw/scale
            if kind=="core" and raw==0:
                value = getattr(self,"previous_strength",.5)
            if kind=="carry" and raw==3:
                value = 1.
            self.previous_strength = value
            sig = replace(sig,strength=value)
        result = self.trader.on_bar(ctx,sig)
        if ctx.forced and not self.renew_each_bar:
            result = Cancel("系统强平优先")
        old = self.task.target
        if isinstance(result,Cancel):
            self.task = Task(self.task.id)
            self.reached = False
        elif isinstance(result,Target):
            if result.reduce_by is not None and not self.renew_each_bar:
                raise ValueError("组合交易策略请返回绝对目标仓位")
            if old is None or (result.contract,result.position)!=(old.contract,old.position):
                self.task = Task(self.task.id+1,result,self.bar)
                self.reached = False
        elif not isinstance(result,Hold):
            raise ValueError("交易策略应返回 Target、Hold 或 Cancel")
        if self.trace:
            a = ctx.account
            self.log.append(dict(日期=ctx.day,时间=ctx.time,信号=getattr(sig,"action","等待"),
                信号合约=getattr(sig,"contract",""),信号强度=getattr(sig,"strength",None),
                原始强度=raw,信号依据=sig.reason,任务=self.task.id,实际仓位=a.position_ratio,在途仓位=a.pending_ratio,
                预计仓位=a.projected_ratio,目标仓位=self.task.target.position if self.task.target else a.position_ratio,
                合约持仓=str(ctx.lots),预计合约=str(ctx.projected_lots),可卖份=a.free_shares,冻结份=a.frozen_shares,
                在途笔数=len(ctx.orders.active),决策=result.reason,执行="等待在途" if ctx.orders.active else "无新增指令"))
        # Legacy signals expire each bar. Let the simulator deduplicate repeated
        # targets and handle fractional reductions exactly as for standalone files.
        if self.renew_each_bar:
            return Hold(result.reason) if isinstance(result,Cancel) else result
        if self.task.unfinished:
            return replace(self.task.target,reason=result.reason)
        return Hold(result.reason)
