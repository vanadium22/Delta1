"""指数年化进入低分位时做多，进入高分位时平仓。"""
from minute_etf_basis.strategy import intentions
from minute_etf_basis.signals import INTENT_COLUMNS


def generate(front, config):
    return intentions(front, config)[INTENT_COLUMNS]
