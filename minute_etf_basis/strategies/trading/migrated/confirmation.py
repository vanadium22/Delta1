META = {'id': 'trading_confirmation',
 'name': '确认分档 · 逐分钟确认',
 'version': '2.0',
 'author': 'WorkBuddy',
 'products': ['IH', 'IF', 'IC', 'IM'],
 'warmup': 0,
 'description': '逐分钟重报目标，条件消失撤余。适配 confirmation',
 'role': 'trading'}
PARAMS = {'size': {'name': '目标仓位',
          'type': 'float',
          'default': 0.8,
          'min': 0.1,
          'max': 1.0,
          'step': 0.05,
          'optimize': True,
          'grid': [0.5, 1.0]}}


class Strategy(BaseStrategy):
    # 每分钟重新确认条件。沿用旧策略的撤余和重复目标确认时序。
    renew_each_bar = True

    def on_bar(self, ctx, signal):
        if isinstance(signal, Hold):
            return Cancel(signal.reason)
        if signal.action == "平仓":
            return Target(signal.contract, 0, signal.reason)
        if signal.action == "减仓":
            return Target(signal.contract, 0, signal.reason, reduce_by=0.5)
        size = self.p.size
        return Target(signal.contract, size if signal.strength >= 2 else size / 2, signal.reason)
