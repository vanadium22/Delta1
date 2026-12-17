"""复制后修改 SPEC 和 generate 即可。"""
import pandas as pd

SPEC = {
    "名称": "单合约阈值", "说明": "期货减指数年化上穿阈值买基差，回落到零平仓。",
    "品种": ["IF", "IH", "IC", "IM"], "行情": ["index_annualized_pct"], "预热": 1,
    "参数": {"计算合约": {"默认": "00"}, "允许交易合约": {"默认": "00"},
           "开仓年化": {"默认": 5.0, "最小": 0.01}, "本次比例": {"默认": 0.25, "最小": 0.01, "最大": 1.0}}
}


def generate(market, config):
    if len(config.calc) != 1 or len(config.allowed) != 1:
        raise ValueError("请各指定一个计算和交易合约")
    x = market.index_annualized_pct
    high = x.ge(config.params["开仓年化"])
    low = x.le(0)
    signal = pd.Series(float("nan"), index=x.index)
    signal[high & ~high.shift(fill_value=False)] = -1
    signal[low & ~low.shift(fill_value=False)] = 0
    return pd.DataFrame({"日期": market.trade_date, "时间": market.minute_end.dt.strftime("%H:%M"),
                         "期货": config.allowed[0], "ETF": config.etf, "信号": signal,
                         "指标": x, "原因": signal.map({-1: "上穿开仓线", 0: "回落至零"}),
                         "本次比例": signal.map({-1: config.params["本次比例"]})})
