# Delta1 公司统一开发约定

## 工作记录与交接

- 本仓库各模块的主 agent 和子 agent 都按此写法。独立任务由执行者落账。分工时各子 agent 交回三项短句，由主 agent 按子项目合并。接手先看最近的本项目记录，需要细节再看模块交接。
- 任务结束或中途交接时，更新仓库根[工作进度](工作进度.md)的 D1 组。按日期倒序，同日同一子项目只占一行。三栏各用短句。已完成写动作，目前结果写产物或实测，待验证写下一步和地点。无单列事项填「—」。
- 在 swhy 开发时，与 `swhy/工作进度.md` 的 D1 组同步可共享记录，续写前合并两边已有进展。公司独立检出时只维护本仓库的 D1 记录。真实业务数据、凭据及本机验证材料留在本地。
- 行为或操作入口变更时，同步更新模块已有的 `PROJECT_HANDOFF.md`。发布时一并提交仓库根进度，核验远端包含本次记录。

## 工作区与发布

- 公司 Git 根：`D:/WORKSPACE/MAIN/SwhySc/DeltaOne/project/dashboard`；一次 `git pull --ff-only` 更新整个仓库，再正常重开相应应用。
- 当前统一工作区：`P:/project/swhy/Delta1/company-apps-worktree`。每轮核验 `git rev-parse --show-toplevel`、分支、worktree、status、diff及远端；已有修改先审查，保留其他工作。
- 用户持续授权本次必要实施、测试及向 `https://github.com/vanadium22/Delta1.git` 的统一分支提交推送。按精确文件清单暂存，更新交接、APP_RELEASE及COMPANY_SYNC，核验远端后报告提交号。本地验证与公司验收分开。
- 优先复用适合的当前检出。旧主目录及其他worktree可能有未提交工作，不为统一分支而强制切换或覆盖它们。不使用reset/clean、全量stage、强推，不建立各模块新开发分支。
- 远端有新提交先检查分歧，保留双方工作；不在脏工作区盲目rebase或覆盖。

## 数据与模块保护

禁止使用 `Z:` 盘个人数据，包括等效 UNC、目录联接、历史路径和缓存副本。数据来源限于用户明确提供的材料、授权的公司数据源和公开数据。

正式源码、说明和无真实数据的模板可提交。原行情、分红、SQLite/Parquet、Excel、缓存、导出、材料、配置、凭据、诊断报告与运行依赖保留原位，不混入发布。验证输出放忽略的 `local_artifacts/validation/<任务日期>/`。

四份既有未跟踪文件不修改、不提交：`dashboard/INDICATOR_REDESIGN_ANALYSIS.md`、`dashboard/NEXT_INDICATOR_REDESIGN_PROMPT.md`、`dashboard/NEXT_PRESENTATION_APP_PROMPT.md`、`dashboard/NEXT_UI_SIMPLIFICATION_PROMPT.md`。其他模块、旧工作区、Excel和实际用户进程按各自边界保留。

新项目在本仓库下按独立模块接入：先检查嵌套Git，建立README、AGENTS、PROJECT_HANDOFF及本机忽略规则，划清源码/模板与真实材料，更新COMPANY_SYNC项目索引；不另外clone或创建模块开发分支。

## 看板当前要求

换月、分红、临期过滤及各版验证经过见[看板交接](dashboard/PROJECT_HANDOFF.md)。保留冻结 Excel 及 APP_RELEASE.backtest 原块。已有 DDB 任务不暂停，写入者正常排空，不强杀进程或删除锁。

以 [dashboard/AGENTS](dashboard/AGENTS.md)、[市场口径](dashboard/APP_MARKET_OVERVIEW.md) 和 [公司测试](dashboard/APP_COMPANY_TEST.md) 为准：逐日实际合约D、四档连续20/60分位、简单去分红年化、20卡和非交易参考保留；研究32项/A02暂停且保留。默认Overview离线、实时VPN手动、写入者安全排空。

分红公盘默认源为 `\\192.168.91.230\FTPServer\jrcx\for_jrcx\OTC-Quant\pybct\TZQ\日终基差结果\2026`，由既有公司Y映射根推导；公司需实际核验直接UNC访问。旧内置Y及旧UNC仅在运行时解释成新默认，不改原配置；自定义路径和显式空白保留。业务日期以Sheet1!B1为准，不重映射盘符。

## 文档与历史

当前固定入口保留，文档只写当前口径和待办。七份旧说明已按SHA归档一次，见 [归档索引](docs/archive/2026-10-29/README.md) 与MANIFEST；不要重复复制或将归档AGENTS当当前指令。历史“仅分析”“固定分红情景”“不得真实测试”等冲突段落不覆盖用户最新授权。其他模块长期口径仍读其自身AGENTS/交接。
