# ETF 与期指分钟基差

从公司 DolphinDB 读取 4 个现货指数、4 只 ETF 和当日挂牌的 16 个股指期货实际合约。配对为 510300–IF、510500–IC、512100–IM、510050–IH。

## Windows App

在公司电脑双击 `minute_etf_basis\start.cmd`。入口优先使用 `SWHY_DELTA1_PYTHON` 指定的 Python，其次使用公司已有的 `D:\conda\envs\swhy_delta1\python.exe`。该解释器需能导入 Tk、pandas、pyarrow 和 DolphinDB SDK。若缺少 Parquet 支持，在同一环境执行 `python -m pip install pyarrow`。可用 `minute_etf_basis\start.cmd --check` 检查依赖。

1. 打开「账号设置」，分别填写和保存 DDB 与 JC VPN 账号。首次设置可核对页面预填的公司 DDB 地址和已登记的 JC VPN 网关及证书指纹。凭据使用 Windows 当前用户 DPAPI 加密，独立保存在本模块的 `localsetting\`。修改设置时密码可留空以沿用已保存密码。
2. 回到「下载与处理」，选择本机保存目录和起止日期。只填一端按单日处理，两端留空取最近已收盘交易日。默认写入仓库的 `local_artifacts\minute_etf_basis\`。同目录已有完整交易日将跳过，部分完成的交易日只补缺失的标的、分钟或换算锚点。需要取数时，DDB 网络可达则直接登录数据库，否则使用已保存的 JC VPN 凭据连接。自动登录复用公司深信服客户端，需要 PowerShell 7。
3. 下载结束后，在「查看交易日」切换范围内的日期，核对「分钟覆盖」「缺失明细」「合约映射」和「收盘基差」。默认显示末日，缺项日期带有标记。「打开结果目录」打开本次范围汇总目录。每日原始行情和处理文件保存在所选目录下的每日批次。
4. 在「基差走势」选择品种、`00`–`03` 档位、ETF 或指数口径、点数或年化、起止日期，点击「绘图」。图表直接读取本地已保存的分钟结果，换月用竖虚线标记。

## 策略与回测输入

App 每次处理后同时输出 CSV 和 `parquet/<品种>/<年>/<月>/minutes.parquet`。旧数据选原目录重跑即可转换，期货量优先从已有原始分钟恢复。保留每日批次作为补缺依据。同月重跑只替换选中的交易日，文件按品种逐月原子替换。中断后可重跑原范围。

从仓库根目录按保存目录、品种、起止日期（含两端）和可选档位读取。示例使用默认目录。

```python
from minute_etf_basis.app_settings import DEFAULT_OUTPUT
from minute_etf_basis.research import read_minutes
from minute_etf_basis.sample import contract_map

bars = read_minutes(DEFAULT_OUTPUT, "IF", "2026-12-01", "2026-12-10")
mapping = contract_map(bars)
near = bars.loc[bars.series == "IF00"]
```

- 每个完整交易日每品种 960 行，四品种共 3,840 行。主键为上海时区的 `minute_end` 与 `series`。指定 `slot="00"` 可仅读近月。仅返回本地已有交易日，不推断节假日。使用前核对范围汇总的日期及缺项。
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

Windows App 在所选目录下按交易日和运行批次保存，保留旧批次。范围文件写入其 `ranges/<首个交易日>_to_<最后交易日>_<运行批次>/`。

| 范围文件 | 内容 |
| --- | --- |
| `continuous_basis.csv` | 按分钟和连续代码拼接的基差，含实际合约与剩余天数 |
| `contract_map.csv` | 每交易日每个连续代码对应的实际合约、到期日和 ETF |
| `range_summary.json` | 完整日跳过数、有缺项交易日及使用的每日批次 |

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
