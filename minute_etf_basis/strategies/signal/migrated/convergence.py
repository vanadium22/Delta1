META = {'id': 'signal_convergence',
 'name': '自然收敛持有·四指数',
 'version': '1',
 'author': 'WorkBuddy',
 'products': ['IH', 'IF', 'IC', 'IM'],
 'warmup': 90,
 'description': '自然收敛持有（四指数通用版本，卖 ETF 买期货）。',
 'role': 'signal'}
PARAMS = {'days': {'name': '历史窗口',
          'type': 'int',
          'default': 45,
          'min': 10,
          'max': 90,
          'step': 5,
          'unit': '交易日',
          'optimize': True,
          'grid': [30, 60]},
 'low': {'name': '绝对贴水分位',
         'type': 'int',
         'default': 20,
         'min': 5,
         'max': 45,
         'step': 5,
         'unit': '%',
         'optimize': True,
         'grid': [10, 30]},
 'capture': {'name': '收敛比例',
             'type': 'float',
             'default': 0.6,
             'min': 0.2,
             'max': 0.95,
             'step': 0.05,
             'optimize': True,
             'grid': [0.45, 0.8]},
 'overrun': {'name': '超速收敛比例',
             'type': 'float',
             'default': 0.25,
             'min': 0.05,
             'max': 0.6,
             'step': 0.05,
             'optimize': True,
             'grid': [0.15, 0.35]}}


class Strategy(BaseStrategy):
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
                return Open(code, "缺少开仓记录，按目标维持")
            initial = sum(n * b for n, b, _ in entries)
            expected = sum(n * b * ctx.tenor[k] / t for n, b, t in entries)
            mark = ctx.points[k] * total
            captured = (mark - initial) / (-initial) if initial < 0 else 1.0
            if ctx.points[k] >= 0 or captured >= p.capture:
                return Close(code, "贴水消失或自然收敛达标")
            if mark - expected >= p.overrun * abs(initial):
                return Close(code, "收敛快于自然衰减，提前止盈")
            return Open(code, "持有，等待自然收敛")
        j = self._deepest(ctx)
        if j < 0:
            return Hold("无贴水合约")
        if not (ctx.points[j] <= low_p[j] and ctx.annual[j] < 0):
            return Hold("绝对贴水未达分位")
        return Open(ctx.codes[j], "绝对贴水达分位，按自然收敛持有")
