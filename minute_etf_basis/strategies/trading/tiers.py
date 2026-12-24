META = {'role': 'trading', 'id': 'tiers', 'name': '四档仓位', 'description': '按强度向上取整到上限的 25%、50%、75%、100%。', 'products': ['IH', 'IF', 'IC', 'IM'], 'version': '1', 'author': 'Codex', 'warmup': 0, 'normalized': True}
PARAMS = {
    'cap': {'name': '仓位上限', 'type': 'float', 'default': 1.0, 'optimize': False, 'min': 0.01, 'max': 1, 'step': 0.01},
}

from minute_etf_basis.lab.standard import Execution


class Strategy(Execution):
    def on_bar(self, ctx, signal):
        return self.decide(ctx, signal, self.size)

    def size(self, ctx, signal):
        from math import ceil
        return self.p.cap * ceil(signal.strength * 4) / 4
