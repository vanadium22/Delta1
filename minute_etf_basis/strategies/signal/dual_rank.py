# 仅声明信号与交易决策，实际持仓由引擎根据成交更新。
META = {"role":"signal","id":"dual_rank","name":"双分位确认","description":"当月绝对和年化贴水同时偏深，年化回归后退出。","products":["IH","IF","IC","IM"],"version":"1.0","author":"Codex","warmup":90}
PARAMS = {
    "days": {"name":"历史天数","default":30,"optimize":True,"type":"int","min":5,"max":90,"step":5},
    "low": {"name":"开仓分位 %","default":15,"optimize":True,"type":"int","min":5,"max":40,"step":5},
    "high": {"name":"退出分位 %","default":80,"optimize":True,"type":"int","min":60,"max":95,"step":5},
}


class Strategy(BaseStrategy):
    def on_bar(self, ctx):
        code = next(iter(ctx.lots), ctx.codes[0])
        j = ctx.codes.index(code)
        p = self.p
        if not ctx.valid[j]:
            return Hold("缺少基差")
        if ctx.points[j]>=0 or ctx.annual[j]>=ctx.quantile("annual",p.days,p.high)[j]:
            return Close(code,"回到高分位")
        if ctx.allowed[j] and all(getattr(ctx,k)[j]<=ctx.quantile(k,p.days,p.low)[j] for k in ("annual","points")):
            return Open(code,"双分位确认",-ctx.annual[j])
        return Hold("等待双确认")
