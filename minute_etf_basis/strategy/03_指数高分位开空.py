"""高分位开空，低分位平仓，非触发分钟保留空值。"""
from minute_etf_basis.strategy import intentions
from minute_etf_basis.signals import INTENT_COLUMNS


def generate(front, config):
    data = intentions(front, config)[INTENT_COLUMNS].copy()
    data["信号"] = data.信号.map({0: -1, 1: 0})
    return data
