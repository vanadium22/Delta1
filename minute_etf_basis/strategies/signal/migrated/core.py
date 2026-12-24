META = {'id': 'signal_core',
 'name': '核心仓择时·四指数',
 'version': '1',
 'author': 'WorkBuddy',
 'products': ['IH', 'IF', 'IC', 'IM'],
 'warmup': 90,
 'description': '核心仓择时（四指数通用版本，卖 ETF 买期货）。',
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
 'low': {'name': '加仓分位',
         'type': 'int',
         'default': 25,
         'min': 5,
         'max': 45,
         'step': 5,
         'unit': '%',
         'optimize': True,
         'grid': [15, 35]},
 'mid': {'name': '回落分位',
         'type': 'int',
         'default': 50,
         'min': 30,
         'max': 70,
         'step': 5,
         'unit': '%',
         'optimize': True,
         'grid': [40, 60]}}


class Strategy(BaseStrategy):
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
                return Close(code, "贴水消失，核心仓离场")
            if ctx.annual[k] <= low[k]:
                return Open(code, "深贴水", 2)
            if ctx.annual[k] >= mid[k]:
                return Open(code, "中位回归", 1)
            return Open(code, "区间内延续", 0)
        j = self._front(ctx)
        if j < 0:
            return Hold("四档均不可开")
        if not (ctx.valid[j] and ctx.points[j] < 0 and ctx.annual[j] < 0):
            return Hold("当月无贴水")
        return Open(ctx.codes[j], "首次建仓", 2 if ctx.annual[j] <= low[j] else 1)
