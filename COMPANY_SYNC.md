# 公司统一更新与发布

所有应用、开发与公司运行统一使用 `codex/company-apps`。公司在原 Git 根目录一次 `git pull --ff-only` 更新全部已发布模块；原配置、凭据、数据和未完成工作保持原位。

## 当前模块

- 2026-12-25 分钟基差增加「研究成果」。重开后在「研究 → 策略库 → Python 策略」导入人工成果 ZIP，就能查看分段收益、持仓开平和逐分钟判断。成果包通过公司授权方式另行传递。[导入说明](minute_etf_basis/STRATEGY_API.md#人工研究成果)

- 2026-12-24 分钟基差的「常用组合」新增远月贴水持有、年化优先持有，按固定条件作为研究对照。[策略说明](minute_etf_basis/STRATEGY_API.md)

- 2026-12-24 分钟基差重开后默认「常用组合」，选择策略和五种交易方法即可回测。WorkBuddy /strategy 改为开发段单次测试，旧 --limit 不再适用。[调用说明](minute_etf_basis/STRATEGY_API.md)

- 2026-12-24 分钟基差在「准备 → 策略回测」增加迁移组合和环境设置。重开后选原文件名可复核，原策略保留。新持仓图可切换 ETF 和指数。[策略目录](minute_etf_basis/strategies/README.md)

- 2026-12-24 分钟基差按「准备」「研究」分组。重开后进入[策略回测](minute_etf_basis/STRATEGY_API.md)，可组合信号和交易策略，检查在途与实际成交。旧分步入口在左下角其他工具。

- 2026-12-24 分钟基差新增[策略工作台](minute_etf_basis/STRATEGY_API.md)，外部文件、内置编辑器和条件搭建共用回测入口。重开应用后可从收益图查看当天持仓和成交判断。

- 2026-12-22 分钟基差支持[四指数同参双环境回放及持仓开平图](minute_etf_basis/STRATEGY_API.md)。旧策略多选补算，新多轮任务名 basisalpha4。
- 2026-12-22 分钟基差新增 [`/basisloop` 研究循环及方向接口](minute_etf_basis/RESEARCH_LOOP.md)。重开后选择方向示例可生成 ETF、期货或跨月信号。原单轮任务及旧命令保留。

- 2026-12-22 分钟基差统一 [Python 策略库与回测优化](minute_etf_basis/STRATEGY_API.md)。公司更新后重开应用，新研究使用 WorkBuddy `/strategy`。保留旧研究和专项报告，不上传本地策略结果。

2026-12-10 更新了 D1 日报 PnL1 的境内指数互换台黄色明细，以及指数 Delta1 看板概览和股指期货页的实际基差、年化和 20/60 日分位。公司更新后可在日报首图和两个看板页面核对。[日报交接](script_making/PROJECT_HANDOFF.md) · [看板交接](dashboard/PROJECT_HANDOFF.md)

| 模块 | 职责 | 交接 |
|---|---|---|
| dashboard | 蓝白市场概览、数据编排；研究页暂停，32项源码及Excel保留 | [看板交接](dashboard/PROJECT_HANDOFF.md) |
| dashboard/backtest | 独立股指期货/合成现货大表回测桌面、实际开平仓读取接口 | [回测交接](dashboard/backtest/PROJECT_HANDOFF.md) |
| securities_lending | 券源下载、查询、行业与金额筛选 | [券源交接](securities_lending/PROJECT_HANDOFF.md) |
| script_making | 交易前日报查询、人工簿记和日报管理；兼容既有统计自动任务 | [日报交接](script_making/PROJECT_HANDOFF.md) |
| statistics_app | 独立统计桌面入口，复用原统计实现和数据 | [统计交接](statistics_app/PROJECT_HANDOFF.md) |
| account_daily_pnl | 三账户场内收益日更、策略台和指数增强收益邮件、补充业务收益 | [PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md) |
| index_futures_basis | 独立基差、分红、期限结构及报告；历史 Excel 与简报生成问题可双击 `diagnose_recent_brief.cmd` 测试 | [基差交接](index_futures_basis/PROJECT_HANDOFF.md) |
| basis_trade_ledger | 基差记账、今日成交和敞口、指数实际持仓、ETF 融券额度、逐笔基差、对冲数量及估值 | [台账交接](basis_trade_ledger/PROJECT_HANDOFF.md) |
| index_tracking_error | 本地浏览器、Excel 导入、指数跟踪误差、目标篮子和工作日 09:10 跟踪日报（上一交易日公盘账户日报、含建仓日的累计收益、累计总盈亏与当日总盈亏、JC VPN、原件补发与全员多次重算修正） | [跟踪误差交接](index_tracking_error/PROJECT_HANDOFF.md) |
| index_strategy | 历史 / 实时采集与兼容桌面工具 | [采集接口](index_strategy/instant_dld/README.md) |
| minute_etf_basis | [UFX V0.2.0 隔离加载与离线诊断](minute_etf_basis/UFX_ACCESS.md)、独立 Windows App，行情下载、休市日自动对齐、初步信号、多合约决策、指令回放、[前端自主研究、请求诊断、滚动前推与历史贴水基准](minute_etf_basis/WORKBUDDY.md)、策略库和故障诊断 | [业务说明](minute_etf_basis/分钟基差业务与开发说明.md) · [研究操作](minute_etf_basis/AI_RESEARCH.md) · [交接](minute_etf_basis/PROJECT_HANDOFF.md) |
| shared_data | 公共目录、数据登记与原有迁移 | [公共数据说明](SHARED_DATA.md) |

## 最近发布

- 2026-12-22 公司 WorkBuddy 新增 [`/carry3` 三品种贴水研究](minute_etf_basis/CARRY3.md)，IF、IC、IM 分开择约、调仓和调参。主看允许日内调整的计费窗口成交，另测纯理想与单向对照。完成开发反馈后冻结候选，再进行跨品种、跨环境复测。

- 2026-12-21 分钟基差 00 分位策略默认在拒单后按仍然有效的条件重试，可切回原始穿越。交易参数可调机会窗口及同期历史天数，默认 10 分钟和 30 日。前端默认满仓 TWAP、计费、零滑点，预填 2023-01-01 至 2026-12-01。一键理想化包含「忽略交易机会窗口」，可单独取消。回测后点「返回回测设置」保留结果继续调参。开平与收益图支持独立最大化、滚轮缩放、拖动和双击复位。公司 WorkBuddy 用 [/icstudy](minute_etf_basis/IC_STUDY.md) 启动 IC 正向八类策略训练。

- 2026-12-23 六张[业务收益图](account_daily_pnl/README.md#业务规模与年度切换)显示单边规模。指增使用市值，期货在各指数内跨场内外轧差，净敞口口径保留。两台用同日报表的期权合约按交易簿分算，邮件图按盈亏统计报表年重置。公司核对同日归档、账户及首份跨年邮件。
- 2026-12-23 [收益统计](account_daily_pnl/PROJECT_HANDOFF.md)延续符合条件的财通配对并保留剩余敞口。融券或多头日收益局部缺失时交付待核版，恢复后补完整版本。公司更新后复核 21 日报表、真实账户和工作台投递。

- 2026-12-21 分钟基差增加[模拟条件与满仓交易](minute_etf_basis/README.md)、最远月理论贴水对照和开平仓基差复核。策略库默认连续回放至本地末日，人工可看留出，优化反馈仅取训练。公司核对分段边界、实际合约成交及图表。

- 2026-12-18 公司 WorkBuddy 可用 `/basis 研究目标` 逐品种对照满仓持有、继承策略并自动优化，停止共享资金研究。仓库根目录用 [/basis 或 /im00](minute_etf_basis/WORKBUDDY.md) 开展自主训练并生成验收报告。分钟基差支持四标的双向筛选、分段净值、ETF 份额使用率和四张绩效卡。双击模块内 run_IM00_check.cmd 可执行[三组固定训练验收](minute_etf_basis/PROJECT_HANDOFF.md#公司一键验收)。
- 2026-12-17 分钟基差增加批量研究、单向持有基准和监控，研究与回测优先展示复合年化，保留原评分。新增分红记账、次月余量恢复、00 择机和历史问题对照。普通回测和新建 AI 研究默认两腿同步，09 模板可调窗口与分位。[WorkBuddy](minute_etf_basis/WORKBUDDY.md) 可在独立目录写 IM00 策略并与 API 共用策略库。公司在现有任务结束后更新并按交接单独放置分红文件，原策略库和暂停记录留在原目录。[更新与验收](minute_etf_basis/PROJECT_HANDOFF.md)

- 2026-12-18 指增合并非策略台场外股指期货与 5524，策略台对账新增四业务核对。按盈亏统计报表日展示，互换和策略台默认取前一交易日，对应账户跟随。自 14 日报表起，邮件首图展示当日及累计差额和当期原因，附件核查底仓配对及合约归属，金额差异不阻断发送。升级后可双击「收益统计_指定日期补跑.cmd」重算并选择是否发送，必要数据缺失时阻止旧邮件重发。补跑与强制发送改用 Windows 置顶确认框，创建失败时在命令行确认。[收益统计交接](account_daily_pnl/PROJECT_HANDOFF.md)
- 2026-12-17 账户收益汇总缺表时按日期和 Excel 提醒一次。下次运行先补发已齐的旧报，再处理本次 T-2。[验收说明](account_daily_pnl/PROJECT_HANDOFF.md)

- 2026-12-16 分钟基差在到期日 09:31 自动续平实际余仓。TWAP 用上下午独立的历史成交量估时，订单列出预计与实际成交时间。[验收案例](minute_etf_basis/VALIDATION.md)
- 2026-12-16 分钟基差改用[双向分批策略](minute_etf_basis/strategy/README.md)，ETF 持仓上下限控制方向。信号变化撤余后由期货配平。按底仓金额算收益，有中途撤单时请用「撤单回放.csv」复核。

- 2026-12-16 分钟基差新增按交易日倒推的临期设置、按台账方向限制开仓和到期残仓诊断。[操作口径](minute_etf_basis/FRONT_STRATEGY.md)

- 2026-12-16 分钟基差拆分初步信号、交易信号和回测，支持[选择策略并复用初步信号](minute_etf_basis/strategy/README.md)及九列指令直接回放。修复减仓与参与率取整，见[独立复算和公司验收](minute_etf_basis/VALIDATION.md)。

- 2026-12-16 账户收益统计从 12 月 8 日起画图，统一截止 T-2。工作台复用同一版本的投递记录，根目录「收益统计_强制发送.cmd」可重发完整归档。[验收说明](account_daily_pnl/PROJECT_HANDOFF.md)

- 2026-12-15 [工作进度](工作进度.md) 改为先看当日总览，再看重点项目案例。分钟基差补充部分成交图解与[回测验证交接](minute_etf_basis/PROJECT_HANDOFF.md)。

- 2026-12-15 账户收益统计按净缺口恢复年末股票历史对冲，账户对照保留扣底仓。更新后运行「收益统计.cmd」，核对历史仓收益和剩余敞口。[收益统计交接](account_daily_pnl/PROJECT_HANDOFF.md)

- 2026-12-15 分钟基差增加[连续 00 组合策略](minute_etf_basis/FRONT_STRATEGY.md)，走势显示原始成交量及历史均量，按实际底仓生成标准指令。

- 2026-12-15 分钟基差增加 Python 与 App 回测，交易组按日期区分，后续信号统一使用[每日指令 v1](minute_etf_basis/SIGNALS.md)。

- 2026-12-14 分钟基差按月查询和保存，停止后自动刷新已有数据。选原目录可离线查看和续传。[公司验收](minute_etf_basis/PROJECT_HANDOFF.md)

- 2026-12-14 收益统计图下按抵消后的剩余敞口筛选 50 万元，隔夜对冲缺价保留可算收益，日汇总列明未调整标的及主要贡献。[收益统计交接](account_daily_pnl/PROJECT_HANDOFF.md)
- 2026-12-14 收益统计将客户建仓改称多头业务，补回完整匹配的财通合约。2602 按持仓方向平仓，业务间对冲与剩余敞口损益单列。[收益统计交接](account_daily_pnl/PROJECT_HANDOFF.md)
- 2026-12-14 指数跟踪支持自选分位点、收益与回撤分图、按行情源扩展日历。上市前日期单列。重开核对后台 20261214.4。[公司复验](index_tracking_error/PROJECT_HANDOFF.md)
- 2026-12-14 指数跟踪增加接口版本检查和逐日缺价占比。旧后台须退出重开，核对页顶版本 `20261214.3`。[公司复验](index_tracking_error/PROJECT_HANDOFF.md)
- 2026-12-14 指数回撤默认五年，仅补指数日线。Wind 历史补数可查看进度和停止，跟踪回放标记小仓位无前收估算。[公司复验](index_tracking_error/PROJECT_HANDOFF.md)
- 2026-12-14 指数跟踪复用历史计算，增加首仓剔除市值、同日样本缺口及回撤异常说明。退出旧后台后更新重开。[验收步骤](index_tracking_error/PROJECT_HANDOFF.md)
- 2026-12-14 指数跟踪增加页顶首仓入口，篮子列表直接读取账簿，页面可查看账簿路径和篮子数量。[项目交接](index_tracking_error/PROJECT_HANDOFF.md)

- 2026-12-14 指数跟踪新增首仓计划黑名单剔除及按指数点位触发的收益与最大回撤分布。[使用说明](index_tracking_error/README.md#首仓计划和极端回撤)

- 2026-12-14 收益统计纳入策略部 CLB，按同日反向等量规则归并零费率合约。2602 按开平分配，融券及客户建仓收益图增加 50 万元净敞口复核表。[收益统计交接](account_daily_pnl/PROJECT_HANDOFF.md)

- 2026-12-11 整理 D1 各子项目的历史进展。接手先看[工作进度](工作进度.md)，主 agent 和子 agent 按[交接规则](AGENTS.md#工作记录与交接)续写。

- 2026-12-11 指数跟踪的 DDB 查询连续 90 秒没有新日线会暂停并保留进度。缺价证券合计低于证券市值 3% 且有前收时，实盘和回放继续计算。[使用说明](index_tracking_error/README.md)

- 2026-12-11 指数跟踪的篮子共用项目内 DDB 日线，已有日线直接复用。同步面板实时显示下载量和缺口，并可查看缺少的证券与交易日。[使用说明](index_tracking_error/README.md)

- 2026-12-11 收益统计邮件正文内嵌六图。指数增强收益图下方用柱子显示实际市值净敞口，用一条折线显示占比。敞口合计只含指数本身与场内 5524。指增从 12 月起重跑，合约核查明细统一使用最新实际估值日，两个境内交易台利息取 pnl1「利息总成本」。[收益统计交接](account_daily_pnl/PROJECT_HANDOFF.md)

- 2026-12-11 基差台账的两张基差卡片使用 Wind 同批三腿行情。收盘折溢价独立保存，重开后可用同日收盘价补齐，缺项时显示最近完整值的日期。公司拉取后正常重开台账核验。[台账交接](basis_trade_ledger/PROJECT_HANDOFF.md)

- 2026-12-10 融券与客户建仓的年内、历史收益图纳入 2602 逐笔对冲收益。补充工作簿可按业务、标的和流水核对。公司拉取后可在仓库根查看[工作进度](工作进度.md)。

- 2026-12-10 指数跟踪误差的每日估值显示「完成」及具体计算依据，无法计算的日期仍显示缺口及原因。[使用说明](index_tracking_error/README.md)

- 2026-12-10 指数跟踪误差改进 Excel 表头识别和旧后台兼容，支持删除历史篮子，关闭最后一个应用标签页后自动退出。更新时先从旧页面退出应用，再双击新版入口。[使用说明](index_tracking_error/README.md)

- 2026-12-10 指数跟踪误差支持「同步 DDB」在行情端口不可达时连接已保存的公司数据 VPN，Wind 仍由页面手动触发。兼容组合证券及流水查询导出，跟踪总览显示默认 365 自然日的四项指标。[使用说明](index_tracking_error/README.md)

- 2026-12-09 指数跟踪误差新增默认 365 自然日固定权重回放、多篮子和导入修正。仅有收盘持仓时可按收盘价估算调仓。双击入口改为后台启动，连接设置可保存 Wind Python。[使用说明](index_tracking_error/README.md)

- 2026-12-09 指数跟踪误差新增「连接设置」，支持在本机加密保存公司数据 VPN 和 DolphinDB 凭据。DDB 同步读取本项目配置，VPN 按现有流程手动连接。[连接设置说明](index_tracking_error/README.md#ddb-只读联调和日更入口)

- 2026-12-10 三账户收益日更新增融券及客户建仓年内和历史收益图，保留指数 ETF，复用估值日报归档和增量缓存。同时新增境内指数互换台与境内期权对冲台收益图，六图随原工作台邮件附送。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。
- 2026-12-10 三账户收益日更将本账簿场内股票和 ETF 流水统一归入 2602，期货按交易账号归属。指数增强按四项结算货币收益计算。新增「补充业务收益.xlsx」，包含两张境内交易台逐日收益表和排除年末底仓、指数 ETF 的 2602 收益。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。
- 2026-12-09 三账户收益日更默认回查最近 10 个交易日的 BCT 流水，支持配置窗口及手动指定历史日期或范围。核验通过的更正保留原版，从首个改动日重算到可用截止日。失败日期保留原流水并显示待核。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-12-09 指数跟踪误差首版进入公司验收，支持 Excel 预览导入、20／60 日跟踪误差、黑名单与目标篮子取整。公司环境先验证 DDB 股票和指数日线覆盖。[指数跟踪使用说明](index_tracking_error/README.md)

- 2026-12-08 基差台账的顶部「ETF 融券额度」可直接为多只 ETF 补录全局额度，按份额保存，同一标的的各交易组合并计算占用。[台账交接](basis_trade_ledger/PROJECT_HANDOFF.md)。

- 2026-12-08 策略台和指数增强分别出年内、历史收益图，默认从 2026-12-01 起算，可用 --chart-start 或本机配置覆盖。实际日期标在右侧，滞后日留空。新增 5524 敞口占比图，分母取场外空头支付单边日终市值绝对值。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-12-07 15:30 当日成交汇总邮件的 Excel 末列新增「交易员及成交笔数」，按 BCT 工号列出每行成交分布。原任务下次运行使用新版附件。[操作说明](account_daily_pnl/README.md#每天-1530-当日成交汇总)。

- 2026-12-07 策略台对账工作簿的「持仓与敞口对账」按指数绘制 5526 两侧名本和差额，并提供逐合约数量差明细。5524 按「多头＋收取」「空头＋支付」汇总同指数场外头寸，分列场外和场内 5524 数量、名本及日收益。公司更新后重跑原收益任务。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-12-04 基差台账对已结束组停止自动查价。所需相同代码的存续组继续刷新，历史组可手动刷新一轮。公司更新后正常重开台账。[台账交接](basis_trade_ledger/PROJECT_HANDOFF.md)。

- 2026-12-02 D1 日报统计将期权 linear 敞口图和 Excel 加入邮件末尾。首图中 pnl1 组汇总置于风险观察前，风险表增加期权行和三份日报合计。[日报交接](script_making/PROJECT_HANDOFF.md)。

- 2026-12-02 同封敞口邮件的期权 linear 明细增加「总Delta」非零条件。12 月 1 日真实样表由 20 条筛至 7 条。[敞口说明](script_making/STOCK_EXPOSURE_AUTOMATION.md)。

- 2026-12-02 D1 linear 年末盈亏文件可从次年年度目录或其中的日期分区回补。文件名和 Excel 业务日期均需校验通过。[回补说明](script_making/PNL_HISTORY_AUTOMATION.md)。

- 2026-12-02 D1 盈亏统计改用 linear，从最新日期倒序回补到上年 12 月 31 日。原纯个股敞口邮件增加场外期权 linear 敞口 Excel 和图片。[日报交接](script_making/PROJECT_HANDOFF.md)。

- 2026-12-01 指数增强按最新有效的互换方向更正回修历史，重算日收益和累计。用 11 月 24 至 26 日的日报验证，本机 JSON 可追溯更正前后的源行。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-12-01 指数增强区间累计改用可核验的逐段估值变化，早期合约归零退出后后续区间可继续计算。图右侧增加当日及累计总收益。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-12-01 指数增强历史从 3 月 4 日补查，缺项日留空。年内基准缺失时图和邮件显示从首个可核验共同交易日收盘起算的区间累计。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-12-01 收益日更的互换历史抓取按日期显示进度，独立处理缺档、超时和待续跑日期。策略台共享检查改用有超时的日报工作进程，本地归档可续用。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-12-01 指数增强收益图使用总收益累计线及每日柱，右侧保留三项收益。首轮补齐公盘逐日估值，后续只同步新增、漏跑或待复核日报。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-12-01 收益日更自动检查两类日报至计划交易日，加入「指数增强收益」和 5524 共同交易日核对。原工作台任务生成「业务收益分拆 汇总-日期」，按顺序展示策略台及指数增强两张内嵌图。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-12-01 策略台 Excel 按策略部交易台且确认书编号以 DOB 开头筛选，历史缓存按新口径重算。对账图并列两种总收益，盈利红柱、亏损绿柱。5526 取全账户净盈亏替换 Excel 股指期货收益。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-11-30 策略台对账修正跨年结清记录退出日报造成的余额跳变，增加「历史累计」和「ETF跨年核对」。公司可使用已有归档复算，再核对开年当日和最新累计。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-11-30 策略台对账 PNG 上半部叠放实际总收益的年内累计折线和每日盈亏柱，下半部显示 5526 实盘减 Excel 股指期货的年内累计差额。右侧同时列出 Excel 股指期货和 Excel 原口径总收益，分当日和年内累计。更新后原日更任务下次生成时生效。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-11-27 基差台账的「今日成交」新增「复制成交」，按交易组分段列出 ETF 和期货的买卖数量及加权成交价。[台账交接](basis_trade_ledger/PROJECT_HANDOFF.md)。

- 2026-11-27 基差台账支持修改未入账交易组的标的、删除整组或单笔流水、查看今日成交与当前敞口。公司更新后正常重开台账，原 SQLite 自动升级至版本 2。[台账交接](basis_trade_ledger/PROJECT_HANDOFF.md)。

- 2026-11-26 15:30 当日成交汇总的累计成交金额按买入为正、卖出为负统计。已登记任务在更新后下一次生成时生效。[操作说明](account_daily_pnl/README.md#每天-1530-当日成交汇总)。

- 2026-11-26 更新 Dashboard 同事包。内置 Python 与离线包，新增账号配置与下载公盘历史分红入口。[看板交接](dashboard/PROJECT_HANDOFF.md)。

- 2026-11-25 15:30 成交汇总和 09:25 账户收益可在新版工作台的任务编辑中修改收件人、抄送、标题、正文与前缀。公司同时更新 `swhy-email` 工作台并重新打开。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-11-25 当日成交汇总 Excel 按标的分组交替着色，买卖方向及数量分别用红绿区分。更新后下一次生成使用新版格式。[操作说明](account_daily_pnl/README.md#每天-1530-当日成交汇总)。

- 2026-11-25 收益统计新增独立的 15:30 三账户当日成交汇总。按标的和方向汇总当日成交数量及金额，Excel 通过原工作台发件账户发送，提供单独的收件人设置。更新后双击 `account_daily_pnl/trade-summary.cmd` 登记。[操作说明](account_daily_pnl/README.md#每天-1530-当日成交汇总)。

- 2026-11-25 询券概览精简为每只标的两行，库存显示合计股数、市值和费率，两融仅显示合计股数。134 项券单回归通过。[券源交接](securities_lending/PROJECT_HANDOFF.md)。

- 2026-11-25 询券消息改为「券源信息如下：」开头，明细剩余期限优先取表内期限，概览显示两融合计股数。134 项券单回归通过。[券源交接](securities_lending/PROJECT_HANDOFF.md)。

- 2026-11-25 券源工作台新增「复制询券明细」和「复制询券概览」。明细逐笔显示费率及剩余期限，概览按券单和同费率汇总。134 项券单回归通过，公司真实工作簿待验。[券源交接](securities_lending/PROJECT_HANDOFF.md)。

- 2026-11-25 券源工作台在标的下方新增「两融券单」，按完整代码显示同一当日工作簿的记录及 Excel 行号。132 项券单回归通过，公司真实工作簿待验。[券源交接](securities_lending/PROJECT_HANDOFF.md)。

- 2026-11-24 PnL 工作台旧任务可使用 `account_daily_pnl\setup-daily.cmd --register-only` 原地升级到发送邮件的 Python 入口。复用任务 ID 和原执行参数，登记时不试跑报表。日志会标出任务是否请求邮件结果。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-11-24 PnL 日更自动发布数据可算到的最近交易日。策略台按日报和同日 5526 对齐，T−2 回退照常出表和生成邮件结果，下次运行自动检查更新。日志列明各报表实际日期。本地 28 项专项通过，公司工作台实测待验。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-11-24 看板盘前按最近完成日读取合约。换月缺档时补核挂牌资料，已核验日线继续更新，并区分合约核验与 DDB 日线进度。[看板交接](dashboard/PROJECT_HANDOFF.md)。

- 2026-11-23 股指基差简报首页更新自动正文，优先展示两项有完整统计支持的跨期年化异常，标注分红估算和换月，合并同向量仓变化。[基差交接](index_futures_basis/PROJECT_HANDOFF.md)。

- 2026-11-23 看板概览、股指期货分位与指标分析沿用简报的分红估算和历史插值。盘中按配对报价源时查当时已知记录，悬浮与审计保留估算日期和来源。[看板交接](dashboard/PROJECT_HANDOFF.md)。

- 2026-11-23 股指基差简报统一同一借用分红快照的历史插值起点，修正 7 月换月附近的跨期分红跳变。[简报口径](index_futures_basis/recent_brief/README.md)。

- 2026-11-23 股指基差简报以新分红快照首次生效的交易日作插值端点，保证当天采用原始分红点数。[简报口径](index_futures_basis/recent_brief/README.md)。

- 2026-11-23 股指基差简报对历史分红作逐合约插值，缺下次快照且已到期时逐步衰减。未到期的末段沿用最近可用值。[简报口径](index_futures_basis/recent_brief/README.md)。

- 2026-11-23 股指基差简报以同品种较早且最接近的到期合约临时估算缺失分红，Word/PDF 及审计明细标明估算。真实分红按定价时点优先。[简报口径](index_futures_basis/recent_brief/README.md)。

- 2026-11-23 股指基差简报诊断可按需从公司公盘补收历史分红 Excel，按表日归档后生成同日简报并汇总缺口。[操作说明](index_futures_basis/recent_brief/README.md)。

- 2026-11-23 股指基差简报使用表内业务日和连续档位查询实际合约，兼容本地行情库中早于简报区间的历史映射。[说明](index_futures_basis/recent_brief/README.md)。

- 2026-11-23 股指基差简报兼容分红表实际合约列等待行情，按表日历史映射恢复，生成批次保留原始输入，诊断细化历史缺口和分位覆盖。[基差交接](index_futures_basis/PROJECT_HANDOFF.md)。

- 2026-11-23 看板按历史时点和实际合约匹配历史分红，缺项分位留空。盘中报价入库即更新，历史窗口统计按版本复用。[看板业务口径](dashboard/APP_MARKET_OVERVIEW.md)。

- 2026-11-20 股指基差简报按实际合约和历史生效时间选用分红，历史Excel归档后下次自动对齐。同批生成两套13页简报，跨期绝对价差独立成图。[说明](index_futures_basis/recent_brief/README.md)。

- 2026-11-20 股指基差简报的跨期绝对价差和年化曲线延伸至近六个自然月，跨期年化表增加前180个交易日的分位、均值和中位数。首页按近远月与次月变化、跨期、量仓简写。公司更新后从原入口重新生成。[简报说明](index_futures_basis/recent_brief/README.md)。

- 2026-11-20 PnL 日更增加收益互换日报独立同步与日期校验，检查结果保存供下一步统计使用；新业务计算口径待用户提供。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-11-20 基差简报正式接入示例布局：四品种16合约一页总表、跨期独立表、简洁卡片、30/60/120日分位＋均值＋中位数、绝对基差最后；仅前面合约/跨期表低饱和蓝灰/灰紫/暖灰，无绿色，后续图片配色保持示例原样。80项回归、72组统计及Word/PDF各11页检查通过，已有前端和每日任务直接复用。[说明](index_futures_basis/recent_brief/README.md) · [交接与公司复验](index_futures_basis/NEXT_CHAT_PROMPT.md)。

- 2026-11-20 策略台对账优先用 T−1 日报。日报滞后或文件不可读时，自动回退至最近可读交易日，用同日 5526 数据一并出图出表。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-11-20 收益统计完整日更随账户 JSON 生成策略台 PnL 对账工作簿和图片。对比 Excel 股指期货与 5526 实盘净盈亏，含每日、年内累计、差额和替换后合计。日报同步回补对账所需交易日期，缺项按日期展示。[PnL 交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-11-20 基差简报当前合约表的期货价、分红、基差、年化和指数统一显示两位小数，天数为整数，原始计算精度保留。20项相关测试及Word/PDF版式核验通过。公司pull后重新一键生成即可。[说明](index_futures_basis/recent_brief/README.md)。

- 2026-11-20 基差简报表格美化：跨期单行、实际合约与到期日留空，完整两腿保留审计。首页去绝对基差总结，年化逐品种固定00/01、02/03及四档当前均值和各自60日分位（历史每日组均值分布），再简述7日大变；量仓和跨期按人工原稿句式自动填数。79项测试、12组独立分位核验及Word/PDF分页检查通过，已有前端/每日任务直接复用。[说明](index_futures_basis/recent_brief/README.md)。

- 2026-11-20 收益统计改为从日终持仓检查点续算，双击原入口自动补齐漏跑的交易日。Wind 按标的、交易日和字段复用缓存，日志显示复用、新下载和待补。[操作说明](account_daily_pnl/README.md)。

- 2026-11-20 公司根目录新增「收益统计.cmd」，每天点击一次可用原 BCT 登录日更。账户收益 JSON 提供后续统计复用。[日更与接口说明](account_daily_pnl/README.md)。

- 2026-11-20 场内日更新增首次配置入口，复用公司工作自动化工作台、自动补跑及本机加密登录。新任务默认工作日 09:35，登记后试跑前一交易日。[首次配置](account_daily_pnl/README.md)。

- 2026-11-19 基差简报增加四品种原生当前合约表：实际/连续代码、原价、分红、调整后基差、年化、到期日，并内列02−01、03−02；所有跨期统一远减近。年化逐品种判断00/01与02/03，组内差≤1个百分点才取简单平均，分化逐档说明，不跨品种平均；过滤换月跳变的趋势归因。Word/PDF默认11页，已有前端及每日任务直接复用，75项相关测试及双格式分页核验通过。[说明](index_futures_basis/recent_brief/README.md)。

- 2026-11-19 基差简报按人工改写优化描述规则v3：整体节奏、三段走势、品种共同分位、次月变化及总持仓历史高位，减少逐合约数字罗列。修复遗漏公司看板app/numeric_excel独立分红配置和raw缓存，新增配置监控及分红早于行情超过7天的抬头提示；仍只读本地、不启动同步任务、不改源文件。公司pull后重新生成验证最新分红业务日。[说明](index_futures_basis/recent_brief/README.md)。

- 2026-11-19 场内收益增加按账户单列手续费、结算权益差与成交估值对账。全量日更输出历史至今及本年每日统计和收益 PNG。[用法与口径](account_daily_pnl/README.md)。

- 2026-11-19 基差简报加入同日指数/实际期货收盘价与分红核对行，跨期两腿分别显示；综合观察前置独立首页，15号正文按绝对、年化、量仓、跨期四部分先整体后少量异常，基差比较30/60日、量仓7/30/60日，无明显变化不强行展开。保留4张高清原图，Word/PDF默认9页，前端和既有每日任务自动复用。64项相关测试通过，双格式各9页逐页核验；预览仍10月15日行情/9月18日分红，公司实际Wind运行待验收。[说明](index_futures_basis/recent_brief/README.md)。

- 2026-11-19 新增三账户场内日更。公司拉取代码后，将单独交付的历史 Excel 包放入模块，再双击单日测试入口。常规入口按交易日下载和补跑，Wind 回补同日缺价，未核实资金口径在报表中明确提示。[场内日更交接](account_daily_pnl/PROJECT_HANDOFF.md)。

- 2026-11-18 基差简报移除各页生成/口径/图注，图片与卡片后统一追加可编辑综合观察；本地最新分红按表内业务日选择，纳入已保存的看板缓存，新增源快照与F+G−S逐行校验。规则树+模板自动描述40日走势、年化/跨期分位及量仓，保存判定特征供后续扩展。58项相关测试通过，Word/PDF各8页逐页核验；本机最新分红仍9月18日，预览行情10月15日。既有自动任务和其他模块保持。[说明](index_futures_basis/recent_brief/README.md)。

- 2026-11-17 基差前端新增一键生成并打开Word/PDF简报及查看/目录/改图重排/接入自动化入口；8页A3横向，4张PNG+SVG保留，不生成HTML。按追加要求去掉00年化线，改为00—03当前值及30/60/120交易日分位表；跨期同式，量仓下自动总结连续增减/均值方向，顶部按60日均值偏离和历史日均变幅选异常。54项相关测试及后补14项卡片复核通过，Word/PDF各8页逐页检查；本机原Work Automation已登记启用唯一工作日16:10任务，原邮件/日报/FOF计划未改，重复接入幂等。公司pull后在基差前端点一次“接入每日自动化”按公司路径登记。Wind及公司现场运行待验收，预览仍10月15日行情/9月18日分红。[每日生成及保存位置](index_futures_basis/recent_brief/DAILY_GENERATION.md)。

- 2026-11-17 基差简报统一发布：4张高清长图及SVG、自动变化卡片、单合约与跨期此前60交易日分位、四合约量仓总和；T≥1均纳入，分位红点标Pxx%比例，实际年化值在卡片，年化变化改用百分点。新增daily单次CMD先尝试Wind增量补缺（含最近80交易日成交量缺口）再生成，31项专项验证通过。已找到现有Work Automation 0.6.0及桌面入口，提供[每日生成方法](index_futures_basis/recent_brief/DAILY_GENERATION.md)，建议工作日16:10，不改现有任务。用户本轮明确授权，本轮及此前3次本地基差提交一并发布；原外发审批待确认状态已解除，版本以远端统一分支为准。预览仍使用10月15日行情/9月18日分红，公司Wind和每日计划待现场验收。

- 2026-11-17 基差简报继续完善（本地，尚未推送）：3800像素长图+SVG，当前菱形在蜡烛中心，自动指标卡和最近5日高亮；用户确认本简报T≥1均计算、T=0留空，00使用蓝色右轴避免压缩01—03。新增本地输入变化后自动生成的`--watch`/CMD入口及latest固定阅读页。25项专项验证通过；沿用已有10月15日行情、9月18日分红。既有外发审批未确认，未重试推送。[说明](index_futures_basis/recent_brief/README.md)。

- 2026-11-17 基差简报续改（本地，尚未推送）：用户确认此前60交易日年化分位，四品种各自合并单合约走势与四根蜡烛，跨期01−02/02−03同式另合并一图；量仓改为四合约总成交柱形+总持仓曲线，共4图。18项专项验证通过，现有2026-10-15行情/2026-09-18分红生成预览。既有外发审批未获确认，不重试远端推送。[说明](index_futures_basis/recent_brief/README.md)。

以下为本轮统一发布前的初版验证记录；其中早期“尚未推送”状态已由本轮明确授权及统一发布替代。

- 2026-11-17 基差新增独立三图简报子项目：四指数00—03的绝对基差/分位蜡烛/量仓，01−02与02−03跨期并入前两图，附当前实际点数和简短变化说明。原目录与统一分支各12项专项验证通过（后者ResourceWarning视为错误），两目录真实预览计算CSV逐项一致；已有四品种2026-10-15行情与2026-09-18分红生成首版，未更新11月数据。统一分支直接发布，原工作台/Word保持，使用现有Python运行 `python -X utf8 -m index_futures_basis.recent_brief`；公司保持本分支一次 `git pull --ff-only`。公司路径/最新缓存与现场运行待验收。[说明](index_futures_basis/recent_brief/README.md)、[交接](index_futures_basis/PROJECT_HANDOFF.md)。

- 2026-11-17 同事版压缩包已更新，包含临期参数默认1天及使用说明；内置Python实际解压离线检查和44项相关测试通过。包路径、大小、SHA及包内运行提交见[看板交接](dashboard/PROJECT_HANDOFF.md)。

- 2026-11-17 看板临期过滤移入数据更新/设置，默认最小剩余自然日1；绘图、当前年化、20/60分位、指标统计和补数审计统一使用，保存重算并记忆。576项完整本地回归通过，公司实盘待核验；旧同事ZIP未重制。[看板交接](dashboard/PROJECT_HANDOFF.md)。

- 2026-11-13 看板阶段交接已整理：[当前交接](dashboard/PROJECT_HANDOFF.md)记录应用及同事包版本、包路径、验证边界和公司待验收事项；后续以 Git HEAD 与实际包内版本分别核验。

- 2026-11-13 同事包新增桌面快捷方式创建入口，说明内置Python路径、WindPy对应解释器和独立WindPy Python设置；真实Wind安装和登录待公司验证。[交接](dashboard/PROJECT_HANDOFF.md)。

- 2026-11-13 数据VPN默认网关和证书指纹：新用户填写本人账号密码即可保存，已有信任配置优先；当前网关证书与原信任指纹匹配。44项相关测试通过，公司新电脑实际连接待验收。[交接](dashboard/PROJECT_HANDOFF.md)。

- 2026-11-13期限结构默认坐标：四品种概览及详情固定−10%至0%，只有越界时扩展，当日不收缩。本轮68项相关本地测试通过（21.687秒），内置Python另有59项关键测试通过；上一提交559项完整回归通过。 同事包需公司新电脑及实际网络验收。[交接](dashboard/PROJECT_HANDOFF.md)、[同事配置](dashboard/PORTABLE_SETUP.md)。


- 2026-11-13指标图输入：移除上下按钮，输入提交后只更新对应图；正常30秒行情重绘继续。559项完整本地回归通过，131.311秒（含加载），无跳过，ResourceWarning作为错误；内置Python另有53项关键测试通过。 同事包需公司新电脑及实际网络验收。[交接](dashboard/PROJECT_HANDOFF.md)、[同事配置](dashboard/PORTABLE_SETUP.md)。


- 2026-11-12指标图窗口标签：每图改用“坐标轴窗口”“指标计算窗口”，输入框只显示数字，保持独立保存与原统计口径。本轮84项相关本地测试通过（17.529秒），内置Python另有48项关键测试通过；上一轮完整551项回归通过。 同事包需公司新电脑及实际网络验收。[交接](dashboard/PROJECT_HANDOFF.md)、[同事配置](dashboard/PORTABLE_SETUP.md)。


- 2026-11-12卡片与指标参数：概览卡新增剩余自然日和缩小价格，四图独立t_w/t_z及持久化。551项完整本地回归通过，155.545秒（含加载），无跳过，ResourceWarning作为错误。 同事包带独立Python/离线依赖；随包历史截至10-16，分红快照09-18，公司新电脑及DDB/UNC待验收。[交接](dashboard/PROJECT_HANDOFF.md)、[同事配置](dashboard/PORTABLE_SETUP.md)。


- 2026-11-12四品种期限结构坐标，基线2acf89c：IF/IH/IC/IM两处曲线缺项沿用，每日纵轴按可用值范围上下各留2个百分点，小幅波动不缩放、越界单侧扩展，横轴不随暂缺收缩。543项完整回归通过，136.377秒（含加载），无跳过，ResourceWarning作为错误。 公司实际行情及新功能待复测；分发包暂缓。[复测](dashboard/APP_COMPANY_TEST.md)、[交接](dashboard/PROJECT_HANDOFF.md)、[验证](dashboard/APP_VALIDATION.md)。


- 2026-11-12期限结构与同事配置，基线da2aca5：两处曲线沿用同合约有效旧点并标源时，新增本机VPN账号表单、Python选择与隔离补齐、公盘UNC及可搬运数据路径。537项完整回归通过，135.572秒（含加载），无跳过，ResourceWarning作为错误。 本轮未生成分发ZIP，独立Python/离线wheelhouse与公司验收留待后续；[配置](dashboard/PORTABLE_SETUP.md)、[交接](dashboard/PROJECT_HANDOFF.md)、[验证](dashboard/APP_VALIDATION.md)。


- 2026-11-12行业变化补全，基线a628472：完整历史优先，缺项时展示部分配对或基于真实权重与行情的估算，显式样本和基准日期。510项完整回归通过，130.731秒（含加载），无跳过，ResourceWarning作为错误；较上版新增14项。 公司a628472包确认约30秒定时重绘、DDB隧道认证、同次关闭7.247秒；新图公司验收待更新。[复测](dashboard/APP_COMPANY_TEST.md)、[交接](dashboard/PROJECT_HANDOFF.md)、[验证](dashboard/APP_VALIDATION.md)。


- 2026-11-12公司复测与同屏概览，基线da50685：四品种卡图同屏、ETF表配色放大、指标末点加大，安全记录定时绘图与行业权重可比原因。496项独立完整回归通过，136.744秒（含加载），无跳过，ResourceWarning作为错误；原490项重跑，新增6项。 公司da50685包完整，IC03实时单时点五组Z/分位有值且公式复算一致；DDB复用隧道并认证、查询部分完成，同次关闭3.355秒。连续30秒重绘与IC/IM上次权重缺失确因需新报告；[复测](dashboard/APP_COMPANY_TEST.md)、[交接](dashboard/PROJECT_HANDOFF.md)、[验证](dashboard/APP_VALIDATION.md)。


- 2026-11-12概览与指标刷新，基线95869c2：30秒绘图、缺项解释与安全盘后回退，20/60同窗均值中位数及两端高亮，概览四品种期限/成交/持仓、行业权重变化和ETF总览。490项独立完整回归通过，123.232秒（含加载），无跳过，ResourceWarning作为错误；原469项重跑，新增21项。 最新95869c2公司包两份Overview缺失，不能判断新页Z/分位或同次安全关闭；本轮诊断安全修复与新界面待[公司复测](dashboard/APP_COMPANY_TEST.md)。[交接](dashboard/PROJECT_HANDOFF.md)、[验证](dashboard/APP_VALIDATION.md)。


- 2026-11-11正式指标分析页，基线39760f0：一品种/四图、可调t_w/t_z、均值中位数虚线跨图、跨期同日S分母；逐日合约/D/T和图外历史、版本LRU、冻结快照及所选品种有界日线维护接入，原20/60与32/A02暂停保持。469项独立完整回归通过，105.841秒（含加载），无跳过，ResourceWarning作为错误；原438项全部重跑，新增31项指标页回归。 100%/125%三尺寸离屏截图核验，1536×864/125%四图无滚动。b7新公司包9JSON完整，11-10四指数+16期货昨收及原20/60恢复，DDB新端点复用隧道并认证查询、仍缺16 OI/12ETF close，同次关闭2.731秒。新页公司现场仍待[复测](dashboard/APP_COMPANY_TEST.md)；[实现](dashboard/docs/INDICATOR_PAGE_PROPOSAL.md)、[交接](dashboard/PROJECT_HANDOFF.md)、[验证](dashboard/APP_VALIDATION.md)。


- 2026-11-11指标页方案与接续交接：运行源码仍为已推送b7d5d55，本轮仅文档/模拟示意，没有运行代码变更或新公司验收。新增一品种可切换的基差两图＋03−02/02−01跨期两图；四项统计统一t_z，均值/中位数虚线跨t_w，跨期分母同日指数S已获用户确认。正式页尚未实现，32/A02继续暂停；DDB不暂停，HTTP会话推定/192.168.198.77:8904及11-10/原20与60仍待新安全包。[分析](dashboard/docs/INDICATOR_PAGE_PROPOSAL.md)、[新对话提示词](dashboard/docs/NEXT_COMPANY_RETEST_PROMPT.md)、[交接](dashboard/PROJECT_HANDOFF.md)。

- 2026-11-11 HTTP连续会话核验，基线596839d：HTTP缺显式交易日时，仅在连续交易时段用两次已归档行情交叉核验：同实际代码/稳定昨收、真实市场字段变化、源时钟随接收时间推进且新鲜；通过后按交易日历补准确前一日close，并明确标注corroborated_live_session/日期推定，不能声称交易所认证日期。盘前/午休/盘后、静止或陈旧快照、冲突日期及换日/换时段证据不放行。 用户最新要求DDB不暂停，继续原自动数据VPN/历史补齐；已手动连接且新地址192.168.198.77:8904可达时复用现有隧道，不重复登录。实时VPN仍手动，原DDB/VPN配置、账户密码和原文件不改。 438项独立完整回归通过，103.831秒（含加载），无跳过、ResourceWarning作为错误；原420项重跑，新增18项连续会话证据、日期边界、缓存重算与DDB隧道复用验证。 公司596839d包已证HTTP20个标的全因source_trade_date_missing补入0，DDB停route/waiting_vpn/login，11-10四指数+16期货收盘缺失。本轮新会话推定方案与用户修复后的DDB连接仍待新公司包，不以本地模拟代替源端验收。 [公司复测](dashboard/APP_COMPANY_TEST.md)、[交接](dashboard/PROJECT_HANDOFF.md)、[验证](dashboard/APP_VALIDATION.md)。

- 2026-11-11 HTTP昨收优先，基线30937eb：本地日线优先，再用HTTP yesterdayClosePrice补源交易日的准确上一交易日，重新核验缺口后DDB仅补剩余历史收盘及最近完成日OI。HTTP必须带明确且一致的tradeDate/tradingDate/tradingDay、匹配实际securityId，并核验两日挂牌/到期和交易日历；只有时分秒或盘前旧快照不入日线。盘后昨收仍写前一交易日，不写当天；昨结算/当前价/当前OI不代替昨日数据。 420项独立回归通过，117.339秒（含加载），无跳过、ResourceWarning作为错误；原395项重跑，新增25项HTTP昨收、日期/合约/路由与页面缓存回归。 公司真实HTTP是否提供可认证交易日、11-10两腿收盘、全部四档20/60分位和新DDB端点仍待新安全反馈包；不把本地合成测试当公司已补齐。 [公司复测](dashboard/APP_COMPANY_TEST.md)、[交接](dashboard/PROJECT_HANDOFF.md)、[验证](dashboard/APP_VALIDATION.md)。

- 2026-11-11追加，基线b1d1f44：用户澄清为期货年化分位“缺收盘”。DDB有效收盘先保存、缺OI独立补；相同价格不重复计进展/归档。独立校验错误保留安全明细后继续其他有界任务，网络/SDK失败仍停止；分位悬浮与更新页显示具体缺项，收盘/持仓待补分列。395项完整回归通过，110.116秒（含加载），无跳过、ResourceWarning作为错误；原388项全部重跑，新增7项价格/OI隔离、分位恢复、批次隔离和缺口解释回归。 同一模拟回包复现旧版丢收盘，新版20/60恢复且OI仍缺；实际公司根因/新源11-10待反馈。[交接](dashboard/PROJECT_HANDOFF.md)、[验证](dashboard/APP_VALIDATION.md)。

- 2026-11-11看板DDB与更新页，基线d4c2b9b：App使用发布端点192.168.198.77:8904（显式App设置优先），数据网络/会话一致，原账号密码/TLS文件不重写。更新页整体滚动、分组、40像素输入框；概览/设置区分价格日、DDB目标及Y盘分红日，诊断导出维护阶段和目标。388项回归通过。本机3秒直连超时、未查询11-10，不作公司失败证据；公司更新后按[测试步骤](dashboard/APP_COMPANY_TEST.md)核验。原数据/配置/Excel/四提示词/唯一归档保护，公式和32/A02暂停保持。[交接](dashboard/PROJECT_HANDOFF.md)、[验证](dashboard/APP_VALIDATION.md)。

- 2026-11-10看板启动提速/整理，基线c730d46：新b5746c7公司包9JSON完整，同次安全关闭6.153秒；16档OI×价格×乘数及双饼图金额复算一致，来源11-09日线，300分批已运行。用户确认其余ok后，完整预检/GUI改同解释器复用导入，已排空旧会话跳过CIM，保留失败和写入者安全接管；增加启动时序，新增[常用入口](dashboard/常用入口/README.md)。本机隔离三次中位3.474→2.188秒，298项回归通过，公司新启动仍待测。122旧验证文件核验归档、12可重建字节码清理；原数据/配置/四提示词/唯一归档保留。采集参数未改，补正正常App时段外60秒有限快照与默认Overview离线的区别。[交接](dashboard/PROJECT_HANDOFF.md)、[验证](dashboard/APP_VALIDATION.md)、[源码采集说明](dashboard/APP_MARKET_OVERVIEW.md#按源码核对的采集流程)。

- 2026-11-10看板新对话交接，运行源码已发布b5746c7并核验远端，267项回归属于该次运行修复。本次仅更新[接续提示词](dashboard/docs/NEXT_COMPANY_RETEST_PROMPT.md)及交接：新对话先收新反馈包，再结合用户新想法；补全当前主HTTP3秒/成分300只分批每轮约5分钟、低回包后续轮100、HTTP昨收、Wind/Y/DDB分工及持续缓存/安全排空说明。采集参数/接口/数据未改，未启动新采集或冒称新公司验收；新功能真实金额/交互等新包。

- 2026-11-10公司下午反馈，基线365fe84：9份runtime JSON确认12只ETF×60条三个月规模、1798/1800股票报价、同次安全关闭7.422秒；214分类及428历史D零占位仍缺真实来源。修复四指数真实缩放点击；300只/15秒、仍5分钟轮询，失败/缺项优先、低回包下轮100；冻结成分代次。中比例全卡并增大数字，期货横条加粗/文字内嵌；当前配对或派生暂缺时显示层沿用上次完整基差/年化/分位和源时、现价独立更新，raw仍严格。ETF下半页改为同日完整前三+其它和四实际期货持仓名义本金双饼图，OI×价格×乘数（IF/IH300、IC/IM200），不以成交量/伪0替代；仅当前16合约最近完成日OI真实缺口本地优先，价格独立保存，旧历史/数据不动。267项/53.505秒最终回归通过，新图实际金额及新交互待[一键复测](dashboard/company_retest.cmd)反馈；见[验证](dashboard/APP_VALIDATION.md)、[交接](dashboard/PROJECT_HANDOFF.md)。

- 2026-11-10看板最终显示收尾，基线1b621fc：部分成分剔除缺项计算行业篮子/贡献、旧权重带日；100只/15秒、约5分钟独立轮询，每批raw/SQLite及分类显示缓存持久化，默认不补全部成分DDB日线/不自动逐股Parquet导出，原归档保留。ETF数字重点、现有Wind字段补三个月规模曲线/真实相邻两期变化，缺历史不伪造0，占比维持同日全集分母。期货图例对色，默认中比例1080p全卡可见，大可滚动/小更紧凑。新增[一键复测CMD](dashboard/company_retest.cmd)串起更新、开窗、正常关闭、关闭后Overview和安全JSON ZIP。最终本地结果见[验证](dashboard/APP_VALIDATION.md)，公司实际历史与新关闭耗时待最后反馈；当前年化/逐日D/连续20与60分位及32/A02边界保留。


- 2026-11-10公司看板，基线12f34f1：33份公司JSON确认Y三表/最新11-06、16合约D映射及计算一致，同一运行安全关闭73.499秒。按用户新要求历史缺D暂0，补旧历史D后按版本重算；当前D/缺价/映射/冲突门槛保留。顶部显示分红表日，数字去“估”，悬浮/诊断保留补零信息。ETF无盘中值时主位显示带日收盘溢价，规模/占比/价差突出，下方只比较当前三只真实两期规模，含日期且不标份额/净申赎。有界本地归档读取，无新增接口。230项最终回归通过，新版公司UI/分位仍待更新复测；[交接](dashboard/PROJECT_HANDOFF.md)、[命令](dashboard/APP_COMPANY_TEST.md)。

- 2026-11-09开仓时点对照：用户授权0.5退出策略增加entry_timing=signal_close，默认仍next_observation；仅开仓当日close，阈值退出下一有效观测，到期同日双平。沿用保存因子和原账户逻辑，8账户独立重跑及199笔同日信号/成交、两腿账务/实际价格核验通过，旧口径40原生账本完全一致，170项回归与Ruff通过。新Excel分列信号/成交/回撤分位，两口径各一页签，无引用和表下说明；真实结果本机外置不入Git，DDB/VPN暂停、Z未访问，公司现场待运行。[参数调用](dashboard/backtest/CALENDAR_REVERSAL.md)、[交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-05新对话交接留存：仅持有到期放大报告的说明/模板版本007d49b与本机交付、核验证据已记录在[回测交接](dashboard/backtest/PROJECT_HANDOFF.md)，附可复制的新对话提示词。下一轮主题为跨期价格差反转，具体问题待用户说明；不预设沿用旧参数，不启动新回测、调参或获取。本轮只更新交接与发布说明，真实结果保留原位。

- 2026-11-05仅到期放大报告接续6d789bf：用户删除0.5退出，仅保留01-02/02-03、同账户低分位多/高分位空、四品种共8账户，100%保证金及其他参数不变。复用既有到期结果，因子/CTA/执行0次重跑；六页每跨期三页（数值/2×2分布、整页历史、收益回撤/案例），图表空间约2-3倍。24PNG/22CSV/3HTML和PDF本机外置，22CSV对应行完全一致，104原生PDF单元格、报价/p/持仓/回撤标记及ZIP校验通过。模板tune固定expiry、2配置/8账户，旧比较归档；DDB/VPN暂停、Z未访问，公司现场待运行。[当前调用](dashboard/backtest/CALENDAR_REVERSAL.md)、[交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-05用户澄清后的跨期四种情况：同一账户低分位做多、高分位做空；仅到期/0.5两种退出×01-02/02-03，四品种独立共16账户。保存因子复用0次主要计算，16账户单独重跑/前缀/账务核验；到期8账户的五份原生账本与旧PDF对应结果完全一致。6页PDF恢复指定v7样式，并按追加要求不同退出分别成页：前4页每情况一页数值/分布/案例/收益回撤，后2页各一种退出的全历史点差/p/持仓。前版单尾32保留为未采用比较；模板tune为4配置/16账户。真实结果不入Git，DDB/VPN暂停、Z未访问，公司现场待运行。[当前调用](dashboard/backtest/CALENDAR_REVERSAL.md)、[交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-05前版未采用的单尾比较：此前将低分位仅做多、高分位仅做空拆开，分别比较回到0.5与持有到期；两通道、四品种共32独立账户，双腿100%保证金。复用保存因子，32账户单独重跑、前缀/账务及355笔方向与分位核验；167项离线回归和Ruff通过，零交易账户返回带列名的空结果。图中空仓显示连续通道，持仓显示锁定pair，去掉叠加灰线，价格是原始点差、信号p来自年化价差；6页PDF与78图/18CSV外置。用户澄清后改用上方同账户双向16账户，不将单尾结果相加。真实结果不入Git，DDB/VPN暂停、Z未访问；公司现场待运行。[口径与命令](dashboard/backtest/CALENDAR_REVERSAL.md)、[交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-05跨期曲线颜色纠正接续07d9861：每笔实际开仓至平仓整段按最终扣费后净PnL，盈利红、亏损绿，未平仓按期末净浮盈亏，连续参照/空仓灰色；点差/p、单笔放大、账户曲线及离线交互统一，蓝/紫状态带仅表多空。6页PDF、32PNG/30CSV另存，新增逐笔颜色基准CSV；115笔逐腿/费用/颜色、保存报价/p和图形逐笔核对，原29CSV及545项旧文件SHA不变。本轮无因子/CTA/执行重算，真实产物不入Git。[口径](dashboard/backtest/CALENDAR_REVERSAL.md)、[交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-05跨期报告排版接续86b53de：第2/5页整页放大点差/分位/持仓图，去重复说明，保留实际多空与日期；点差绘图区约宽19%、高47%。PDF仍6页，其他四页内容及渲染像素相同，29CSV不变；新页/嵌图/原生表/全部链接及包CRC/SHA已核验。仅说明更新入Git，真实报告与数据仍本机忽略，因子/CTA/执行未重算。[交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-04跨期报告接续928d16a：用户确认四品种2×2全历史版式后，点差下方补入同轴保存原始p及实际持仓，0.9/0.1与信号/成交/退出p明确区分。已完成6页A3横向PDF，首页前置全部8账户收益/年化CAGR/最大回撤日期/Sharpe与总结，收益分布含各自胜率及盈利/亏损均值，曲线后置；32PNG/29CSV/8笔放大案例外置。原生表逐格对账、6页逐页渲染、离线交互/原生持仓/保存p及包CRC/SHA核验通过，403项旧产物SHA保持。沿用100%账户，本轮因子/CTA/执行均0次重算；真实报告/数据/配置不入Git，旧报告保留，DDB/VPN暂停，Z未访问。[口径](dashboard/backtest/CALENDAR_REVERSAL.md)、[公司调用](dashboard/backtest/COMPANY_BACKTEST_TEST.md)、[交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-04跨期图表接续ad0e4c0：大回撤pair放大，直接写明每腿买卖实际代码及手数、价差上涨时盈亏；新增整笔/回撤段专表，分列日期、点差变化、实际pair起止p、原信号p及期间毛净PnL/新增费用。连续图换档处断线，逐日拆解旧pair变动与换pair差异，单品种详图附信号/成交/前高/谷底/平仓节点。独立对账区间表、逐日两腿及全部跳变等式；保留100%账户、原胜率/收益及旧报告，先示例、确认后PDF。DDB/VPN暂停，Z未访问。[口径](dashboard/backtest/CALENDAR_REVERSAL.md)、[交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-04跨期图表接续0553502：保持100%保证金8账户数值，红涨绿跌；每通道四品种分别选择单笔持仓峰谷回撤最大案例，在全历史近减远点差上高亮实际pair及持仓/峰谷区间。新增实际成交后持仓状态带和样本末是否持仓，离线交互可查方向、代码与手数。逐日对账全部历史价格/原引擎持仓、独立重建逐笔PnL与案例排名，旧因子/结果/报告SHA不变。本轮仅更新PNG/HTML/CSV预览，待用户确认再做PDF；不重跑因子/CTA/账户，不访问Z/DDB/VPN。[口径](dashboard/backtest/CALENDAR_REVERSAL.md)、[交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-04跨期100%保证金接续c62e1d5：01-02/02-03 × 四品种、原始q_open=.9持有到期，8账户改为双腿各100%保证金，原引擎重算手数/费用/权益；原因子复用0次计算，旧20%及旧PDF保留。收益数值与分布合并、明确年化/非年化，回撤详图标多空方向，原始点差与带方向含费净盈亏点数分上下显示。164回归及保证金/因子复用复测、8账户单独重跑/前缀/账务对账通过，Ruff通过。仍先PNG/HTML示例，用户确认后做PDF；真实数据/配置/结果不入Git，DDB/VPN暂停、Z未访问。[说明](dashboard/backtest/CALENDAR_REVERSAL.md)、[公司步骤](dashboard/backtest/COMPANY_BACKTEST_TEST.md)、[交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-04相邻跨期接续e8915e8：当前01-02/02-03 × 四品种，仅原始q_open=.9持有到期，8独立账户。因子显式声明channels，CTA只查已保存通道；新增矩阵--q-open/--exits，旧48方案兼容保留。8账户独立重跑、前缀/重读/账务核对和163项回归通过，engine/api不改。先交收益/回撤/Sharpe数值表、后置曲线及最差两笔实际价差PNG/HTML预览，待用户确认再做PDF；真实数据/配置/结果不入Git，DDB/VPN暂停、Z未访问。[调用说明](dashboard/backtest/CALENDAR_REVERSAL.md)、[公司步骤](dashboard/backtest/COMPANY_BACKTEST_TEST.md)、[交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-03跨期专项接续212d95f：01-03/02-03 × 四品种 × 原始q_open=.8/.9 × 到期/q_close=.6/.4共48独立账户，双腿20%保证金。因子保存旧实际pair相对入场通道前60日分布的退出p，CTA只查表，原执行引擎不改；逐笔入场保证金收益、两腿费用/PnL和回撤日期对账，48账户单独重跑及因子前缀/重读一致。总结PDF限6页，完整CSV/HTML/PNG本机外置；数据/配置/结果不入Git，DDB/VPN暂停，本轮未访问Z。见[调用与调参](dashboard/backtest/CALENDAR_REVERSAL.md)、[公司步骤](dashboard/backtest/COMPANY_BACKTEST_TEST.md)、[交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-03研究报告/公司复现接续d63e670：本机42页PDF首页为总结图，含16组曲线、实际pair两腿、跨期及396行归因附录；公司数据ZIP带7份原SHA快照、离线报告、配置准备脚本及逐文件清单，真实产物不入Git。公司首次按同数据计算本机因子，后续CTA复用；四配置计划1/16/32/4及795日/172参考读取通过，原40个输入/因子SHA不变。PDF逐页渲染和包SHA核验通过，无引擎修改、无Z/DDB/VPN操作。[公司获取与调参步骤](dashboard/backtest/COMPANY_BACKTEST_TEST.md)，公司现场仍待运行。

- 2026-11-03仅多期货研究接续`b99094b`：新增期现CTA的allowed_future_side=long，仅低尾反转做多实际期货/空指数并持有到期；默认both保留旧双向组，跨期不变。slot_study复用已存合并因子0次计算，原始连续/实际因子不变；新报告/桌面曲线用收益率%，腿/pair按所属账户初始资金计算贡献。150项回归、Ruff、四页1080p/4K及216组交互通过，786个实际pair百分比纵轴及合计/两腿贡献线已核验。新18case/72账户全部完成，跨期权益/持仓/成交与旧组完全相同，40个输入/因子文件SHA未变。真实配置/结果仅本机，DDB/VPN暂停，Z源未操作；[规则和调用](dashboard/backtest/FIXED_SLOT_STUDY.md)、[模板](dashboard/backtest/long_future.config.example.json)、[交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-03标准调参接续 `1fdcac5`：兼容目标明确为当前Delta1，workflow tune直接复用原因子→CTA→执行框架；四段配置增加可选grid/cases/max_runs，可预览、自动缓存因子/不变CTA，并保存每组有效配置及原生回测结果。桌面保留批次配置，因子参数变化后禁止误用旧因子跑CTA。148项回归及Ruff通过，连续/实际两份因子均核验不变；8合成配置仅2次因子/4份CTA，2024起冻结因子4组真实阈值/费用配置计算0次、16账户完成，未额外全量搜索。图例及蓝历史/紫条件回归区别、跨期阈值图说明见[调参说明](dashboard/backtest/PARAMETER_TUNING.md)；[期现模板](dashboard/backtest/tuning.config.example.json)、[跨期模板](dashboard/backtest/tuning.calendar.config.example.json)。数据/结果仅本机，DDB/VPN暂停，Z源未操作。

- 2026-11-03固定档位研究接续 `e778dff`：用户确认16组独立期现账户、4组跨期，不共享资金/指数净额，固定入场档位但锁定实际代码至到期；中心化0.9/0.8保留。新slot_study/slot_report复用因子，逐品种/档位/实际合约比较历史分位与条件回归及两腿毛/净PnL、费用。用户已授权Z只读导入本地data新快照，默认仍拒绝直接Z和旧混合缓存，显式标记＋SHA清单核验；DDB/VPN暂停。新快照含2023暖启动，评估2024-01-02—2026-10-14，18case/72独立账户全部对账；141项回归、Ruff、四页恢复/1080p/4K、216组离线交互通过。真实源和结果只留本机，公司待验收。[当前口径和调用](dashboard/backtest/FIXED_SLOT_STUDY.md)、[模板](dashboard/backtest/slot.config.example.json)、[交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-03 回测结构研究接续 `c736eb8`：01−03 用真实剩余自然日差年化，收益增加实际自然日CAGR；每品种历史期限结构条件分位回归保存原始p/q/模型诊断，CTA单独将各实际合约转成独立期现pair，同品种共享资金并保持旧pair手数。实际净指数费用/保证金及跨期两腿归因逐日对账，生成PnL/收益/具体持仓和离线交互报告。138项回归、Ruff、四页1080p/4K、144组浏览器交互通过；已有纯源区间12方案/48品种账户，真实结果仅本机。DDB/VPN继续暂停，完整2024至今和公司现场仍待后续。[结构研究与调用](dashboard/backtest/TERM_STRUCTURE.md)、[模板](dashboard/backtest/structure.config.example.json)、[交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-02 回测框架接续 `6777c4d`：统一 DataConfig 和 Parquet/注册分片适配、路径冲突及纯来源拦截、数据版本/绝对路径/覆盖清单；因子/CTA 独立保存、重载和复用，四段配置及桌面四页完整恢复。保留原因子和固定/Z，新增连续价格/价差及01−03反转持有到期；neutral_units 保证合约等价权重与数量零和，逐腿资金核算，新默认固定保证金100%，旧明确情景保留。125项离线回归、Ruff、1080p/4K四页通过；合成4账户32条成交。DDB/VPN继续暂停，真实行情未搬动/复制，纯源覆盖仍2025-07-01—2026-10-14，公司现场待验收。[调用与示例](dashboard/backtest/WORKFLOW.md)、[数据规范](dashboard/backtest/DATA_FORMAT.md)、[交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-02 回测接续 `20f526f`：新增按整数期货手数生成 200/300 反向指数单位、配对资金/费用预算、关联到期双平、逐合约独立账户及目标不变保持手数。60 日中心化分位 0.9/0.8 反向择优持有到期专项，含全部实际合约、两腿归因、因子与 PnL/回撤报告；102 项回归及 4/76 账户 1080p/4K 离屏重开通过。已知混合 Z 来源缓存拦截并隔离内部旧试跑。纯 DDB 现有覆盖仅 2025-07-01—2026-10-14，完整 2024 至今仍缺数据；只读一次性补取入口已备，网络连接审批待用户明确回复，自动增量仍后续。源码发布不含行情/真实报告，见[专项说明](dashboard/backtest/CARRY_STUDY.md)与[交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-02 回测接续 `3eaa765`：新增剩余自然日和默认 d0=0 的到期 close 强平，禁止临期新开、保留其他合约；00—03 计算面板、去分红年化/同档历史分位、固定与 Z 阈值 CTA，最终因子/目标/成交均为实际合约，桌面可生成后回测。83 项回归及 1080p/4K、真实数据链路通过；现有分红仅 16 条快照，20 日分位缺历史 D，未填零。交接和接续提示词已补齐；归档核验后清理重复验证/字节码，原数据保留。不依赖 Z 盘，DDB 自动更新后续制作；公司测试已授权、现场仍待执行，见[回测交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-11-02 回测桌面及性能完成：`dashboard/start_backtest.vbs` 独立启动。默认日频收盘风控，自动按输入精度逐报价风控，权益/持仓统一日结；日末指令次日首个共同有效价成交，分钟缺失时在真实日线 close 回退。按需行情、事件核算、分块风控及独立账户/分日读取多进程；共用资金统一结算。62 项回归、真实分钟线对账及 1080p/4K 离屏通过。本机合成稀疏核算 2.070→0.077 秒，密集 4 账户串行/4 进程 2.947→1.820 秒，不代表固定加速倍数。保留数据与成交表接口、手续费万三和总权益万一爆仓阈值；公司现场待验收，见[回测交接](dashboard/backtest/PROJECT_HANDOFF.md)。

- 2026-10-29接续75d9da0，批次 `2026-10-29-company-resilience-and-excel-reconciliation`：下午包只有3个JSON、缺Overview，现场年化/新关闭仍待验收。读取可选资料、单股坏时间和历史I/O错误按范围隔离；年化显示F/S/D/T和D来源，公式不改。两份Excel32行同输入复算一致、15合约D不同。诊断直接进入本轮目录，统一白名单打包按时间/HEAD/配置及同一运行核对，Complete/MissingReports不冒报。210项回归通过；[公司步骤](dashboard/APP_COMPANY_TEST.md)、[证据/待办](dashboard/PROJECT_HANDOFF.md)。

- 75d9da0：2026-10-29公司回传收尾，批次 `2026-10-29-company-feedback-safe-shutdown-and-evidence`，公司证据f345174：24个JSON与截图确认Y读取/导入、16档20日完整及12组ETF收盘NAV/价格；60日D缺556行、IF/IC/IM权重缺1/2/2、IOPV/申赎定义仍缺。App专用成分归档有界并行/批量登记，关闭进度与最终排空；名单/权重和快照质量诊断修正，盘中/收盘溢价标签明确。98项回归通过；1800标的本机合成归档8.884→2.489秒，不代替公司新关闭计时。默认[Runtime复测](dashboard/APP_COMPANY_TEST.md)只需新HEAD、开窗和关闭后Overview及安全JSON ZIP；[当前证据/待办](dashboard/PROJECT_HANDOFF.md)。

- 2026-10-29 日报侧栏整理为交易前查询与日报管理；统计独立为 `statistics_app` 桌面入口，原自动任务和数据位置保留。公司更新后分别通过各模块 `start.cmd` 打开，见 [日报交接](script_making/PROJECT_HANDOFF.md) 和 [统计交接](statistics_app/PROJECT_HANDOFF.md)。

- f345174：2026-10-29确认Y默认源、旧默认运行时迁移和调度重查，SourceDirectory/InputFile、B1窗口及来源审计，当前文档精简与七份唯一SHA归档。55项受影响测试通过（12.676秒）；后续公司真实回传结果以本页最新条目及看板交接为准。

| 看板已发布前序提交 | 内容 | 当时验证 |
|---|---|---|
| 69789a4 | 按需行情分析/TWAP/VWAP/图像/CSV，行业每日有界修复与ETF能力入口 | 272项；含原查询42项 |
| 1408292 | 20卡概览、同级详情、逐卡变化、统一状态、新图标/快捷方式 | 62项 |
| 67c2db6 | 逐日实际合约D、四档连续分位、非交易参考、公盘有界任务 | 229项 |

前序实现均已落地，旧“其余十项待实施”不再作为当前待办。历史测试数字不替代本轮测试或公司真实验收。原规格/说明见 [2026-10-29唯一归档](docs/archive/2026-10-29/README.md)。

- 10月28日日报人工簿记与背对候选：按同标的/所选内部交易台核对候选，多选汇总数量、日期和操作人员，保存人工双向关联及来源快照。186项合成回归、18项界面复验通过；日报常用列筛选/金额阈值/本人开仓/多值标的另有128项及30项界面复验。公司实际日报仍待使用时验证，见 [日报交接](script_making/PROJECT_HANDOFF.md)。
- `c356b65`：统一工作区分类与维护工具；本机旧验证产物压缩校验后移除，真实业务/配置/依赖保留，11项维护回归通过，见 [整理记录](docs/WORKSPACE_CLEANUP.md)。
- `638ee82`、`d2c7299`：公司历史报告的原因传播、安全Wind/ETF返回证据及收盘参考链；对应54/186项历史回归，不证明当前公司进程存活。
- `b778c88`：券源行业、库存市值范围及名称/代码组合筛选；129项券源回归通过。

## 公司更新

```powershell
Set-Location -LiteralPath 'D:/WORKSPACE/MAIN/SwhySc/DeltaOne/project/dashboard'
git pull --ff-only
```

关闭并通过原入口重开要更新的应用。看板当前测试见 [APP_COMPANY_TEST.md](dashboard/APP_COMPANY_TEST.md)，无需迁移目录或重装 Wind。Git 出错时保留现场，按 [Git 操作指南](Git操作指南.md) 检查。

## 未来新增项目如何一起同步

在本仓库内建立独立模块，先检查嵌套 Git。维护正式源码、README、AGENTS、PROJECT_HANDOFF、可提交模板和本机忽略规则，原材料、凭据与真实数据只留本机。仍在统一分支按明确清单验证、提交、推送；不新建模块开发分支。项目清单同步更新本页与[目录索引](docs/PROJECT_STRUCTURE.md)。

## 误切开发分支后的恢复

Git 分支影响整个检出，不只影响一个模块。先核对当前目录、分支及未提交工作，再按 [Git 操作指南](Git操作指南.md) 返回适合的统一工作区；不强制切换、reset、clean 或覆盖旧工作。历史工作区及其他 worktree 继续保留。

## 历史发布与验证

更早历史流水保存在[整理前发布归档](docs/archive/2026-10-27/COMPANY_SYNC_HISTORY.md)，近期看板原文见[七份说明归档](docs/archive/2026-10-29/README.md)。旧测试数字、旧分支和旧现场结论属于对应时期，不替代当前交接和公司新回传；精确源码历史以 Git 提交为准。
