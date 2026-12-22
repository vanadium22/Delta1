# basisalpha_ic_2_v1 —— /basisloop 第 1 轮，IC 第 2 线：自然收敛持有。
# 作者 WorkBuddy，版本 1，首轮新建。
# 假设：绝对贴水处于历史低分位时，基差会随剩余期限缩短而自然收敛；按开仓基差与开仓期限折算的
#       自然衰减速度，可以区分正常持有与超出自然收敛的提前止盈。
# 改动理由：与第 1 线的分位退出不同，本线以开仓记录推算自然收敛，按收敛比例和超速收敛离场。
META = {
    "id": "basisalpha_ic_2_v1", "name": "自然收敛持有", "version": "1", "author": "WorkBuddy",
    "products": ["IC"], "warmup": 90,
    "description": "绝对贴水达历史分位时在贴水最深的可开合约建仓，按自然收敛比例与超速收敛离场。"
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
