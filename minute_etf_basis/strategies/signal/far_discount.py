# 固定规则对照，沿用统一的 90 日预热起点，强度为 1。
META = {'id': 'far_discount', 'name': '远月贴水持有', 'description': '远季有贴水时持续持有，升水退出，新远季挂牌后换月。', 'version': '1', 'author': 'Codex', 'products': ['IH', 'IF', 'IC', 'IM'], 'role': 'signal', 'warmup': 90}
PARAMS = {}


class Strategy(BaseStrategy):
    def on_bar(self, ctx):
        j = 3
        if not ctx.valid[j]:
            return Hold("远季缺价")
        if ctx.allowed[j] and ctx.points[j] < 0:
            return Open(ctx.codes[j], "远季仍有贴水")
        if ctx.lots:
            return Close(next(iter(ctx.lots)), "远季无贴水或临期")
        return Hold("等待远季贴水")
