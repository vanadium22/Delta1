import pandas as pd

SPEC = {
    "名称": "跨月价差选约", "说明": "计算各档年化极差，达到门槛时选择允许交易中年化最高的合约。",
    "品种": ["IF", "IH", "IC", "IM"], "行情": ["index_annualized_pct"], "预热": 0,
    "参数": {"计算合约": {"默认": "00,01,02,03"}, "允许交易合约": {"默认": "00,01"},
           "极差门槛": {"默认": 2.0, "最小": 0.0}, "目标仓位": {"默认": 0.5, "最小": 0.0, "最大": 1.0}}
}


def generate(market, config):
    table = {}
    for c in config.calc:
        rows = market.loc[market.series.eq(c) | market.actual.eq(c)]
        table[c] = rows.set_index("minute_end").index_annualized_pct
    if not set(config.allowed) <= table.keys() or len(table) < 2:
        raise ValueError("至少两档计算行情，且须包含允许交易合约")
    values = pd.DataFrame(table).sort_index()
    spread = values.max(axis=1, skipna=False)-values.min(axis=1, skipna=False)
    choice = values[config.allowed].fillna(float("-inf")).idxmax(axis=1)
    active = spread.ge(config.params["极差门槛"])
    return pd.DataFrame({"日期": values.index.strftime("%Y-%m-%d"), "时间": values.index.strftime("%H:%M"),
                         "期货": choice, "ETF": config.etf, "信号": (-active.astype(float)).where(spread.notna()),
                         "目标仓位": active.astype(float)*config.params["目标仓位"], "指标": spread,
                         "原因": active.map({True: "极差达标", False: "极差回落"})})
