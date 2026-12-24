META = {'id': 'trading_carry',
 'name': '持有及分批 · 逐分钟确认',
 'version': '1.0',
 'author': 'Codex',
 'products': ['IH', 'IF', 'IC', 'IM'],
 'warmup': 0,
 'description': '逐分钟重报目标，条件消失撤余。适配 carry',
 'role': 'trading'}
PARAMS = {'size': {'name': '目标仓位',
          'type': 'float',
          'min': 0.05,
          'max': 1.0,
          'step': 1e-06,
          'default': 1.0,
          'optimize': True,
          'grid': [0.5, 0.75]}}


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
        return Target(signal.contract, 1 if signal.strength == 3 else size if signal.strength >= 2 else size / 2, signal.reason)
