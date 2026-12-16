# ETF 与期指分钟基差

[项目交接](PROJECT_HANDOFF.md) · [策略汇报图解](策略汇报.md) · [下一阶段核验提示词](NEXT_VALIDATION.md)

从公司 DolphinDB 读取 4 个现货指数、4 只 ETF 和当日挂牌的 16 个股指期货实际合约。配对为 510300–IF、510500–IC、512100–IM、510050–IH。

## Windows App

在公司电脑双击 `minute_etf_basis\start.cmd`。入口优先使用 `SWHY_DELTA1_PYTHON` 指定的 Python，其次使用公司已有的 `D:\conda\envs\swhy_delta1\python.exe`。该解释器需能导入 Tk、pandas、pyarrow 和 DolphinDB SDK。若缺少 Parquet 支持，在同一环境执行 `python -m pip install pyarrow`。可用 `minute_etf_basis\start.cmd --check` 检查依赖。

1. 启动时自动扫描上次保存目录。可直接点「刷新本地数据」，无需登录 DDB 或 JC VPN。默认位置为仓库的 `local_artifacts\minute_etf_basis\`。选择目录后自动刷新，手填目录后点刷新保存设置。
2. 「查看交易日」默认显示最后一天。可逐日查看分钟覆盖、缺失明细、合约映射和收盘基差。切到「基差走势」选择品种、00–03 档位、ETF 或指数口径、点数或年化、起止日期，点击「绘图」。虚线标记换月。未下载的交易日不自动推断为休市。
3. 需要新行情时在「账号设置」填写 DDB 和 JC VPN。预填公司地址、网关和证书指纹，凭据由 Windows 当前用户 DPAPI 加密保存在本模块 `localsetting\`。修改时密码留空沿用已保存密码。DDB 可达时直连，否则通过已配置的 JC VPN 连接，需要公司客户端和 PowerShell 7。
4. 在「下载与处理」填写起止日期，点击「下载并处理」。只填一端按单日处理，两端留空联网取最近已收盘交易日。页顶显示当前月、已处理交易日数、耗时和按平均每个交易日用时估算的剩余时间。首日完成前显示估算中。已完成数含复用日，有缺项的日期另行标记。
5. 点「停止」后等待已发出的查询返回。程序先合并已收到的行情、保留缺项，再自动加载全目录。重新选原日期范围即可续传。正常完成后显示本次范围，点「刷新本地数据」可切回全部历史。「导出当前范围 CSV」导出当前查看列表中的全部日期，「打开结果目录」可进入最近导出的目录。

## 月度下载与恢复

旧流程每天逐标的先计数再查数，落每日 CSV 后又全量回读、拼接和导出。新版按自然月处理交易日，挂牌资料按月取回后逐日筛选，单位净值按缺失 ETF 和前一交易日成组查询，逐日限制公告日期。分钟只取代码、日期、时间、收盘价和量。按来源表和相同的缺失日期或分钟集合合并请求，换月时仅取当日有效合约。前收优先用已有 15:00 指数值。模拟连续三天无换月时，沪市、期货和首日前收各一次行情查询，日历、挂牌、净值及连接操作另计。

- 主要数据为 `parquet/<品种>/<年>/<月>/minutes.parquet`。每月合并更新日期，逐文件原子替换，未改动的品种跳过。每个自然月结束即保存。正常停止或后续行情查询失败时也保存已收到的可用批次。强制结束进程可能丢失尚在内存的批次。
- `parquet/YYYY-MM.json` 保存日级覆盖、缺项和换算来源。分区大小或修改时间变化、月索引丢失时从 Parquet 重建可推导的内容。原盘外标签、公告日等无法从价格反推的字段需保留原索引或旧批次。`.minute_etf_basis/calendar.json` 记录已核对的日历窗口。日期链或日历足够时完整月份无需联网，边界无法确认时下载操作会查日历。
- 老版本每日批次原位保留，可直接离线查看。选原目录重跑同一范围可复用旧数据，缺期货量优先从原始行情恢复。新下载不再自动生成每日目录及重复范围 CSV。命令行单日验证仍保留原始 CSV。

## 策略与回测输入

分批交易请选 [04 双向分位分批](strategy/README.md)。在信号导入页设置开平分位、比例和时段，回测参数页指定初始 ETF 份额。到组合表现查看零头寸、当日开平手数及撤余原因。

「回测 → 回测参数」和「交易信号 → 交易参数」可设禁开提前交易日、强平提前交易日、强平首分钟、ETF 持仓上下限和期货配平参与率。默认 T-2 禁开、T-1 14:30 强平。按台账方向，01、02 示例对应只卖基差，03 对应只买基差。如有「撤单回放.csv」，复核时应导入该文件，九列指令不含撤单时点。[详细规则](FRONT_STRATEGY.md)

在「回测 → 信号导入」展开「策略代码」，选择[示例策略](strategy/README.md)，填组合、起止交易日和分位参数。核对回测参数和成交费用后点「生成交易信号并回测」。首次运行保存五列初步信号，匹配时跳过策略计算。每次都根据本次模拟成交重新决定仓位。已有外部文件仍可直接导入。参见[离线核验和公司验收](VALIDATION.md)。

### 00 组合策略

「基差走势」选择组合和档位，可同时查看基差、ETF 份额及 3 日和 30 日同期均量、期货手数。悬停查看每分钟的价格和成交量。`etf_volume_shares` 已按份保存，不再乘 100。缺量时重新处理原范围。

打开「初步信号」，选择组合及日期，点击「生成初步信号」。默认对连续 00 的指数年化做 60 日滚动分位统计，15 分位开多、80 分位平仓。可切换 ETF 折算年化。建议在起始日前多下载至少 60 个交易日。交易决策分别管理 ETF 初始底仓与单次规模，均默认 1 亿元。默认 TWAP 根据 ETF 历史同期量估时，预计和实际参与率分别设置，均默认 33%。详见[组合策略、信号与交易决策](FRONT_STRATEGY.md)。

分位在初步信号页单独导出。选一个时点生成指令时，发送到「交易信号」并手填或导入持仓。连续模拟时，直接将初步信号发送到「回测」，核对参数后点击「生成交易信号并回测」。联合回测额外导出组合、初步信号和决策。初步信号只含时间、标的和意图，标准指令由交易决策根据实际仓位生成。初始底仓本身涨跌不计入收益。

### 每日指令与回测

以后默认按 [每日交易指令 v1](SIGNALS.md) 输出。复制 [九列模板](signals_v1.csv)，以日期和三位交易组号共同区分组。交易决策提供两腿明确数量。换月和跨日持仓按实际合约核算。执行规则和示例见 [回测说明](BACKTEST_DESIGN.md)。

1. 在下载页选择本地行情目录。回测读取既有月度 Parquet，仅有每日 CSV 时先在下载页处理原范围。
2. 切换「回测」，点击「保存指令模板」，替换示例行后「导入信号」。支持多选 UTF-8 CSV 或 Excel .xlsx 首张表。Excel 读取需要同一 Python 环境安装 openpyxl。仅使用 CSV 不增加依赖。
3. 核对指令预览，在「回测参数」和「成交与费用」中设置费用、滑点、额度、同步与快速补单。可填「估值至」延长持仓观察日期。点击「直接回测」，查看两条净值、绩效、每日损益、订单、成交、持仓和已平周期。
4. 「导出结果」在行情根目录的 backtests 下生成独立批次。八张 UTF-8 CSV 包含全部记录、原规范指令和执行参数。界面每表预览前 2,000 行。信号文件和结果留在本地。

独立 Python 接口示例使用合成模板，请选择含对应日期的行情目录，实际研究时替换为策略指令。

```python
from minute_etf_basis.app_settings import DEFAULT_OUTPUT
from minute_etf_basis.signals import EXAMPLE, normalize_signals, write_signals
from minute_etf_basis.backtest import Settings, run_backtest, export_results

