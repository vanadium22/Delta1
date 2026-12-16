"""以 ETF 折算年化代替指数年化。"""
from dataclasses import replace

from minute_etf_basis.strategy import intentions
from minute_etf_basis.signals import INTENT_COLUMNS


def generate(front, config):
    return intentions(front, replace(config, spot="etf"))[INTENT_COLUMNS]
