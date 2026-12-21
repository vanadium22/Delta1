"""Reserve one non-overlapping ETF liquidity budget per trading window."""
from dataclasses import replace
from decimal import Decimal

import pandas as pd

from .execution import schedule
from .signals import ETF, TIMES


class Opportunities:
    def __init__(self, policy, bars, records):
        self.policy = policy
        self.records = records
        self.next_start = 0
        self.enabled = bool(policy.opportunity_minutes) and not policy.ignore_opportunity
        if self.enabled:
            self.volume = bars[f"volume_sum_{policy.volume_days}"].to_numpy()

    def busy(self, minute, instant):
        start = TIMES.index(minute) + int(not instant) if minute else 0
        return start < self.next_start

    def limit(self, decision, price):
        rows = decision.rows
        p = self.policy
        spot = next((r for r in rows if r[2] in ETF), None)
        if not spot or not self.enabled:
            return decision
        start = min(TIMES.index(r[5]) for r in rows)
        if start < self.next_start:
            return replace(decision, rows=(), reason="等待上一机会窗口结束")
        opening = any(r[3].endswith("开") for r in rows)
        stop = min(start+p.opportunity_minutes, TIMES.index(p.open_end)+1 if opening else len(TIMES))
        self.next_start = stop
        end = TIMES[stop-1]
        rate = p.forecast_rate if spot[7] == "TWAP" else spot[8]
        total = self.volume[start:stop].sum()
        missing = pd.isna(total) or stop > len(self.volume)
        cap = 0 if missing else int(Decimal(str(total))*Decimal(str(rate))/(100*p.volume_days))*100
        qty = spot[4]
        limited = self.slice(rows, qty, cap)
        if not limited:
            reason = "同期历史量不足" if missing else "窗口额度不足最小交易单位"
        elif any(r[5] > end for r in limited):
            limited = ()
            reason = "机会窗口不足以顺序换月"
        else:
            reason = decision.reason
            if qty > cap or any(r[6] > end for r in rows):
                reason = f"窗口限至 {end}，原计划（限额前）{reason}"
        admitted = sum(r[4] for r in limited if r[2] in ETF)
        self.records.append(dict(日期=spot[0], 开始=TIMES[start], 结束=end, 历史交易日=p.volume_days,
                                 同期均量份=total/p.volume_days, 参与率=rate, 上限份=cap,
                                 上限市值元=cap*price if pd.notna(price) else None,
                                 申请份=qty, 委托份=admitted, 交易组=spot[1] if limited else "", 处理=reason))
        return replace(decision, rows=tuple((*r[:6], min(r[6], end), *r[7:]) for r in limited),
                       reason=reason)

    @staticmethod
    def slice(rows, qty, cap):
        if qty <= cap:
            return rows
        if cap < 100:
            return ()
        # Opposite futures changes offset each other on a roll. Trim only
        # the net leg, starting with additions so closes have priority.
        delta = sum(r[4] if r[3].startswith("买") else -r[4] for r in rows if r[2] not in ETF)
        lots = abs(delta)
        keep = lots*cap//qty
        if lots and not keep:
            return ()
        shares = ((qty*keep+50*lots)//(100*lots))*100 if lots else cap
        if not shares:
            return ()
        remove = lots-keep
        result = []
        for r in reversed(rows):
            size = r[4]
            if r[2] in ETF:
                size = shares
            elif r[3].startswith("买") == (delta > 0):
                cut = min(remove, size)
                size -= cut
                remove -= cut
            if size:
                result.append((*r[:4], size, *r[5:]))
        return tuple(reversed(result))

    def schedule(self, frame, mapping, cfg):
        batches = schedule(frame, mapping, cfg)
        if self.next_start and frame.标的.isin(ETF).any():
            for batch in batches:
                for order in batch:
                    order.fast_end = min(order.fast_end, TIMES[self.next_start-1])
        return batches
