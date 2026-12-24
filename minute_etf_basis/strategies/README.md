# 策略目录

需要和旧版对账时，进入「准备 → 策略回测 → 迁移组合」并选原文件名。要试验其他交易方法，使用「常用组合」或「自定义组合」。原有完整策略和 directions.py 保留原路径，历史研究批次和手工对照仍可按原名找到它们。

| 目录 | 用途 |
| --- | --- |
| 当前目录的 .py | 完整策略、方向示例、已入库的独立快照。原件不要直接覆盖。 |
| [signal](signal) | 新信号写在这里，参考 [starter.py](signal/starter.py)。 |
| [trading](trading) | 常用 fixed、batch、tiers、core、dynamic。新交易方法写在这里，参考 [trade_template.py](trading/trade_template.py)。 |
| [signal/migrated](signal/migrated) | 从旧版提取的择时、择约和信号强度判断。 |
| [trading/migrated](trading/migrated) | 对应的仓位、撤余和重复目标确认规则。 |
| [portfolios/migrated.json](portfolios/migrated.json) | 按原文件名登记两个组件名和原始源码摘要。自动沿用原版的默认参数、范围、网格与品种。 |

## 原版与组件对照

| 原版 | 信号 | 交易 | 信号强度含义 |
| --- | --- | --- | --- |
| basisalpha 第 1 线、four_index_line1 | dual | fixed | 三个分位条件共同确认 |
| 第 2 线 | convergence | fixed | 自然收敛 |
| 第 3 线 | ladder | ladder | 1、2、3 档分别使用上限的三分之一、三分之二、全部 |
| 第 4 线 | curve | fixed | 比较期限结构和换月成本 |
| 第 5 线 | core | core | 0 延续、1 核心、2 增强 |
| 第 6 线 | regime | regime | 1 高波动用半档、2 正常用整档 |
| confirm_carry_v1 和 v2 | confirmation | confirmation | 1 半档、2 整档 |
| carry | carry | carry | 1 半档、2 整档、3 对应原当月持有基准的 100% |
| template | dual_template | fixed | 当月双分位 |

迁移交易方法逐分钟重新确认目标。条件消失返回 Cancel，撤销未成交部分。持续同一目标仍交给原引擎按成交确认去重。carry 的分批止盈保留原始相对减仓逻辑。新写的交易模板默认用绝对目标，Hold 继续未完成任务。不同信号的强度可能是档位、百分数或基点，切换交易方法前要确认单位。例如 carry 的强度 3 是特定基准指令，不能直接用贴水数值替代。

相同判断逻辑会跨品种复用。比如第六线的波动阈值随原文件变化，直接选共享文件可能取到另一个默认值。复现请用迁移组合，修改前请另存为新文件。迁移映射校验原版源码，组件更新后应重新对照。组合入库或运行会把两份组件源码冻结为独立快照。

[参数与复核方法](../STRATEGY_API.md)
