"""Shared order safeguards for the five sell-ETF / buy-futures policies."""
from dataclasses import replace
from math import isfinite
from .pairs import BaseStrategy, Hold, Target, Trigger


class Execution(BaseStrategy):
    def constrain(self, policy):
        # Successive lots can have different ETF equivalents. Bound cumulative
        # shares at planning time as well as the requested futures exposure.
        floor = max(policy.min_ratio, round(1 - self.p.cap, 8))
        limit = policy.long_limit
        if limit is not None:
            limit = min(limit, 1 - floor)
        return replace(policy, min_ratio=floor, long_limit=limit)

    def prepare(self, history):
        self.trim = Trigger()
        if getattr(self.p, "base", 0) > self.p.cap:
            raise ValueError("核心仓不能超过上限")

    def decide(self, ctx, signal, size):
        action = getattr(signal, "action", "")
        trim = self.trim.accept(ctx, signal if action == "减仓" else None, "首次")
        actual = ctx.position_ratio
        if action == "平仓":
            return Target(signal.contract, 0, "撤余并清仓")
        if ctx.task.unfinished and ctx.task.target.position == 0:
            return Hold("等待清仓")
        if trim:
            return Target(signal.contract, min(actual * .5, self.p.cap), "实仓减半")
        if action != "开仓":
            return Hold("延续原任务")
        if not isfinite(signal.strength) or not 0 < signal.strength <= 1:
            raise ValueError("Open 强度须在 (0, 1]，清仓请用 Close")
        if ctx.orders.active or ctx.task.unfinished:
            return Hold("等待原目标完成")
        p = self.p
        different = any(code != signal.contract for code in ctx.lots)
        target = round(min(p.cap, size(ctx, signal)), 8)
        if not different and actual and ctx.minutes_since_last_fill < getattr(p, "interval", 0):
            return Hold("成交后冷却")
        if not different and actual and abs(target - actual) + 1e-10 < getattr(p, "minimum", 0):
            return Hold("变化未达调仓门槛")
        return Target(signal.contract, target, "换月" if different else "按目标仓位执行")
