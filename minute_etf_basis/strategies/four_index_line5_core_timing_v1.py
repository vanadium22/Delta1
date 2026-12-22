# four_index_line5_core_timing_v1 —— 核心仓择时·四指数，四指数统一版本。
# 作者 WorkBuddy，版本 1，2026-12-22 由已有单品种源码改造新建。
# 来源 basisalpha_{if,ic,im}_5_v1.py（/basisloop 首轮第 5 线，单品种版本）。
# 改动理由：研究范围统一为上证50、沪深300、中证500、中证1000 四个指数的卖 ETF 买期货；
#           本文件只扩展 META 的品种声明，策略类与参数逻辑不变，未写死任何 ETF 代码、
#           期货代码、合约乘数或特定价格，合约一律取自 ctx.codes 与当日实际映射。
# 原始单品种文件与历史快照原样保留，未覆盖。

META = {
    "id": "four_index_line5_core_timing_v1", "name": "核心仓择时·四指数", "version": "1", "author": "WorkBuddy",
    "products": ["IH", "IF", "IC", "IM"], "warmup": 90,
    "description": "核心仓择时（四指数通用版本，卖 ETF 买期货）。"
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