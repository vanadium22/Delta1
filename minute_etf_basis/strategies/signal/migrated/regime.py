META = {'id': 'signal_regime',
 'name': '状态自适应贴水·四指数',
 'version': '1',
 'author': 'WorkBuddy',
 'products': ['IH', 'IF', 'IC', 'IM'],
 'warmup': 90,
 'description': '状态自适应贴水（四指数通用版本，卖 ETF 买期货）。',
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
 'lookback': {'name': '状态窗口',
              'type': 'int',
              'default': 30,
              'min': 5,
              'max': 120,
              'step': 5,
              'unit': '分钟',
              'optimize': True,
              'grid': [15, 60]},
 'stop': {'name': '走阔止损比例',
          'type': 'float',
          'default': 0.35,
          'min': 0.1,
          'max': 0.9,
          'step': 0.05,
          'optimize': True,
          'grid': [0.2, 0.5]},
 'vol_cut': {'name': '高波动阈值',
             'type': 'float',
             'default': 8.0,
             'min': 2.0,
             'max': 30.0,
             'step': 1.0,
             'unit': '基点',
             'optimize': True,
             'grid': [5.0, 12.0]}}


class Strategy(BaseStrategy):
    def prepare(self, history):
        p = self.p
        if p.low >= p.high:
            raise ValueError("开仓分位必须低于平仓分位")
        self.regime = 0.0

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
                self.regime = 0.0
                return Close(code, "贴水消失或年化回到高分位")
            entries = ctx.entries.get(code, ())
            total = sum(n for n, _, _ in entries)
            initial = sum(n * b for n, b, _ in entries)
            mark = ctx.points[k] * total
            if total > 0 and initial < 0 and mark - initial <= -p.stop * abs(initial):
                self.regime = 0.0
                return Close(code, "贴水走阔超过止损比例")
            if self.regime <= 0:
                self.regime = 2
            return Open(code, "持有，按状态跟踪", self.regime)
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
        self.regime = 2 if vol <= p.vol_cut else 1
        return Open(ctx.codes[j], "状态自适应建仓", self.regime)
