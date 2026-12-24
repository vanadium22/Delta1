# 复制到同目录并改 id 和名称。强度在阈值处为 0.5，贴水翻倍时为 1。
META = {"role":"signal","id":"starter","name":"模板 · 贴水阈值","description":"当月年化贴水达到阈值时建仓，收敛后平仓。","products":["IH","IF","IC","IM"],"version":"1.0","author":"Codex","warmup":0}
PARAMS = {
    "entry": {"name":"开仓年化 %","default":-8,"optimize":True,"type":"int","min":-40,"max":-1,"step":1},
    "exit": {"name":"平仓年化 %","default":-2,"optimize":True,"type":"int","min":-20,"max":10,"step":1},
}


class Strategy(BaseStrategy):
    def prepare(self, history):
        if self.p.entry >= self.p.exit:
            raise ValueError("开仓阈值应低于平仓阈值")

    def on_bar(self, ctx):
        code = next(iter(ctx.lots), ctx.codes[0])
        j = ctx.codes.index(code)
        if not ctx.valid[j]:
            return Hold("缺少有效报价")
        rate = ctx.annual[j]
        if rate >= self.p.exit:
            return Close(code, "年化贴水收敛")
        if rate <= self.p.entry and ctx.allowed[j]:
            return Open(code, "年化贴水达到阈值", min(1., rate / (2 * self.p.entry)))
        return Hold("未达阈值")
