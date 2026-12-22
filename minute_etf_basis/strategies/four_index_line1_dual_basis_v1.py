# four_index_line1_dual_basis_v1 —— 双基差分位择时·四指数，四指数统一版本。
# 作者 WorkBuddy，版本 1，2026-12-22 由已有单品种源码改造新建。
# 来源 basisalpha_{if,ic,im}_1_v1.py（/basisloop 首轮第 1 线，单品种版本）。
# 改动理由：研究范围统一为上证50、沪深300、中证500、中证1000 四个指数的卖 ETF 买期货；
#           本文件只扩展 META 的品种声明，策略类与参数逻辑不变，未写死任何 ETF 代码、
#           期货代码、合约乘数或特定价格，合约一律取自 ctx.codes 与当日实际映射。
# 原始单品种文件与历史快照原样保留，未覆盖。

META = {
    "id": "four_index_line1_dual_basis_v1", "name": "双基差分位择时·四指数", "version": "1", "author": "WorkBuddy",
    "products": ["IH", "IF", "IC", "IM"], "warmup": 90,
    "description": "双基差分位择时（四指数通用版本，卖 ETF 买期货）。"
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