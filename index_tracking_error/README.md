# 指数跟踪误差

跟踪实盘篮子相对指定指数的收益偏差，按指定名义本金试算目标持仓和增减股数。以沪深 300 为首个案例，输入接口按指数代码配置。

## 启动

在公司统一仓库根目录运行以下命令。依赖安装一次即可。后续可双击 [start.cmd](start.cmd)。界面默认绑定 `127.0.0.1:8787`，数据版本和行情缓存存入本模块忽略的 `runtime/portfolio.sqlite3`。 [项目交接](PROJECT_HANDOFF.md)

```powershell
Set-Location -LiteralPath 'D:/WORKSPACE/MAIN/SwhySc/DeltaOne/project/dashboard'
if ((git branch --show-current) -ne 'codex/company-apps') { throw '请先核对当前分支' }
git pull --ff-only
if ($LASTEXITCODE -ne 0) { throw '更新失败，先检查 Git 输出' }
$trackingPython = 'D:\conda\envs\swhy_delta1\python.exe'
& $trackingPython --version
& $trackingPython -m pip install -r index_tracking_error/requirements.txt
& $trackingPython -m index_tracking_error serve --open
```

使用 Python 3.11 或以上。若公司环境已换位置，将 `$trackingPython` 设为实际解释器路径。使用双击入口时会优先使用 `SWHY_DELTA1_PYTHON` 或上述公司路径。在公司电脑的浏览器访问 [本机入口](http://127.0.0.1:8787/)。启动终端保持打开，按 Ctrl+C 可正常停止。若 8787 已被占用，启动命令可加 `--port 8788`。

## 首次验收顺序

1. 按既有公司流程连上数据网络，在另一 PowerShell 窗口从仓库根目录执行 `python -m index_tracking_error ddb-check`。重点查看 `index_rows`、`stock_rows` 和 `through`。两个条数应均大于零，再核对最新已返回的交易日。
2. 进入「数据导入」并分别选权重、持仓和黑名单。持仓填写快照对应的真实交易日。日终现金已确认且确实为 0 时填 0，未知时留空。黑名单用本账户适用的完整名单，填写实际生效日。
3. 在顶部确认基准指数和估值日，点「同步 DDB」。点「目标篮子」，输入名义本金，检查保留仓位、限买行的 0 股、缺价和取整尾差。
4. 已完成的买卖日可以追加流水。确认流水完整后填「流水核对至」并点「查询」。在「跟踪总览」检查最近完整估值日和有效样本数。

## Excel 导入

在「数据导入」选择指数权重、实盘持仓、黑名单或实盘流水。选择或拖入 `.xlsx` 或 `.xls` 文件，预览识别出的工作表、列、业务日期、有效行和异常，再确认保存。每种输入都有可下载的空白模板。相同数据重复提交会提示已导入，当前版本可在「导入历史」查到。

| 文件 | 支持的用法 |
|---|---|
| 指数权重 | 中证指数收市权重表的中英文字段，或自定义「证券代码＋权重」。百分数和小数可自动识别或手动选择。合计须接近 100%，以免部分权重被放大使用。支持按指数代码和生效日期保留多个版本。 |
| 实盘持仓 | 优先选含「证券代码、建仓股数」的工作表。持仓日由表内列或用户填写。指定初始日终现金后可以建立实际权益，缺现金的计算标为估算。 |
| 黑名单 | 识别「非白」的证券代码并去重。每次按生效日导入本组合的完整名单。预览中核对重复项、日期，保存后显示与当前持仓和权重的匹配数。 |
| 实盘流水 | 日期、成交编号、代码、方向、股数及可选成交价和费用。重号冲突会拒绝保存。历史流水晚到后可重算。当前账簿为单组合。 |

在「跟踪总览」确认已核对的流水日期范围。保存「流水核对至」后，在此日期内且账簿与行情完整的结果才可标为正式。当前版只接受买卖流水和期末快照，跨外部资金、分红或送转日需要具备对账依据。遇到可识别的缺口时用下一份完整快照重新建立基准。浏览器只接收显式上传的文件。

## 跟踪总览

- 展示组合与基准累计收益、累计超额、最新日超额和 20／60 日滚动年化跟踪误差。页面显示最近估值日、有效样本数和估值状态。
- `日超额 = 组合日收益 − 指数日收益`。当前版使用日超额的样本标准差乘 `√252`。20／60 日正式滚动值需要相应数量的完整日收益。累计超额定义为两条独立复利累计收益相减，单位为百分点。
- 基准口径随所选指数代码。默认 `000300.SH` 是沪深 300 价格指数。用于目标篮子的成分权重与用于收益的指数点位各自保存。

## 账簿与行情

- 首份持仓录入日期、场内股数和可选建仓价，日终现金在确认导入时填写。每日增量流水记录成交编号、交易日期、证券、方向、数量、成交价及费用。持仓快照用作初始状态或日终对账依据。当前单组合流水按成交日期和成交编号去重，持仓快照按业务日期版本化。
- 有真实交易时，用实盘成交更新证券和现金账，并计入费用。无外部资金的日收益为 `当日权益 / 上日权益 − 1`。当前版没有外部现金流和公司行为流水，遇到相关变动应导入完整快照作为新基准，避免把该日对账差额当作收益。资金流的时间加权收益留作后续扩展。
- 仅有持仓快照时，已确认无交易的区间可沿用持仓估值。数量变化缺少交易或公司行动解释时，标记待补，避免用相邻可用点跨缺口生成单日收益。以首个有效日终权益建基时，从下一相邻交易日起计收盘到收盘收益。
- 行情优先 DolphinDB（DDB）已完成的日数据。建仓日期已知、成交价缺失时，显示 DDB 当日开盘参考价并标为估算。DDB 只请求到 T−1。Wind 实时、收盘和历史补齐均由用户在页面手动触发。实时价格用于目标篮子试算，历史误差使用日终行情。

## 目标篮子

1. 导入带指数代码、权重日期和生效版本的权重表，持仓或流水，以及黑名单。代码统一交易所后缀并保留前导零。黑名单预览展示重复数量，使用者确认适用账户、组合和生效日，导入后可看到命中数量。
2. 填写目标股票名义本金。默认保留黑名单现有仓位，限买行新增买入为 0。先从名义本金扣除保留仓位估值，再按其余可买成分的相对权重分配余额。保留仓位估值达到或超过本金、规则冲突或缺少关键价格时显示原因。允许单独展示未重分配的指数权重以便对照。
3. `目标股数 = 目标市值 / 参考价`，`增减股数 = 目标股数 − 当前持仓`。页面展示原始与目标权重、参考价和来源、持仓、目标、待买和超目标股数。缺价项标为待补，超目标与限买存量单独展示。待买金额是调仓测算，实际可用资金和卖出可用股数需在交易端确认。
4. 一键取整对增量买入按证券规则向下取可申报股数，回算金额与现金尾差。现有仓位可以有零股，卖出另查可用股数和零股规则。沪深主板等常用 100 股整数倍，科创板竞价买入至少 200 股、可按 1 股递增。详见[上交所交易规则](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml)及[深交所交易规则](https://docs.static.szse.cn/www/lawrules/rule/stock/trade/W020260424690713155663.pdf)。

沪深 300 的价格与全收益定义见[中证指数编制方案](https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/indices/detail/files/zh_CN/000300_Index_Methodology_cn.pdf)。

## DDB 只读联调和日更入口

在前端进入「连接设置」。DolphinDB 栏预填公司主机和端口，填写账号密码后点「保存 DDB」。下次点击「同步 DDB」或运行 `ddb-check` 即使用保存的本机配置。若启动时明确传入 `--ddb-profile`，启动参数优先。

公司数据 VPN 栏显示默认网关。填账号密码后点「保存 VPN」，之后按公司既有流程手动登录。使用仓库同级的公司公共 VPN 工具时，可以显式选取此页保存的配置和预设信任信息：

```powershell
$vpnProfile = Join-Path (Get-Location) 'index_tracking_error/runtime/connections/vpn.connection.local.json'
& $trackingPython '../dolphindb_data/sslvpn.py' --connect --vpn-config $vpnProfile --trust-file $vpnProfile
```

两份凭据位于本项目 `runtime/connections/`，账号与密码由当前 Windows 用户的 DPAPI 加密。同一 Windows 用户可在本机使用。页面只返回保存状态、网关和主机端口。

首次未保存项目 DDB 配置时，程序读取仓库同级目录的 `dolphindb_data/config/connection.local.json`，其次读取仓库内的 `dashboard/localsetting/ddb.connection.local.json`。DDB SDK 优先复用同级项目的 `.venv`，也可用 `--ddb-python` 指定已有 SDK 的解释器。Wind 终端及 Python 可用时，可用 `--wind-python` 显式指定解释器。

从仓库根目录检查程序当前使用哪个 DDB 路径，输出为路径、文件存在状态和 SDK 路径。

```powershell
& $trackingPython -c "from index_tracking_error.app import create_app; from index_tracking_error.connection_settings import active_ddb; c=create_app().config; p,_,source=active_ddb(c); print(p,p.is_file(),source); print(c['DDB_PYTHON'])"
```

```powershell
python -m index_tracking_error ddb-check
python -m index_tracking_error refresh --index 000300.SH
```

`ddb-check` 只查询指数和一只公开股票的少量日线，不写行情缓存。`refresh` 供 Windows 任务计划或人工执行，更新 DDB 缓存并输出最新估值日及 20／60 日指标。若需要补历史，使用 `--since YYYY-MM-DD`。该入口不会触发 Wind。

2026-12-09 经默认数据 VPN 只读核验，指数和股票日线均覆盖至 2026-12-08。股票日线自 2026-11-10 使用 PKEY，较早日期继续使用历史源。旧版如果只返回指数行情，更新后重启服务再点「同步 DDB」。
