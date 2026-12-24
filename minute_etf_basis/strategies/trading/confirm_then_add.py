# 自定义交易示例。只在第一批确实成交、没有在途且信号持续时加一次。
META = {"role":"trading","id":"confirm_then_add","name":"成交确认后再加一批","description":"先试仓，成交后等待指定分钟，只再加一次。条件消失即撤余，保留实仓。","products":["IH","IF","IC","IM"],"version":"1.0","author":"Codex","warmup":0}
PARAMS = {
    "initial": {"name":"试仓比例","default":0.2,"optimize":True,"type":"float","min":0.05,"max":1,"step":0.05},
    "extra": {"name":"第二批比例","default":0.3,"optimize":True,"type":"float","min":0.05,"max":1,"step":0.05},
    "wait": {"name":"成交后等待分钟","default":10,"optimize":True,"type":"int","min":1,"max":120,"step":1},
}


class Strategy(BaseStrategy):
    def prepare(self,history):
        self.trim = Trigger()

    def on_bar(self,ctx,signal):
        action = getattr(signal,"action",None)
        trim = self.trim.accept(ctx,signal if action=="减仓" else None,"首次")
        if action=="平仓":
            return Target(signal.contract,0,"撤余并清仓")
        if trim:
            return Target(signal.contract,ctx.position_ratio/2,"实仓减半")
        if ctx.task.unfinished and ctx.task.target.position==0:
            return Hold("等待平仓")
        if action!="开仓":
            if action is None and ctx.task.unfinished:
                return Cancel("失去条件，取消余量")
            return Hold("保留实仓")
        if ctx.orders.active or ctx.task.unfinished:
            return Hold("已有任务，不叠加委托")
        if not ctx.lots:
            return Target(signal.contract,self.p.initial,"试仓")
        if signal.contract not in ctx.lots:
            return Target(signal.contract,ctx.position_ratio,"按实仓换月")
        if ctx.minutes_since_last_fill < self.p.wait:
            return Hold("成交后观察")
        cap = min(1.,round(self.p.initial+self.p.extra,8))
        if ctx.account.projected_ratio>=cap:
            return Hold("达到目标")
        return Target(signal.contract,cap,"确认成交后补至两批总量")
