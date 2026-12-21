"""Human-readable adapter for approved AI research parameters."""
from minute_etf_basis.lab.rules import signals

SPEC = {
    "名称": "自动研究规则", "说明": "从策略库载入或手填参数。方向 1 卖ETF买期货，-1 买ETF卖期货。比例用小数。",
    "品种": ["IF", "IH", "IC", "IM"], "行情": ["index_annualized_pct", "etf_annualized_pct"],
    "预热": 1, "缓存": False,
    "参数": {
        "计算合约": {"默认": "00,01"}, "允许交易合约": {"默认": "00,01"},
        "因子": {"默认": "指数", "选项": ["指数", "ETF", "期限差", "指数点差", "ETF点差", "速度回归", "速度趋势", "均线偏离", "当月持有", "初步信号00"]},
        "方向": {"默认": 1, "选项": [1, -1]}, "窗口": {"默认": 5, "最小": 1, "最大": 60},
        "开仓分位": {"默认": 85.0}, "退出分位": {"默认": 50.0},
        "时段": {"默认": "全天", "选项": ["全天", "上午", "下午"]},
        "目标比例": {"默认": 0.25, "最小": 0.0, "最大": 1.0},
        "仓位": {"默认": "固定", "选项": ["固定", "阶梯", "波动降仓"]}
    }
}


def generate(market, config):
    p = config.params
    if config.calc != config.allowed:
        raise ValueError("研究规则模板的计算与交易档位须相同")
    rule = dict(factor=p["因子"], slots=[c[2:] for c in config.calc], side=p["方向"],
                days=p["窗口"], entry=p["开仓分位"], exit=p["退出分位"], session=p["时段"],
                size=p["目标比例"], sizing=p["仓位"])
    return signals(market, config.product, config.first, config.last, rule)
