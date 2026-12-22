# four_index_line6_regime_adaptive_v1 —— 状态自适应贴水·四指数，四指数统一版本。
# 作者 WorkBuddy，版本 1，2026-12-22 由已有单品种源码改造新建。
# 来源 basisalpha_{if,ic,im}_6_v1.py（/basisloop 首轮第 6 线，单品种版本）。
# 改动理由：研究范围统一为上证50、沪深300、中证500、中证1000 四个指数的卖 ETF 买期货；
#           本文件只扩展 META 的品种声明，策略类与参数逻辑不变，未写死任何 ETF 代码、
#           期货代码、合约乘数或特定价格，合约一律取自 ctx.codes 与当日实际映射。
# 原始单品种文件与历史快照原样保留，未覆盖。

META = {
    "id": "four_index_line6_regime_adaptive_v1", "name": "状态自适应贴水·四指数", "version": "1", "author": "WorkBuddy",
    "products": ["IH", "IF", "IC", "IM"], "warmup": 90,
    "description": "状态自适应贴水（四指数通用版本，卖 ETF 买期货）。"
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
    "lookback": {"name": "状态窗口", "type": "int", "default": 30, "min": 5, "max": 120, "step": 5,
                 "unit": "分钟", "optimize": True, "grid": [15, 60]},
    "stop": {"name": "走阔止损比例", "type": "float", "default": 0.35, "min": 0.1, "max": 0.9,
             "step": 0.05, "optimize": True, "grid": [0.2, 0.5]},
    "vol_cut": {"name": "高波动阈值", "type": "float", "default": 8.0, "min": 2.0, "max": 30.0,
                "step": 1.0, "unit": "基点", "optimize": True, "grid": [5.0, 12.0]}
}


class Strategy(BaseStrategy):
    def prepare(self, history):
        p = self.p
        if p.low >= p.high:
            raise ValueError("开仓分位必须低于平仓分位")
        self.target = 0.0

    def _stats(self, ctx, j):
        col = [row[j] for row in ctx.trailing("points", self.p.lookback)]
        clean = [x for x in col if x == x and -1e18 < x < 1e18]
        if len(clean) < 2:
            return None, None
        mean = sum(clean) / len(clean)
        var = sum((x - mean) ** 2 for x in clean) / len(clean)
        return mean, var ** 0.5

    def _pick(self, ctx):
        best, value = -1, -1e9
        for j in range(4):
            if not (ctx.allowed[j] and ctx.valid[j] and ctx.points[j] < 0):
                continue
            tenor = ctx.tenor[j]
            if not (tenor == tenor and tenor > 0):
                continue
            v = -ctx.ratio[j] * min(1.0, 10.0 / tenor)
            if v > value:
                best, value = j, v
        return best

    def on_bar(self, ctx):
        p = self.p
        low = ctx.quantile("annual", p.days, p.low)
        deep = ctx.quantile("annual", p.days, p.low / 2)
        high = ctx.quantile("annual", p.days, p.high)
        if ctx.lots:
            held = [k for k, c in enumerate(ctx.codes) if c in ctx.lots]
            if not held:
                return Hold("持仓合约不在当日四档")
            k = max(held, key=lambda x: ctx.lots[ctx.codes[x]])
            code = ctx.codes[k]
            if not ctx.valid[k]:
                return Hold("基差缺失，保留持仓")
            if ctx.points[k] >= 0 or ctx.annual[k] >= high[k]:
                self.target = 0.0
                return Target(code, 0, "贴水消失或年化回到高分位")
            entries = ctx.entries.get(code, ())
            total = sum(n for n, _, _ in entries)
            initial = sum(n * b for n, b, _ in entries)
            mark = ctx.points[k] * total
            if total > 0 and initial < 0 and mark - initial <= -p.stop * abs(initial):
                self.target = 0.0
                return Target(code, 0, "贴水走阔超过止损比例")
            if self.target <= 0:
                self.target = p.size
            return Target(code, self.target, "持有，按状态跟踪")
        j = self._pick(ctx)
        if j < 0:
            return Hold("无贴水合约")
        mean, sd = self._stats(ctx, j)
        if mean is None:
            return Hold("状态窗口样本不足")
        spot = ctx.spot[j]
        vol = sd / spot * 10000 if (spot == spot and spot > 0) else 0.0
        threshold = deep[j] if vol > p.vol_cut else low[j]
        if not (ctx.annual[j] <= threshold and ctx.points[j] >= mean):
            return Hold("未同时满足分位、波动状态与止跌确认")
        self.target = p.size if vol <= p.vol_cut else p.size / 2
        return Target(ctx.codes[j], self.target, "状态自适应建仓")