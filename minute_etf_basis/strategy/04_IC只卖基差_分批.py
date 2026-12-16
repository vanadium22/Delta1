"""IC 只卖基差，每次进入阈值区间触发一批。"""
from minute_etf_basis.signals import INTENT_COLUMNS
from minute_etf_basis.strategy import BatchStrategy, intentions


def generate(front, config):
    if not isinstance(config, BatchStrategy) or config.product != "IC":
        raise ValueError("本策略仅支持 IC 分批参数")
    return intentions(front, config)[INTENT_COLUMNS]
