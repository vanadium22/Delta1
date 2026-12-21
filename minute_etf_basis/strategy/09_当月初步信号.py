"""Initial 00 signal with explicit target exposure, using the same engine as research."""
from minute_etf_basis.lab.rules import front_signals

SPEC = {
    "名称": "当月初步信号",
    "说明": "仅00。默认前30个交易日指数年化，25分位开多期货卖ETF，90分位恢复底仓。目标比例可设0.25、0.5或1。",
    "品种": ["IF", "IH", "IC", "IM"], "行情": ["index_annualized_pct"], "预热": 1, "缓存": False,
    "参数": {"计算合约": {"默认": "00"}, "允许交易合约": {"默认": "00"},
             "触发模式": {"默认":"成交确认","选项":["成交确认","原始穿越","持续条件"]},
             "窗口": {"默认": 30, "最小": 1, "最大": 60},
             "开仓分位": {"默认": 25.0, "最小": 0, "最大": 100},
             "退出分位": {"默认": 90.0, "最小": 0, "最大": 100},
             "目标比例": {"默认": 0.25, "最小": 0.001, "最大": 1.0}}
}


def generate(market, config):
    if list(config.calc) != [config.product+"00"] or config.calc != config.allowed:
        raise ValueError("该模板只计算和交易当月 00")
    p = config.params
    frame = front_signals(market, config.product, config.first, config.last,
                         p["目标比例"], p["窗口"], p["开仓分位"], p["退出分位"])
    frame["条件仓位"] = frame.条件*p["目标比例"]
    frame.attrs["触发模式"] = p["触发模式"]
    return frame
