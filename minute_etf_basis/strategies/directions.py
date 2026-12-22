# 只输出方向。每组中的 +1 为买，-1 为卖，未指定数量、开平或执行方式。
META = {"id":"direction_example","name":"方向示例 · ETF / 期货 / 跨月","version":"1.0",
        "author":"Codex","products":["IH","IF","IC","IM"],"warmup":0,"output":"signals",
        "description":"每日 10:00 输出一次方向，演示单腿及同品种跨月组合，不模拟成交。"}
PARAMS = {
    "kind":{"name":"信号类型","type":"str","default":"跨月","choices":["ETF","期货","跨月"],"optimize":False},
    "side":{"name":"首腿方向","type":"int","default":1,"min":-1,"max":1,"step":2,"choices":[1,-1],"optimize":False},
    "first":{"name":"首腿档位","type":"int","default":0,"min":0,"max":3,"step":1,"optimize":False},
    "second":{"name":"次腿档位","type":"int","default":2,"min":0,"max":3,"step":1,"optimize":False}
}


class Strategy(BaseStrategy):
    def on_bar(self, ctx):
        if ctx.time!="10:00":
            return Hold()
        p = self.p
        if p.kind=="ETF":
            return Signal({ctx.etf:p.side},"ETF 单腿")
        first = ctx.codes[p.first]
        if p.kind=="期货":
            return Signal({first:p.side},"期货单腿")
        if p.first==p.second:
            raise ValueError("跨月须选择不同档位")
        return Signal({first:p.side,ctx.codes[p.second]:-p.side},"跨月价差")
