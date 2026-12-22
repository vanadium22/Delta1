# four_index_line4_term_structure_v1 —— 期限结构择约·四指数，四指数统一版本。
# 作者 WorkBuddy，版本 1，2026-12-22 由已有单品种源码改造新建。
# 来源 basisalpha_{if,ic,im}_4_v1.py（/basisloop 首轮第 4 线，单品种版本）。
# 改动理由：研究范围统一为上证50、沪深300、中证500、中证1000 四个指数的卖 ETF 买期货；
#           本文件只扩展 META 的品种声明，策略类与参数逻辑不变，未写死任何 ETF 代码、
#           期货代码、合约乘数或特定价格，合约一律取自 ctx.codes 与当日实际映射。
# 原始单品种文件与历史快照原样保留，未覆盖。

META = {
    "id": "four_index_line4_term_structure_v1", "name": "期限结构择约·四指数", "version": "1", "author": "WorkBuddy",
    "products": ["IH", "IF", "IC", "IM"], "warmup": 90,
    "description": "期限结构择约（四指数通用版本，卖 ETF 买期货）。"
}

PARAMS = {
    "days": {"name": "历史窗口", "type": "int", "default": 45, "min": 10, "max": 90, "step": 5,
             "unit": "交易日", "optimize": True, "grid": [30, 60]},
    "entry_q": {"name": "入场分位", "type": "int", "default": 40, "min": 10, "max": 60, "step": 5,
                "unit": "%", "optimize": True, "grid": [30, 50]},
    "exit_q": {"name": "平仓分位", "type": "int", "default": 75, "min": 55, "max": 95, "step": 5,
               "unit": "%", "optimize": True, "grid": [65, 85]},
    "size": {"name": "目标仓位", "type": "float", "default": 0.8, "min": 0.1, "max": 1.0,
             "step": 0.05, "optimize": True, "grid": [0.5, 1.0]},
    "margin": {"name": "换约边际", "type": "float", "default": 5.0, "min": 0.0, "max": 20.0, "step": 1.0,
               "unit": "基点", "optimize": True, "grid": [2.0, 10.0]},
    "tenor_min": {"name": "最短剩余日数", "type": "int", "default": 5, "min": 1, "max": 20, "step": 1,
                  "unit": "日", "optimize": True, "grid": [3, 8]}
}


class Strategy(BaseStrategy):
    def prepare(self, history):
        p = self.p
        if p.entry_q >= p.exit_q:
            raise ValueError("入场分位必须低于平仓分位")
        self.target = 0.0

    def _value(self, ctx, j):
        tenor = ctx.tenor[j]
        if not (tenor == tenor and tenor > 0):
            return -1e9
        return -ctx.ratio[j] * min(1.0, 10.0 / tenor)

    def _picks(self, ctx):
        return [j for j in range(4)
                if ctx.allowed[j] and ctx.valid[j] and ctx.points[j] < 0
                and ctx.tenor[j] >= self.p.tenor_min]

    def on_bar(self, ctx):
        p = self.p
        entry = ctx.quantile("annual", p.days, p.entry_q)
        leave = ctx.quantile("annual", p.days, p.exit_q)
        picks = self._picks(ctx)
        if ctx.lots:
            held = [k for k, c in enumerate(ctx.codes) if c in ctx.lots]
            if not held:
                return Hold("持仓合约不在当日四档")
            k = max(held, key=lambda x: ctx.lots[ctx.codes[x]])
            code = ctx.codes[k]
            if not ctx.valid[k]:
                return Hold("基差缺失，保留持仓")
            if ctx.points[k] >= 0 or ctx.annual[k] >= leave[k]:
                self.target = 0.0
                return Target(code, 0, "贴水消失或年化回到平仓分位")
            others = [j for j in picks if ctx.codes[j] != code and ctx.annual[j] <= entry[j]]
            best = max(others, key=lambda j: self._value(ctx, j), default=None)
            if best is not None and self._value(ctx, best) > self._value(ctx, k) + ctx.switch_cost + p.margin:
                if self.target <= 0:
                    self.target = p.size
                return Target(ctx.codes[best], self.target, "期限结构更优，换约")
            if self.target <= 0:
                self.target = p.size
            return Target(code, self.target, "持有，等待期限结构变化")
        eligible = [j for j in picks if ctx.annual[j] <= entry[j]]
        if not eligible:
            return Hold("无档位同时满足贴水分位与最短期限")
        j = max(eligible, key=lambda j: self._value(ctx, j))
        self.target = p.size
        return Target(ctx.codes[j], p.size, "按 10 日口径收敛价值选约")