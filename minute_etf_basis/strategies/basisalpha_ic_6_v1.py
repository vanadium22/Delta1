# basisalpha_ic_6_v1 —— /basisloop 第 1 轮，IC 第 6 线：状态自适应贴水。
# 作者 WorkBuddy，版本 1，首轮新建。
# 假设：贴水波动率处于高位时，低分位信号更容易继续走阔，需要更深分位、更小仓位和更严格止跌确认；
#       贴水相对开仓水平走阔超过止损比例时，退出比继续等待收敛更划算。
# 改动理由：前五线用固定分位与固定仓位，本线按盘中波动状态切换入场深度与仓位，并加入走阔止损。
META = {
    "id": "basisalpha_ic_6_v1", "name": "状态自适应贴水", "version": "1", "author": "WorkBuddy",
    "products": ["IC"], "warmup": 90,
    "description": "按盘中贴水波动状态切换入场深度与仓位，要求贴水止跌，贴水走阔超过止损比例离场。"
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
    "vol_cut": {"name": "高波动阈值", "type": "float", "default": 10.0, "min": 2.0, "max": 30.0,
                "step": 1.0, "unit": "基点", "optimize": False}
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
