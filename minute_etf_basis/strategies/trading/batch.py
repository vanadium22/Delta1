META = {'role': 'trading', 'id': 'batch', 'name': '分批加仓', 'description': '持续开仓时，上一批完成并冷却后再加一批。', 'products': ['IH', 'IF', 'IC', 'IM'], 'version': '1', 'author': 'Codex', 'warmup': 0, 'normalized': True}
PARAMS = {
    'first': {'name': '首仓比例', 'type': 'float', 'default': 0.2, 'optimize': False, 'min': 0.01, 'max': 1, 'step': 0.01},
    'step': {'name': '每批增加', 'type': 'float', 'default': 0.2, 'optimize': False, 'min': 0.01, 'max': 1, 'step': 0.01},
    'cap': {'name': '仓位上限', 'type': 'float', 'default': 1.0, 'optimize': False, 'min': 0.01, 'max': 1, 'step': 0.01},
    'interval': {'name': '成交后间隔（交易分钟）', 'type': 'int', 'default': 10, 'optimize': False, 'min': 0, 'max': 240, 'step': 1},
}

from minute_etf_basis.lab.standard import Execution


class Strategy(Execution):
    def on_bar(self, ctx, signal):
        return self.decide(ctx, signal, self.size)

    def size(self, ctx, signal):
        p = self.p
        if not ctx.position_ratio:
            return p.first
        if any(code != signal.contract for code in ctx.lots):
            return ctx.position_ratio
        return max(ctx.position_ratio, ctx.account.projected_ratio, ctx.account.target_ratio) + p.step
