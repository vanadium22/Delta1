META = {'id': 'signal_carry',
 'name': '三品种贴水 S0–S9',
 'version': '1.0',
 'author': 'Codex',
 'products': ['IH', 'IF', 'IC', 'IM'],
 'warmup': 90,
 'description': 'S0 持有，1 年化，2 点差，3 双基差，4 时间，5 阶梯，6 分批止盈，7 核心仓，8 择约，9 换月。',
 'role': 'signal'}
PARAMS = {'family': {'name': '策略编号 S', 'type': 'int', 'min': 0, 'max': 9, 'step': 1, 'default': 3, 'optimize': False},
 'days': {'name': '历史窗口',
          'unit': '日',
          'type': 'int',
          'min': 5,
          'max': 90,
          'step': 1,
          'default': 45,
          'optimize': True,
          'grid': [20, 60, 90]},
 'low': {'name': '开仓分位',
         'type': 'int',
         'min': 1,
         'max': 98,
         'step': 1,
         'default': 20,
         'optimize': True,
         'grid': [10, 30]},
 'high': {'name': '平仓分位',
          'type': 'int',
          'min': 2,
          'max': 99,
          'step': 1,
          'default': 90,
          'optimize': True,
          'grid': [70, 95]},
 'capture': {'name': '收敛比例',
             'type': 'float',
             'min': 0.1,
             'max': 0.95,
             'step': 1e-06,
             'default': 0.65,
             'optimize': True,
             'grid': [0.5, 0.8]},
 'entry': {'name': '开仓指标',
           'type': 'str',
           'default': '',
           'choices': ['', 'annual', 'points', 'ratio', 'both'],
           'optimize': False},
 'allocation': {'name': '仓位',
                'type': 'str',
                'default': '',
                'choices': ['', 'fixed', 'ladder', 'core'],
                'optimize': False},
 'selection': {'name': '选约',
               'type': 'str',
               'default': '',
               'choices': ['', 'front', 'best', 'roll'],
               'optimize': False},
 'exit': {'name': '退出',
          'type': 'str',
          'default': '',
          'choices': ['', 'annual', 'points', 'ratio', 'time', 'split'],
          'optimize': False}}


class Strategy(BaseStrategy):
    def prepare(self, history):
        p = self.p
        if p.low >= p.high:
            raise ValueError("开仓分位必须低于平仓分位")
        self.entry = p.entry or {2:"points",3:"both",8:"ratio",9:"both"}.get(p.family,"annual")
        self.allocation = p.allocation or {5:"ladder",7:"core"}.get(p.family,"fixed")
        self.selection = p.selection or {8:"best",9:"roll"}.get(p.family,"front")
        self.exit = p.exit or {2:"points",4:"time",6:"split",8:"ratio"}.get(p.family,"annual")

    def on_bar(self, ctx):
        p, codes = self.p, ctx.codes
        if p.family == 0:
            return Open(codes[0],"当月持有",3) if ctx.allowed[0] else Hold("禁开")
        x = "annual" if self.entry=="both" else self.entry
        y = "annual" if self.exit in ("time","split") else self.exit

        def qualifies(j):
            return (ctx.allowed[j] and ctx.valid[j] and ctx.points[j]<0
                    and getattr(ctx,x)[j]<=ctx.quantile(x,p.days,p.low)[j]
                    and (self.entry!="both" or ctx.points[j]<=ctx.quantile("points",p.days,p.low)[j]))

        def value(j):
            return -ctx.ratio[j]*min(1.,10/ctx.tenor[j])

        if ctx.lots:
            j = max((k for k,c in enumerate(codes) if c in ctx.lots),key=lambda k:ctx.lots[codes[k]])
            code = codes[j]
            if not ctx.valid[j]:
                return Hold("缺基差")
            if self.exit in ("time","split"):
                entries = ctx.entries[code]
                initial = sum(n*b for n,b,t in entries)
                expected = sum(n*b*ctx.tenor[j]/t for n,b,t in entries)
                mark = ctx.points[j]*ctx.lots[code]
                captured = (mark-initial)/(-initial) if initial<0 else 0.
                if captured>=p.capture or mark>=0:
                    return Close(code, "贴水收敛")
                if self.exit=="time" and mark-expected>=abs(initial)*.25:
                    return Close(code, "超出自然收敛")
                if self.exit=="split" and captured>=p.capture/2:
                    return Reduce(code,"分批止盈")
            elif getattr(ctx,y)[j]>=ctx.quantile(y,p.days,p.high)[j] or ctx.points[j]>=0:
                return Close(code, "分位退出")
            if self.selection=="roll":
                best = max(filter(qualifies,range(4)),key=value,default=None)
                if best is not None and value(best)>value(j)+ctx.switch_cost+5:
                    return Open(codes[best],"换月收益覆盖成本",2)
            if self.allocation=="core" and getattr(ctx,y)[j]>=ctx.quantile(y,p.days,50)[j]:
                return Open(code,"保留核心仓",1) if ctx.allowed[j] else Hold("临期")
            if not qualifies(j):
                return Hold("持有，未达加仓条件")
        else:
            slots = range(4) if self.selection!="front" else (0,)
            j = max(filter(qualifies,slots),key=value,default=None)
            if j is None:
                return Hold("无可开仓合约达到贴水条件")
        level = 2
        if self.allocation=="ladder" and getattr(ctx,x)[j]>ctx.quantile(x,p.days,p.low/2)[j]:
            level = 1
        return Open(codes[j],"满足贴水条件",level)
