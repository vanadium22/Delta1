# 复制本文件并更换 id、名称和版本。BaseStrategy、Target、Hold 由运行器提供。
META = {
    "id": "dual_basis", "name": "双基差分位择时", "version": "1.0", "author": "Codex",
    "products": ["IH","IF","IC","IM"], "warmup": 90,
    "description": "当月年化和绝对基差同时处于历史低位时开仓，贴水收敛后退出。"
}

PARAMS = {
    "days": {"name":"历史窗口","type":"int","default":45,"min":5,"max":90,"step":5,
             "unit":"交易日","optimize":True,"grid":[20,60,90]},
    "low": {"name":"开仓分位","type":"int","default":20,"min":5,"max":40,"step":5,
            "unit":"%","optimize":True,"grid":[10,30]},
    "high": {"name":"平仓分位","type":"int","default":90,"min":60,"max":95,"step":5,
             "unit":"%","optimize":True,"grid":[75,95]},
    "size": {"name":"目标仓位","type":"float","default":0.5,"min":0.1,"max":1.0,
             "step":0.05,"optimize":True,"grid":[0.25,0.75,1.0]}
}


class Strategy(BaseStrategy):
    def prepare(self, history):
        # 仅包含首笔判断之前的预热行情。可初始化指标及状态。
        self.last_fill = None

    def on_fill(self, ctx, fill):
        self.last_fill = fill

    def on_bar(self, ctx):
        p = self.p
        code = next(iter(ctx.lots), ctx.codes[0])
        j = ctx.codes.index(code)
        if not ctx.valid[j]:
            return Hold("基差缺失")
        if ctx.lots and (ctx.points[j] >= 0 or ctx.annual[j] >= ctx.quantile("annual",p.days,p.high)[j]):
            return Target(code,0,"贴水消失或年化达到止盈分位")
        if not ctx.allowed[j]:
            return Hold("临期禁开或日历不足")
        if not (ctx.points[j] < 0 and ctx.points[j] <= ctx.quantile("points",p.days,p.low)[j]):
            return Hold("绝对贴水不足")
        if ctx.annual[j] <= ctx.quantile("annual",p.days,p.low)[j]:
            return Target(code,p.size,"双基差同时达到开仓分位")
        return Hold("年化贴水不足")
