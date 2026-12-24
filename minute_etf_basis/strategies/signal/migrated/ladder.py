META = {'id': 'signal_ladder',
 'name': '阶梯仓位加仓·四指数',
 'version': '1',
 'author': 'WorkBuddy',
 'products': ['IH', 'IF', 'IC', 'IM'],
 'warmup': 90,
 'description': '阶梯仓位加仓（四指数通用版本，卖 ETF 买期货）。',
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
 'low': {'name': '首档分位',
         'type': 'int',
         'default': 30,
         'min': 5,
         'max': 45,
         'step': 5,
         'unit': '%',
         'optimize': True,
         'grid': [20, 40]},
 'high': {'name': '清仓分位',
          'type': 'int',
          'default': 75,
          'min': 55,
          'max': 95,
          'step': 5,
          'unit': '%',
          'optimize': True,
          'grid': [65, 85]},
 'deep': {'name': '深档系数',
          'type': 'float',
          'default': 0.5,
          'min': 0.2,
          'max': 0.8,
          'step': 0.1,
          'optimize': True,
          'grid': [0.3, 0.7]}}


class Strategy(BaseStrategy):
    def prepare(self, history):
        p = self.p
        if p.low >= p.high:
            raise ValueError("首档分位必须低于清仓分位")
        self.level = 0

    def _pick(self, ctx):
        best, value = -1, 0.0
        for j in range(4):
            if ctx.allowed[j] and ctx.valid[j] and ctx.points[j] < 0 and ctx.annual[j] < value:
                best, value = j, ctx.annual[j]
        return best

    def _depth(self, value, q1, q2, q3):
        if value <= q3:
            return 3
        if value <= q2:
            return 2
        if value <= q1:
            return 1
        return 0

    def on_bar(self, ctx):
        p = self.p
        q1 = ctx.quantile("annual", p.days, p.low)
        q2 = ctx.quantile("annual", p.days, p.low * p.deep)
        q3 = ctx.quantile("annual", p.days, p.low * p.deep * p.deep)
        mid = ctx.quantile("annual", p.days, 50)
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
                self.level = 0
                return Close(code, "贴水消失或年化回到清仓分位")
            depth = self._depth(ctx.annual[k], q1[k], q2[k], q3[k])
            level = self.level if self.level > 0 else 1
            if depth > level:
                level = depth
            elif ctx.annual[k] >= mid[k] and level > 1:
                level -= 1
            if level != self.level:
                self.level = level
                return Open(code, "阶梯仓位调整为 %d 档" % level, self.level)
            return Open(code, "持有当前档位", self.level)
        j = self._pick(ctx)
        if j < 0:
            return Hold("无贴水合约")
        depth = self._depth(ctx.annual[j], q1[j], q2[j], q3[j])
        if depth < 1:
            return Hold("年化贴水未达首档分位")
        self.level = depth
        return Open(ctx.codes[j], "阶梯建仓 %d 档" % depth, self.level)
