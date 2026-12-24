META = {'id': 'trading_core',
 'name': '核心与增强 · 逐分钟确认',
 'version': '1',
 'author': 'WorkBuddy',
 'products': ['IH', 'IF', 'IC', 'IM'],
 'warmup': 0,
 'description': '逐分钟重报目标，条件消失撤余。适配 core',
 'role': 'trading'}
PARAMS = {'size': {'name': '目标仓位',
          'type': 'float',
          'default': 0.8,
          'min': 0.2,
          'max': 1.0,
          'step': 0.05,
          'optimize': True,
          'grid': [0.6, 1.0]},
 'core': {'name': '核心仓',
          'type': 'float',
          'default': 0.35,
          'min': 0.1,
          'max': 0.6,
          'step': 0.05,
          'optimize': True,
          'grid': [0.2, 0.5]}}


class Strategy(BaseStrategy):
    # 每分钟重新确认条件。沿用旧策略的撤余和重复目标确认时序。
    renew_each_bar = True

    def prepare(self, history):
        if self.p.core > self.p.size:
            raise ValueError("核心仓不能大于目标仓位")
        self.target = 0.

    def on_bar(self, ctx, signal):
        if isinstance(signal, Hold):
            return Cancel(signal.reason)
        if signal.action == "平仓":
            self.target = 0.
            return Target(signal.contract, 0, signal.reason)
        if signal.action == "减仓":
            return Target(signal.contract, 0, signal.reason, reduce_by=0.5)
        size = self.p.size

        core = self.p.core
        want = size if signal.strength >= 2 else core if signal.strength else self.target or core
        if not ctx.lots:
            reason = "贴水达分位，直接建到目标仓位" if want > core else "建立核心仓"
        elif abs(want - self.target) > 1e-9:
            reason = "贴水达分位放大仓位" if want > core else "回到核心仓"
        else:
            reason = "持有核心仓与择时仓位"
        self.target = want
        return Target(signal.contract, want, reason)
