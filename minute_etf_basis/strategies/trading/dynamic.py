META = {'role': 'trading', 'id': 'dynamic', 'name': '动态跟踪', 'description': '按上限乘强度调仓，过滤小幅波动。', 'products': ['IH', 'IF', 'IC', 'IM'], 'version': '1', 'author': 'Codex', 'warmup': 0, 'normalized': True}
PARAMS = {
    'cap': {'name': '仓位上限', 'type': 'float', 'default': 1.0, 'optimize': False, 'min': 0.01, 'max': 1, 'step': 0.01},
    'minimum': {'name': '最小调仓差额', 'type': 'float', 'default': 0.05, 'optimize': False, 'min': 0, 'max': 1, 'step': 0.01},
    'interval': {'name': '成交后间隔（交易分钟）', 'type': 'int', 'default': 10, 'optimize': False, 'min': 0, 'max': 240, 'step': 1},
}

from minute_etf_basis.lab.standard import Execution


class Strategy(Execution):
    def on_bar(self, ctx, signal):
        return self.decide(ctx, signal, self.size)

    def size(self, ctx, signal):
        return self.p.cap * signal.strength
