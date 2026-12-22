# four_index_line2_natural_convergence_v1 —— 自然收敛持有·四指数，四指数统一版本。
# 作者 WorkBuddy，版本 1，2026-12-22 由已有单品种源码改造新建。
# 来源 basisalpha_{if,ic,im}_2_v1.py（/basisloop 首轮第 2 线，单品种版本）。
# 改动理由：研究范围统一为上证50、沪深300、中证500、中证1000 四个指数的卖 ETF 买期货；
#           本文件只扩展 META 的品种声明，策略类与参数逻辑不变，未写死任何 ETF 代码、
#           期货代码、合约乘数或特定价格，合约一律取自 ctx.codes 与当日实际映射。
# 原始单品种文件与历史快照原样保留，未覆盖。

META = {
    "id": "four_index_line2_natural_convergence_v1", "name": "自然收敛持有·四指数", "version": "1", "author": "WorkBuddy",
    "products": ["IH", "IF", "IC", "IM"], "warmup": 90,
    "description": "自然收敛持有（四指数通用版本，卖 ETF 买期货）。"
}

PARAMS = {
    "days": {"name": "历史窗口", "type": "int", "default": 45, "min": 10, "max": 90, "step": 5,
             "unit": "交易日", "optimize": True, "grid": [30, 60]},
    "low": {"name": "绝对贴水分位", "type": "int", "default": 20, "min": 5, "max": 45, "step": 5,
            "unit": "%", "optimize": True, "grid": [10, 30]},
    "capture": {"name": "收敛比例", "type": "float", "default": 0.6, "min": 0.2, "max": 0.95,
                "step": 0.05, "optimize": True, "grid": [0.45, 0.8]},
    "overrun": {"name": "超速收敛比例", "type": "float", "default": 0.25, "min": 0.05, "max": 0.6,
                "step": 0.05, "optimize": True, "grid": [0.15, 0.35]},
    "size": {"name": "目标仓位", "type": "float", "default": 0.8, "min": 0.1, "max": 1.0,
             "step": 0.05, "optimize": True, "grid": [0.5, 1.0]}
}


class Strategy(BaseStrategy):
    def prepare(self, history):
        self.target = 0.0

    def _deepest(self, ctx):
        best, value = -1, 0.0
        for j in range(4):
            if ctx.allowed[j] and ctx.valid[j] and ctx.points[j] < 0 and ctx.points[j] < value:
                best, value = j, ctx.points[j]
        return best

    def on_bar(self, ctx):
        p = self.p
        low_p = ctx.quantile("points", p.days, p.low)
        if ctx.lots:
            held = [k for k, c in enumerate(ctx.codes) if c in ctx.lots]
            if not held:
                return Hold("持仓合约不在当日四档")
            k = max(held, key=lambda x: ctx.lots[ctx.codes[x]])
            code = ctx.codes[k]
            if not ctx.valid[k]:
                return Hold("基差缺失，保留持仓")
            entries = ctx.entries.get(code, ())
            total = sum(n for n, _, _ in entries)
            if total <= 0:
                if self.target <= 0:
                    self.target = p.size
                return Target(code, self.target, "缺少开仓记录，按目标维持")
            initial = sum(n * b for n, b, _ in entries)
            expected = sum(n * b * ctx.tenor[k] / t for n, b, t in entries)
            mark = ctx.points[k] * total
            captured = (mark - initial) / (-initial) if initial < 0 else 1.0
            if ctx.points[k] >= 0 or captured >= p.capture:
                self.target = 0.0
                return Target(code, 0, "贴水消失或自然收敛达标")
            if mark - expected >= p.overrun * abs(initial):
                self.target = 0.0
                return Target(code, 0, "收敛快于自然衰减，提前止盈")
            if self.target <= 0:
                self.target = p.size
            return Target(code, self.target, "持有，等待自然收敛")
        j = self._deepest(ctx)
        if j < 0:
            return Hold("无贴水合约")
        if not (ctx.points[j] <= low_p[j] and ctx.annual[j] < 0):
            return Hold("绝对贴水未达分位")
        self.target = p.size
        return Target(ctx.codes[j], p.size, "绝对贴水达分位，按自然收敛持有")