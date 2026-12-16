"""按指数减期货的年化分位生成买卖两侧事件。持仓上下限由交易决策控制。"""
from minute_etf_basis.signals import INTENT_COLUMNS
from minute_etf_basis.strategy import BatchStrategy, intentions


def generate(front, config):
    if not isinstance(config, BatchStrategy):
        raise ValueError("请填写分批参数")
    return intentions(front, config)[INTENT_COLUMNS]
