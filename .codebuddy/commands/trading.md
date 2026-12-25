---
description: 按明确要求补写交易策略，优先直接调用五种已有方法
---

先读 [接口](../../minute_etf_basis/STRATEGY_API.md)。能用 fixed、batch、tiers、core 或 dynamic 时直接给调用和参数。只有用户明确要求新规则才复制 [模板](../../minute_etf_basis/strategies/trading/trade_template.py) 到同目录新英文版本名。保留旧文件。META.role 为 trading，修改 id、名称、版本、作者和说明。参数 optimize 设为 False。

on_bar(self,ctx,signal) 接收信号和成交反馈，返回 Target(合约,绝对仓位,理由)、Hold 或 Cancel。优先平仓和撤冲突单。检查实际持仓 ctx.lots、ctx.position_ratio、预计持仓 ctx.projected_lots、ctx.orders.active、ctx.task.unfinished 和 ctx.minutes_since_last_fill。部分成交不能重复加仓。连续减仓需去重。禁止自行撮合、写账户、读取未来、外部读写、网络和命令。

审阅后从公司仓库根执行 `.\minute_etf_basis\workbuddy_strategy.cmd starter.py IC 窗口日内 --trading my_trade_v1.py --check`。另用模拟数据核对重复、部分成交、撤余、平仓、换月及仓位上限。需要固定回测时去掉 --check，仅使用本次命令开发段输出。不读验证、studio_v1/packages、人工成果 ZIP 和离线报告、留出、人工快照和其他任务结果。不自动优化或推送。说明可复用调用、参数、测试结果和限制。
