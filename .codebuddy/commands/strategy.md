---
description: 只写贴水信号策略，复用交易策略，默认单次开发段检查
---

先读 [接口](../../minute_etf_basis/STRATEGY_API.md) 和 [模板](../../minute_etf_basis/strategies/signal/starter.py)。按用户指定范围工作。只卖 ETF 买股指期货。没有明确要求时不优化、不启动多轮任务、不接交易、不联网、不上传。

1. 已有策略直接调用。写新策略时只在 minute_etf_basis/strategies/signal/ 复制模板为独立英文版本文件，修改唯一 id、名称、假设、作者和版本。META.role 为 signal，预热最多 90 日。PARAMS 只写信号条件。使用 ctx.codes、ctx.valid、ctx.allowed、ctx.lots 和当时可得数据。禁止前视、外部读写、网络、命令和修改引擎。
2. on_bar(self,ctx) 返回 Open(code,原因,强度)、Reduce(code,原因)、Close(code,原因) 或 Hold(原因)。强度大于 0 且不超过 1，二元信号省略强度。持续 Open 才能分批加仓。Hold 不撤余。不要返回 Target 或自行记成交。
3. 默认 fixed。持续信号分批选 batch，强度分档选 tiers，核心增强选 core，连续跟踪选 dynamic。优先复用，用户明确需要新下单规则时才转 /trading。不要擅自遍历择优。
4. 在公司仓库根审阅源码后执行下列检查，按实际文件、品种和环境替换。只写代码时止于检查。用户需要测试时再运行第二行一次。

```powershell
.\minute_etf_basis\workbuddy_strategy.cmd my_signal_v1.py IC 窗口日内 --trading batch --check
.\minute_etf_basis\workbuddy_strategy.cmd my_signal_v1.py IC 窗口日内 --trading batch
```

5. 只看本次命令的开发段输出。绝不读取人工回测、studio_v1/packages、人工成果 ZIP 和离线报告、全历史、验证集、留出集或其他任务反馈。报告两份源码、参数、实际样本、环境、成交及快照编号。失败或零成交照实报告，不据此自动改参。
