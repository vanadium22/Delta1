# basisalpha_im_1_v1 —— /basisloop 第 1 轮，IM 第 1 线：双基差分位择时。
# 作者 WorkBuddy，版本 1，首轮新建。
# 假设：年化贴水与绝对贴水同时处于历史低分位、基点分位同步确认时，当月合约贴水收敛的期望高于成本；
#       贴水消失或年化回到高分位即离场。
# 改动理由：首轮建立双基差基线，只用当月优先的档位，不做换月和分批，便于与其它线对照。
META = {
    "id": "basisalpha_im_1_v1", "name": "双基差分位择时", "version": "1", "author": "WorkBuddy",
    "products": ["IM"], "warmup": 90,
    "description": "当月优先：年化与绝对贴水同时低于历史分位且基点分位确认时建仓，贴水消失或年化回到高分位平仓。"
}

PARAMS = {
    "days": {"name": "历史窗口", "type": "int", "default": 45, "min": 10, "max": 90, "step": 5,
             "unit": "交易日", "optimize": True, "grid": [30, 60]},
    "low": {"name": "开仓分位", "type": "int", "default": 25, "min": 5, "max": 45, "step": 5,
            "unit": "%", "optimize": True, "grid": [15, 35]},
    "high": {"name": "平仓分位", "type": "int", "default": 80, "min": 55, "max": 95, "step": 5,
             "unit": "%", "optimize": True, "grid": [70, 90]},
    "size": {"name": "目标仓位", "type": "float", "default": 0.8, "min": 0.1, "max": 1.0,
             "step": 0.05, "optimize": True, "grid": [0.5, 1.0]},
    "ratio_low": {"name": "基点分位", "type": "int", "default": 30, "min": 5, "max": 50, "step": 5,
                  "unit": "%", "optimize": True, "grid": [20, 40]}
}


class Strategy(BaseStrategy):
    def prepare(self, history):
        p = self.p
        if p.low >= p.high:
            raise ValueError("开仓分位必须低于平仓分位")
        self.target = 0.0

    def _front(self, ctx):
        for j in range(4):
            if ctx.allowed[j]:
                return j
        return -1

    def _qualifies(self, ctx, j, low_a, low_p, low_r):
        return (ctx.valid[j] and ctx.points[j] < 0
                and ctx.annual[j] <= low_a[j]
                and ctx.points[j] <= low_p[j]
                and ctx.ratio[j] <= low_r[j])

    def on_bar(self, ctx):
        p = self.p
        low_a = ctx.quantile("annual", p.days, p.low)
        low_p = ctx.quantile("points", p.days, p.low)
        low_r = ctx.quantile("ratio", p.days, p.ratio_low)
        high_a = ctx.quantile("annual", p.days, p.high)
        if ctx.lots:
            held = [k for k, c in enumerate(ctx.codes) if c in ctx.lots]
            if not held:
                return Hold("持仓合约不在当日四档")
            k = max(held, key=lambda x: ctx.lots[ctx.codes[x]])
            code = ctx.codes[k]
            if not ctx.valid[k]:
                return Hold("基差缺失，保留持仓")
            if ctx.points[k] >= 0 or ctx.annual[k] >= high_a[k]:
                self.target = 0.0
                return Target(code, 0, "贴水消失或年化回到高分位")
            j = self._front(ctx)
            if j >= 0 and ctx.codes[j] != code and self._qualifies(ctx, j, low_a, low_p, low_r):
                self.target = p.size
                return Target(ctx.codes[j], p.size, "当月重新满足双基差条件，换约")
            if self.target <= 0:
                self.target = p.size
            return Target(code, self.target, "持有，等待双基差收敛")
        j = self._front(ctx)
        if j < 0:
            return Hold("四档均不可开")
        if not self._qualifies(ctx, j, low_a, low_p, low_r):
            return Hold("当月未同时满足年化、绝对与基点分位")
        self.target = p.size
        return Target(ctx.codes[j], p.size, "双基差同时达到开仓分位")
