# basisalpha_ic_5_v1 —— /basisloop 第 1 轮，IC 第 5 线：核心仓择时。
# 作者 WorkBuddy，版本 1，首轮新建。
# 假设：只要当月仍有贴水就保留核心仓，贴水达低分位时放大到目标仓位，回到中位以上回到核心仓，
#       可以减少空仓时间并把仓位暴露集中在贴水较深阶段。
# 改动理由：与前四线的空仓等待不同，本线检验常驻核心仓加择时叠加是否优于纯择时。
META = {
    "id": "basisalpha_ic_5_v1", "name": "核心仓择时", "version": "1", "author": "WorkBuddy",
    "products": ["IC"], "warmup": 90,
    "description": "当月有贴水即持核心仓，年化达低分位放大到目标仓位，回到中位以上回到核心仓，贴水消失清仓。"
}

PARAMS = {
    "days": {"name": "历史窗口", "type": "int", "default": 45, "min": 10, "max": 90, "step": 5,
             "unit": "交易日", "optimize": True, "grid": [30, 60]},
    "low": {"name": "加仓分位", "type": "int", "default": 25, "min": 5, "max": 45, "step": 5,
            "unit": "%", "optimize": True, "grid": [15, 35]},
    "mid": {"name": "回落分位", "type": "int", "default": 50, "min": 30, "max": 70, "step": 5,
            "unit": "%", "optimize": True, "grid": [40, 60]},
    "size": {"name": "目标仓位", "type": "float", "default": 0.8, "min": 0.2, "max": 1.0,
             "step": 0.05, "optimize": True, "grid": [0.6, 1.0]},
    "core": {"name": "核心仓", "type": "float", "default": 0.35, "min": 0.1, "max": 0.6, "step": 0.05,
             "optimize": True, "grid": [0.2, 0.5]}
}


class Strategy(BaseStrategy):
    def prepare(self, history):
        p = self.p
        if p.core > p.size:
            raise ValueError("核心仓不能大于目标仓位")
        self.target = 0.0

    def _front(self, ctx):
        for j in range(4):
            if ctx.allowed[j]:
                return j
        return -1

    def on_bar(self, ctx):
        p = self.p
        low = ctx.quantile("annual", p.days, p.low)
        mid = ctx.quantile("annual", p.days, p.mid)
        if ctx.lots:
            held = [k for k, c in enumerate(ctx.codes) if c in ctx.lots]
            if not held:
                return Hold("持仓合约不在当日四档")
            k = max(held, key=lambda x: ctx.lots[ctx.codes[x]])
            code = ctx.codes[k]
            if not ctx.valid[k]:
                return Hold("基差缺失，保留持仓")
            if ctx.points[k] >= 0:
                self.target = 0.0
                return Target(code, 0, "贴水消失，核心仓离场")
            if ctx.annual[k] <= low[k]:
                want = p.size
            elif ctx.annual[k] >= mid[k]:
                want = p.core
            else:
                want = self.target if self.target > 0 else p.core
            if abs(want - self.target) > 1e-9:
                self.target = want
                return Target(code, want, "贴水达分位放大仓位" if want > p.core else "回到核心仓")
            return Target(code, self.target, "持有核心仓与择时仓位")
        j = self._front(ctx)
        if j < 0:
            return Hold("四档均不可开")
        if not (ctx.valid[j] and ctx.points[j] < 0 and ctx.annual[j] < 0):
            return Hold("当月无贴水")
        self.target = p.size if ctx.annual[j] <= low[j] else p.core
        reason = "贴水达分位，直接建到目标仓位" if self.target > p.core else "建立核心仓"
        return Target(ctx.codes[j], self.target, reason)
