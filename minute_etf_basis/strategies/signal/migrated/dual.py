META = {'id': 'signal_dual',
 'name': '双基差分位择时·四指数',
 'version': '1',
 'author': 'WorkBuddy',
 'products': ['IH', 'IF', 'IC', 'IM'],
 'warmup': 90,
 'description': '双基差分位择时（四指数通用版本，卖 ETF 买期货）。',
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
 'low': {'name': '开仓分位',
         'type': 'int',
         'default': 25,
         'min': 5,
         'max': 45,
         'step': 5,
         'unit': '%',
         'optimize': True,
         'grid': [15, 35]},
 'high': {'name': '平仓分位',
          'type': 'int',
          'default': 80,
          'min': 55,
          'max': 95,
          'step': 5,
          'unit': '%',
          'optimize': True,
          'grid': [70, 90]},
 'ratio_low': {'name': '基点分位',
               'type': 'int',
               'default': 30,
               'min': 5,
               'max': 50,
               'step': 5,
               'unit': '%',
               'optimize': True,
               'grid': [20, 40]}}


class Strategy(BaseStrategy):
    def prepare(self, history):
        p = self.p
        if p.low >= p.high:
            raise ValueError("开仓分位必须低于平仓分位")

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
                return Close(code, "贴水消失或年化回到高分位")
            j = self._front(ctx)
            if j >= 0 and ctx.codes[j] != code and self._qualifies(ctx, j, low_a, low_p, low_r):
                return Open(ctx.codes[j], "当月重新满足双基差条件，换约")
            return Open(code, "持有，等待双基差收敛")
        j = self._front(ctx)
        if j < 0:
            return Hold("四档均不可开")
        if not self._qualifies(ctx, j, low_a, low_p, low_r):
            return Hold("当月未同时满足年化、绝对与基点分位")
        return Open(ctx.codes[j], "双基差同时达到开仓分位")
