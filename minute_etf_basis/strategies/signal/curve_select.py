# 仅声明信号与交易决策，实际持仓由引擎根据成交更新。
META = {"role":"signal","id":"curve_select","name":"期限结构择约","description":"比较四档预计持有期内的贴水，改善超过阈值才换月。","products":["IH","IF","IC","IM"],"version":"1.0","author":"Codex","warmup":0}
PARAMS = {
    "days": {"name":"预计持有天数","default":20,"optimize":True,"type":"int","min":5,"max":60,"step":5},
    "edge": {"name":"换月改善基点","default":15,"optimize":True,"type":"int","min":5,"max":100,"step":5},
    "minimum": {"name":"最低贴水基点","default":30,"optimize":True,"type":"int","min":5,"max":200,"step":5},
}


class Strategy(BaseStrategy):
    def on_bar(self,ctx):
        def value(i):
            return -ctx.ratio[i]*min(1,self.p.days/max(1,ctx.tenor[i]))
        eligible = [i for i in range(4) if ctx.allowed[i] and ctx.valid[i] and value(i)>=self.p.minimum]
        held = max(ctx.lots,key=ctx.lots.get,default=None)
        j = ctx.codes.index(held) if held else None
        if held and not ctx.valid[j]:
            return Hold("持仓缺价")
        if eligible:
            best = max(eligible,key=value)
            if held and j!=best and value(best)<value(j)+self.p.edge+ctx.switch_cost:
                return Hold("不足以覆盖换月门槛")
            return Open(ctx.codes[best],"预计贴水较优",value(best))
        if held and ctx.points[j]>=0:
            return Close(held,"贴水消失")
        return Hold("没有合格合约")
