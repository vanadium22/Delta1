META = {'role': 'trading', 'id': 'fixed', 'name': '固定仓位', 'description': '首次达到上限，同一目标不叠加。', 'products': ['IH', 'IF', 'IC', 'IM'], 'version': '1', 'author': 'Codex', 'warmup': 0, 'normalized': True}
PARAMS = {
    'cap': {'name': '仓位上限', 'type': 'float', 'default': 1.0, 'optimize': False, 'min': 0.01, 'max': 1, 'step': 0.01},
}

from minute_etf_basis.lab.standard import Execution


class Strategy(Execution):
    def on_bar(self, ctx, signal):
        return self.decide(ctx, signal, self.size)

    def size(self, ctx, signal):
        return self.p.cap
