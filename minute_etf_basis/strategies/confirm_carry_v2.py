# confirm_carry_v2 —— 确认式贴水持有·四指数，四指数统一版本。
# 作者 WorkBuddy，版本 2.0，2026-12-22 由已有单品种源码改造新建。
# 来源 confirm_carry_v1.py（/strategy 单版本，声明 IF、IC、IM）。
# 改动理由：研究范围统一为上证50、沪深300、中证500、中证1000 四个指数的卖 ETF 买期货；
#           本文件只扩展 META 的品种声明，策略类与参数逻辑不变，未写死任何 ETF 代码、
#           期货代码、合约乘数或特定价格，合约一律取自 ctx.codes 与当日实际映射。
# 原始单品种文件与历史快照原样保留，未覆盖。

META = {
    "id": "confirm_carry_v2", "name": "确认式贴水持有·四指数", "version": "2.0", "author": "WorkBuddy",
    "products": ["IH", "IF", "IC", "IM"], "warmup": 90,
    "description": "确认式贴水持有（四指数通用版本，卖 ETF 买期货）。"
}

PARAMS = {
    "days": {"name": "历史窗口", "type": "int", "default": 45, "min": 10, "max": 90, "step": 5,
             "unit": "交易日", "optimize": True, "grid": [30, 60]},
    "low": {"name": "开仓分位", "type": "int", "default": 25, "min": 5, "max": 45, "step": 5,
            "unit": "%", "optimize": True, "grid": [15, 35]},
    "high": {"name": "平仓分位", "type": "int", "default": 80, "min": 60, "max": 95, "step": 5,
             "unit": "%", "optimize": True, "grid": [70, 90]},
    "size": {"name": "目标仓位", "type": "float", "default": 0.8, "min": 0.1, "max": 1.0, "step": 0.05,
             "optimize": True, "grid": [0.5, 1.0]},
    "confirm": {"name": "确认分钟", "type": "int", "default": 10, "min": 1, "max": 60, "step": 1,
                "unit": "分钟", "optimize": True, "grid": [5, 30]},
    "capture": {"name": "收敛比例", "type": "float", "default": 0.6, "min": 0.2, "max": 0.95, "step": 0.05,
                "optimize": True, "grid": [0.45, 0.8]},
    "prem": {"name": "ETF相对指数下限", "type": "float", "default": -10.0, "min": -30.0, "max": 30.0,
             "step": 5.0, "unit": "基点", "optimize": True, "grid": [0.0, 5.0]}
}


class Strategy(BaseStrategy):
    def prepare(self, history):
        p = self.p
        if p.low >= p.high:
            raise ValueError("开仓分位必须低于平仓分位")
        self.target = 0.0
        self.trimmed = False
        self.code = ""
        self.exit_code = ""
        self.exit_day = ""

    def on_fill(self, ctx, fill):
        # 成交结果以 ctx.lots 与 ctx.entries 为准，不额外保存状态。
        return None

    def _clean(self, values):
        return [x for x in values if x == x and -1e18 < x < 1e18]

    def _value(self, ctx, j):
        # 折算为 10 日口径的预期收敛基点，用于跨合约比较。
        tenor = ctx.tenor[j]
        if not (tenor == tenor and tenor > 0):
            return -1e9
        return -ctx.ratio[j] * min(1.0, 10.0 / tenor)

    def _premium(self, ctx, j):
        index = ctx.index_close[j]
        if not (index == index and index > 0):
            return -1e9
        return (ctx.spot[j] / index - 1.0) * 10000.0

    def _confirmed(self, ctx, j, threshold):
        p = self.p
        past = self._clean([row[j] for row in ctx.trailing("annual", p.confirm)])
        if len(past) * 2 < p.confirm:
            return False
        if sum(past) / len(past) > threshold:
            return False
        lows = self._clean([row[j] for row in ctx.trailing("points", p.confirm)])
        return bool(lows) and ctx.points[j] >= min(lows)

    def _entry(self, ctx, j, low_annual):
        if not (ctx.valid[j] and ctx.allowed[j] and ctx.points[j] < 0):
            return False
        if not ctx.annual[j] <= low_annual[j]:
            return False
        if not self._confirmed(ctx, j, low_annual[j]):
            return False
        return self._premium(ctx, j) >= self.p.prem

    def _deep(self, ctx, j, deep_annual, low_points):
        return ctx.annual[j] <= deep_annual[j] and ctx.points[j] <= low_points[j]

    def on_bar(self, ctx):
        p, codes = self.p, ctx.codes
        low_annual = ctx.quantile("annual", p.days, p.low)
        deep_annual = ctx.quantile("annual", p.days, p.low / 2)
        low_points = ctx.quantile("points", p.days, p.low)
        high_annual = ctx.quantile("annual", p.days, p.high)
        half = p.size / 2
        if not ctx.lots:
            self.target, self.trimmed, self.code = 0.0, False, ""
            picks = [k for k in range(4)
                     if self._entry(ctx, k, low_annual)
                     and not (codes[k] == self.exit_code and ctx.day == self.exit_day)]
            if not picks:
                return Hold("无合约同时满足分位、确认与定价条件")
            j = max(picks, key=lambda k: self._value(ctx, k))
            self.code = codes[j]
            self.trimmed = False
            self.target = p.size if self._deep(ctx, j, deep_annual, low_points) else half
            return Target(codes[j], self.target, "年化与绝对贴水达分位并经盘中确认")
        held = [k for k, c in enumerate(codes) if c in ctx.lots]
        if not held:
            return Hold("持仓合约不在当日四档")
        j = max(held, key=lambda k: ctx.lots[codes[k]])
        code = codes[j]
        if code != self.code:
            # 引擎强平或换约后重新接管，按目标仓位恢复。
            self.code, self.trimmed, self.target = code, False, p.size
        if not ctx.valid[j]:
            return Hold("基差缺失，保留持仓")
        entries = ctx.entries.get(code, ())
        total = sum(n for n, _, _ in entries)
        if total <= 0:
            return Target(code, self.target, "缺少开仓记录，按目标维持")
        initial = sum(n * b for n, b, _ in entries)
        mark = ctx.points[j] * total
        captured = (mark - initial) / (-initial) if initial < 0 else 1.0
        if ctx.points[j] >= 0:
            self.exit_code, self.exit_day = code, ctx.day
            return Target(code, 0, "贴水消失")
        if captured >= p.capture:
            self.exit_code, self.exit_day = code, ctx.day
            return Target(code, 0, "自然收敛达到目标比例")
        if ctx.annual[j] >= high_annual[j]:
            self.exit_code, self.exit_day = code, ctx.day
            return Target(code, 0, "年化贴水回到高分位")
        if not self.trimmed and self.target > half and captured >= p.capture / 2:
            self.trimmed = True
            self.target = half
            return Target(code, self.target, "收敛过半，分批止盈")
        best = max((k for k in range(4) if codes[k] != code and self._entry(ctx, k, low_annual)),
                   key=lambda k: self._value(ctx, k), default=None)
        if best is not None and self._value(ctx, best) > self._value(ctx, j) + ctx.switch_cost + 5.0:
            self.code = codes[best]
            return Target(codes[best], self.target, "远月贴水覆盖换月成本")
        if not self.trimmed and self.target < p.size and ctx.allowed[j] \
                and self._deep(ctx, j, deep_annual, low_points):
            self.target = p.size
            return Target(code, self.target, "贴水加深，加仓至目标仓位")
        return Target(code, self.target, "持有，等待收敛")