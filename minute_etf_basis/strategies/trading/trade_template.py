# 仅声明信号与交易决策，实际持仓由引擎根据成交更新。
META = {"role":"trading","id":"trade_template","name":"示例 · 固定目标","description":"重复目标只执行一次。平仓优先，信号消失保留原目标。","products":["IH","IF","IC","IM"],"version":"1.0","author":"Codex","warmup":0}
PARAMS = {
    "size": {"name":"目标仓位比例","default":0.5,"optimize":True,"type":"float","min":0.05,"max":1,"step":0.05},
}


class Strategy(BaseStrategy):
    def prepare(self, history):
        self.last_order = self.last_fill = None
        self.trim = Trigger()

    def on_order(self,ctx,order):
        self.last_order = order.status

    def on_fill(self,ctx,fill):
        self.last_fill = fill["分钟"]

    def on_bar(self,ctx,signal):
        # ctx.lots 是实际手数，ctx.projected_lots 包含尚未成交的订单。
        trim = self.trim.accept(ctx,signal if getattr(signal,'action',None)=='减仓' else None,'首次')
        if isinstance(signal,Hold):
            return Hold("保持原目标")
        if signal.action=="平仓":
            return Target(signal.contract,0,signal.reason)
        if signal.action=="减仓":
            if not trim:
                return Hold("同一减仓条件只执行一次")
            return Target(signal.contract,ctx.position_ratio/2,"按实际仓位减半")
        return Target(signal.contract,self.p.size,signal.reason)
