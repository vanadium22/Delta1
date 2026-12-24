# 固定规则对照，沿用统一的 90 日预热起点，强度为 1。
META = {'id': 'annual_pick', 'name': '年化优先持有', 'description': '空仓时选剩余至少 15 个自然日的最深年化贴水，持有至收敛或禁开。', 'version': '1', 'author': 'Codex', 'products': ['IH', 'IF', 'IC', 'IM'], 'role': 'signal', 'warmup': 90}
PARAMS = {}


class Strategy(BaseStrategy):
    def on_bar(self, ctx):
        if ctx.lots:
            code = max(ctx.lots, key=ctx.lots.get)
            j = ctx.codes.index(code)
            if not ctx.valid[j]:
                return Hold("持仓缺价")
            if not ctx.allowed[j] or ctx.points[j] >= 0:
                return Close(code, "贴水消失或临期")
            return Open(code, "继续持有等待收敛")
        candidates = [j for j in range(4) if ctx.allowed[j] and ctx.valid[j]
                      and ctx.tenor[j] >= 15 and ctx.annual[j] < 0]
        if not candidates:
            return Hold("没有期限合适的贴水合约")
        j = min(candidates, key=lambda k: ctx.annual[k])
        return Open(ctx.codes[j], "年化贴水最深")
