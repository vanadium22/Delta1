# 仅声明信号与交易决策，实际持仓由引擎根据成交更新。
META = {"role":"trading","id":"steps","name":"分批成交与重复触发","description":"按底仓比例分批。未完成时可补单、撤余或等待。","products":["IH","IF","IC","IM"],"version":"1.0","author":"Codex","warmup":0}
PARAMS = {
    "mode": {"name":"重复触发","default":"成交后","optimize":False,"type":"str","choices":["首次","持续","间隔","成交后","分层","跟踪"]},
    "first": {"name":"首次比例","default":0.2,"optimize":True,"type":"float","min":0.05,"max":1,"step":0.05},
    "step": {"name":"加仓比例","default":0.2,"optimize":True,"type":"float","min":0.05,"max":1,"step":0.05},
    "cap": {"name":"最大比例","default":0.8,"optimize":True,"type":"float","min":0.05,"max":1,"step":0.05},
    "cut": {"name":"减仓比例","default":0.5,"optimize":True,"type":"float","min":0.05,"max":1,"step":0.05},
    "interval": {"name":"间隔交易分钟","default":5,"optimize":True,"type":"int","min":0,"max":240,"step":1},
    "depth": {"name":"强度增量","default":2,"optimize":True,"type":"int","min":1,"max":100,"step":1},
    "lost": {"name":"信号消失","default":"继续补单","optimize":False,"type":"str","choices":["继续补单","撤销剩余","仅等待在途"]},
    "life": {"name":"有效分钟","default":60,"optimize":True,"type":"int","min":1,"max":240,"step":1},
    "tries": {"name":"最多尝试次数","default":6,"optimize":True,"type":"int","min":1,"max":50,"step":1},
}


class Strategy(BaseStrategy):
    def prepare(self,history):
        self.gate = Trigger()
        self.reduce = Trigger()
        self.stopped = None

    def on_bar(self,ctx,signal):
        p,t = self.p,ctx.task
        action = getattr(signal,"action","等待")
        fire = self.gate.accept(ctx,signal if action=="开仓" else None,p.mode,p.interval,p.depth)
        trim = self.reduce.accept(ctx,signal if action=="减仓" else None,"首次")
        key = (ctx.day,getattr(signal,"contract",None))
        if action!="开仓" or key!=self.stopped:
            self.stopped = None
        if action=="平仓":
            return Target(signal.contract,0,"撤销冲突订单并清仓")
        if trim:
            return Target(signal.contract,ctx.position_ratio*(1-p.cut),"按实仓减仓")
        if t.unfinished:
            if t.target.position==0:
                return Hold("等待平仓完成")
            if ctx.bar-t.started>=p.life or (not ctx.orders.active and t.attempts>=p.tries):
                if action=="开仓" and signal.contract==t.target.contract:
                    self.stopped = key
                return Cancel("目标到期或次数耗尽")
            if action=="等待" and (p.lost=="撤销剩余" or p.lost=="仅等待在途" and not ctx.orders.active):
                return Cancel("条件消失，停止补单")
        if self.stopped:
            return Hold("次数或时限已到，等待信号重置")
        if not fire:
            return Hold("等待原目标或下一次触发")
        if p.mode=="跟踪":
            return Target(signal.contract,p.cap,"跟踪固定上限")
        base = max(ctx.position_ratio,ctx.account.projected_ratio,ctx.account.target_ratio)
        size = min(p.cap,round(base+p.step,8) if base else p.first)
        if t.target and t.target.contract!=signal.contract and base:
            size = min(base,p.cap)
        return Target(signal.contract,size,"接收开仓信号 · "+p.mode)