instructions = normalize_signals(EXAMPLE)  # 也可直接传入策略 DataFrame 或 xlsx 绝对路径
cfg = Settings(quota=50_000_000, sync=False, fast=False, fast_rate=0.30)
result = run_backtest(instructions, DEFAULT_OUTPUT, cfg)
print(result["绩效"])
folder = export_results(result, DEFAULT_OUTPUT)
```

### 分钟数据接口

从仓库根目录按保存目录、品种、起止日期（含两端）和可选档位读取。示例使用默认目录。

```python
from minute_etf_basis.app_settings import DEFAULT_OUTPUT
from minute_etf_basis.research import read_minutes
from minute_etf_basis.sample import contract_map

bars = read_minutes(DEFAULT_OUTPUT, "IF", "2026-12-01", "2026-12-10")
mapping = contract_map(bars)
near = bars.loc[bars.series == "IF00"]
```

- 每个完整交易日每品种 960 行，四品种共 3,840 行。主键为上海时区的 `minute_end` 与 `series`。指定 `slot="00"` 可仅读近月。仅返回本地已有交易日，不推断节假日。使用前核对本地查看列表中的日期及缺项。
- `index_close`、`etf_close`、`future_close` 为实际分钟收盘价。`etf_spot_points` 仅用于折算基差。成交量为 `etf_volume_shares`（份）和 `future_volume`（DDB 原生分钟量）。同品种四档共用同一份 ETF 成交量，后续 20% 限额应按 ETF 和分钟合并计算。
- `contract` 为实际合约，`expiry` 为到期日，`remaining_days` 为剩余自然日。连续档位换月时保留原始价格，持仓盈亏须跟踪实际合约。两套基差分别以 `index_` 和 `etf_` 开头，后缀为 `basis_points`（点）和 `annualized_pct`（百分数）。
- 齐备率为两套基差点数和两腿成交量均有效的行数占比。缺量留空，零成交保留为零。到期日年化空值正常。齐备率不代表可成交比例。

## 命令行

在公司仓库根目录、已有公司数据 VPN 路由的环境中，使用安装了 pandas 和 DolphinDB SDK 的 Python。

```powershell
python -B -X utf8 -m minute_etf_basis
```

默认读取公司看板已有的加密 DDB 配置。可用 `--ddb-config <本机配置路径>` 指定已授权的 DDB 配置，或用 `--date YYYY-MM-DD` 指定已收盘的交易日。默认日期取自 DDB 中金所交易日历，上海时间 15:00 前最多取前一交易日。目标日行情缺行时审计该日，退出码 2 表示样本有缺项。

## 数据和公式

- 分钟价格采用 DDB 原生未复权收盘价。股指期货和沪市行情沿用公共历史适配器的原标签与单位。ETF 成交量为份。交易分钟网格为 09:31–11:30 和 13:01–15:00，共 240 个标签。缺失、无效价格、重复和非网格标签单独列明。
- 四档从 DDB Wind 挂牌资料中按实际到期日排序。连续代码为品种加两位档位，例如 `IF00`、`IF01`、`IF02`、`IF03`。每行保留实际合约和到期日，剩余天数按自然日计算。
- ETF 折算点位 = 当分钟 ETF 收盘价 ×（上一交易日指数收盘点位 ÷ 同日 ETF 单位净值）。指数锚点用上一日 DDB 15:00 分钟收盘价，净值取 DDB Wind 单位净值，留存公告日期。公告日期以日为粒度。
- 指数基差点数 = 期货收盘点位 − 指数收盘点位。ETF 基差点数 = 期货收盘点位 − ETF 折算点位。各自年化百分数 = 对应基差点数 ÷ 对应现货点位 × 365 ÷ 剩余自然日 × 100。到期日只计算点数，缺一腿时对应基差留空。

## 验证文件

仅在点击导出时写入 `ranges/<首个交易日>_to_<最后交易日>_<运行批次>/`。

| 范围文件 | 内容 |
| --- | --- |
| `continuous_basis.csv` | 按分钟和连续代码拼接的基差，含实际合约与剩余天数 |
| `contract_map.csv` | 每交易日每个连续代码对应的实际合约、到期日和 ETF |
| `range_summary.json` | 导出日期、复用统计、齐备率和有缺项交易日 |

连续计算时按 `series`（如 `IF00`）和 `minute_end` 排序，再按交易日关联映射。单独读取 `slot` 列时可指定文本类型保留前导零。

命令行单日输出保存在 Git 忽略的 `local_artifacts/validation/<运行日期>/minute_etf_basis/<交易日期>_<运行时间>/`。

| 文件 | 内容 |
| --- | --- |
| `ddb_minutes.csv` | 24 个标的标准化分钟数据，包含原时间标签和来源 |
| `coverage.csv`、`quality.json` | 每个标的覆盖汇总及缺失、无效或被剔除的分钟明细 |
| `anchors.csv` | 指数前收、ETF 单位净值、来源及换算比例 |
| `minute_basis.csv` | 每分钟、每个实际合约的两组基差和年化值 |
| `contract_map.csv` | 当日四品种各四档实际合约映射 |
| `summary.json` | 交易日、输入和输出行数、缺失与完成状态 |
