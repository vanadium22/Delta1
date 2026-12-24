META = {'role': 'trading', 'id': 'core', 'name': '核心仓增强', 'description': '弱信号回核心仓，强信号加至上限。', 'products': ['IH', 'IF', 'IC', 'IM'], 'version': '1', 'author': 'Codex', 'warmup': 0, 'normalized': True}
PARAMS = {
    'base': {'name': '核心仓比例', 'type': 'float', 'default': 0.4, 'optimize': False, 'min': 0.01, 'max': 1, 'step': 0.01},
    'threshold': {'name': '增强强度门槛', 'type': 'float', 'default': 0.75, 'optimize': False, 'min': 0.01, 'max': 1, 'step': 0.01},
    'cap': {'name': '仓位上限', 'type': 'float', 'default': 1.0, 'optimize': False, 'min': 0.01, 'max': 1, 'step': 0.01},
}

from minute_etf_basis.lab.standard import Execution


class Strategy(Execution):
    def on_bar(self, ctx, signal):
        return self.decide(ctx, signal, self.size)

    def size(self, ctx, signal):
        return self.p.cap if signal.strength >= self.p.threshold else self.p.base
