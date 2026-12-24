"""Offline simulation of explicit instructions. No connection or broker operations."""
from collections import defaultdict, deque
from datetime import date
from math import expm1, isfinite, log1p
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pandas as pd

from .app_settings import output_directory
from .basis import PRODUCTS
from . import dividends
from .execution import MULTIPLIER, Settings, execute, schedule
from .research import read_minutes, validate_day
from .sample import contract_map
from .signals import ETF, TIMES, replay_inputs

FILL_COLUMNS = ("日期 分钟 交易组 组键 实际标的 方向 数量 收盘价 成交价 成交额 手续费 印花税 "
                "滑点成本 平今手数 平昨手数 已实现毛损益 执行").split()


class Book:
    def __init__(self, cfg, cash_events=dividends):
        self.cash_events = cash_events
        self.cfg = cfg
        self.lots = defaultdict(deque)
        self.distributions = []
        self.fills, self.positions, self.daily, self.cycles = [], [], [], []
        self.cash = [0., 0.]
        self.marked = [0., 0.]
        self.last_gross = 0.
        self.fees = self.slippage = self.tax = 0.
        self.cycle_start = None

    def available(self, order):
        return sum(lot[1] for lot in self.lots[order.code, -order.sign])

    def fill(self, order, t, close, qty):
        code, sign, day = order.code, order.sign, order.day
        cfg = self.cfg
        spot = code in ETF
        mult = 1 if spot else MULTIPLIER[code[:2]]
        price = close * (1 + sign * cfg.slippage(spot, order.algo, t > order.end))
        value = price * qty * mult
        slip = abs(price-close) * qty * mult
        tax = value * (cfg.etf_tax if spot else cfg.future_tax) if sign < 0 else 0.
        remaining, today, realized = qty, 0, 0.
        if spot or order.side.endswith("平"):
            queue = self.lots[code, -sign]
            while remaining and queue:
                opened, amount, cost = queue[0]
                part = min(remaining, amount)
                realized += (cost-price) * sign * part * mult
                today += part if opened == day else 0
                remaining -= part
                queue[0][1] -= part
                if not queue[0][1]:
                    queue.popleft()
        if self.cycle_start is None:
            self.cycle_start = (day, t, sum(self.cash)-self.fees-self.tax)
        if remaining:
            self.lots[code, sign].append([day, remaining, price])
        prior = qty-remaining-today
        fee = value * cfg.etf_fee if spot else price * mult * (
            remaining*cfg.open_fee + today*cfg.today_fee + prior*cfg.close_fee)
        self.cash[int(spot)] -= sign * value
        self.fees += fee
        self.tax += tax
        self.slippage += slip
        self.fills.append({"日期": day, "分钟": t, "交易组": order.group, "组键": order.key,
                           "实际标的": code, "方向": order.side, "数量": qty, "收盘价": close,
                           "成交价": price, "成交额": value, "手续费": fee, "印花税": tax,
                           "滑点成本": slip, "平今手数": 0 if spot else today,
                           "平昨手数": 0 if spot else prior, "已实现毛损益": realized,
                           "执行": "快速补单" if t > order.end else order.algo})

    def capture_peak(self, bars):
        # Record temporary exposure even for an intraminute round trip.
        total = 0.
        for (code, _), lots in self.lots.items():
            if lots:
                price = bars.get(code, (None,))[0]
                if pd.isna(price):
                    return  # mark() will flag unpriced positions at minute end.
                total += price * MULTIPLIER.get(code[:2], 1) * sum(lot[1] for lot in lots)
        self.peak = max(self.peak, total)

    def mark(self, day, t, bars):
        gross = exposure = 0.
        marked = self.cash.copy()
        for (code, sign), lots in self.lots.items():
            if not lots:
                continue
            close = bars.get(code, (None,))[0]
            if pd.isna(close) or not 0 < close < float("inf"):
                raise ValueError(f"{day} {t} 持仓 {code} 缺报价，无法估值，请补数或提前换月")
            qty = sum(item[1] for item in lots)
            mult = 1 if code in ETF else MULTIPLIER[code[:2]]
            value = close * qty * mult * sign
            gross += abs(value)
            exposure += value
            marked[int(code in ETF)] += value
            if t == "15:00":
                cost = sum(n*p for _, n, p in lots)/qty
                self.positions.append({"日期": day, "实际标的": code, "持仓": sign*qty, "成本": cost,
                                       "收盘价": close, "名义市值": value, "浮动损益": (close-cost)*sign*qty*mult})
        if not gross and self.cycle_start:
            start, minute, base = self.cycle_start
            self.cycles.append({"开仓日": start, "开始": minute, "平仓日": day, "结束": t,
                                "净损益": sum(marked)-self.fees-self.tax-base})
            self.cycle_start = None
        return gross, exposure, marked

    def net(self, code):
        return sum(sign * sum(lot[1] for lot in lots)
                   for (symbol, sign), lots in self.lots.items() if symbol == code)

    def session(self, day, stream, batches, after_minute=None):
        fees, tax, slip = self.fees, self.tax, self.slippage
        dividend = 0.
        for ex, record, code, rate in self.cash_events.DISTRIBUTIONS:
            if day != ex or not self.daily or code not in stream[TIMES[0]]:
                continue
            if self.daily[-1]["日期"] != record:
                raise ValueError(f"{code} 分红登记日 {record} 缺少收盘持仓")
            shares = self.net(code)
            amount = shares*rate
            self.distributions.append(dict(登记日=record, 除息日=day, ETF=code, 登记日偏离份数=shares,
                                           每份分红=rate, 分红损益=amount))
            dividend += amount
        self.cash[1] += dividend
        self.peak = self.last_gross
        for t in TIMES:
            bars = stream[t]
            used = defaultdict(int)
            execute(batches, self, t, bars, self.cfg, used)
            if after_minute and self.cfg.instant:
                # Only newly submitted orders can consume the remaining minute volume.
                prior = len(batches)
                after_minute(t)
                execute(batches[prior:], self, t, bars, self.cfg, used)
            gross, exposure, marked = self.mark(day, t, bars)
            self.peak = max(self.peak, gross)
            if after_minute and not self.cfg.instant:
                after_minute(t)
        peak = self.peak
        future, etf = [v-old for v, old in zip(marked, self.marked)]
        self.marked, self.last_gross = marked, gross
        net = future+etf-(self.fees-fees)-(self.tax-tax)
        self.daily.append({"日期": day, "期货损益": future, "ETF损益": etf, "ETF价差损益": etf-dividend, "分红损益": dividend, "手续费": self.fees-fees,
                           "印花税": self.tax-tax, "滑点成本": self.slippage-slip, "净损益": net,
                           "收盘敞口": exposure, "最大占用": peak, "额度本金": self.cfg.quota,
                           "实际收益率": net/peak if peak else 0., "额度收益率": net/self.cfg.quota})


def market_days(root, products, first, last):
    previous = None
    for month in pd.period_range(first, last, freq="M"):
        start = max(first, str(month.start_time.date()))
        end = min(last, str(month.end_time.date()))
        for day, prior, mapping, stream in month_bars(root, products, start, end):
            if previous and prior != previous:
                raise ValueError(f"{previous} 至 {day} 交易日链不连续，请补齐历史")
            yield day, mapping, stream
            previous = day


def month_bars(root, products, first, last):
    frames = {}
    for product in products:
        frame = read_minutes(root, product, first, last)
        frames[product] = {d: f for d, f in frame.groupby("trade_date")}
    days = sorted(set().union(*(set(v) for v in frames.values())))
    for day in days:
        mapping = {}
        priors = set()
        stream = {t: {} for t in TIMES}
        for product, sessions in frames.items():
            if day not in sessions:
                raise ValueError(f"{product} 缺少 {day} 分区")
            frame = sessions[day]
            priors.update(frame.anchor_date)
            if not frame["product"].eq(product).all():
                raise ValueError(f"{day} {product} 分区品种不符")
            rows = contract_map(frame)
            # Validate the current product without requiring the other three.
            chain = [(r.contract, date.fromisoformat(r.expiry)) for r in rows.itertuples()]
            if len(chain) != 4 or len(set(frame.contract)) != 4:
                raise ValueError(f"{day} {product} 合约映射不完整")
            validate_day(frame, date.fromisoformat(day), {product: chain})
            for col in ("etf_close", "etf_volume_shares"):
                if frame.groupby("minute_end")[col].nunique(dropna=False).gt(1).any():
                    raise ValueError(f"{day} {product} 各档 ETF 行情冲突")
            etf = PRODUCTS[product][1][:6]
            for series, rows in frame.groupby("series"):
                if rows.contract.nunique() != 1 or len(rows) != 240:
                    raise ValueError(f"{day} {series} 映射冲突")
                actual = rows.contract.iloc[0].removesuffix(".CFE")
                mapping[series] = actual
                for t, row in zip(TIMES, rows.sort_values("minute_end").itertuples()):
                    stream[t][actual] = row.future_close, row.future_volume
                    if series.endswith("00"):
                        stream[t][etf] = row.etf_close, row.etf_volume_shares
        if len(priors) != 1:
            raise ValueError(f"{day} 前一交易日不一致")
        yield day, priors.pop(), mapping, stream


def run_backtest(source, root, settings=None, *, through=None, progress=None):
    cfg = settings or Settings()
    signals = replay_inputs(source)
    cancellations = defaultdict(list)
    if "撤单分钟" in signals:
        for row in signals.itertuples():
            if row.撤单分钟:
                cancellations[row.日期, row.撤单分钟].append((row.交易组, row.标的))
        signals = signals.drop(columns="撤单分钟")
    products = sorted({ETF.get(c, c[:2]) for c in signals.标的})
    instructions = dict(tuple(signals.groupby("日期")))
    first = signals.日期.iloc[0]
    last = date.fromisoformat(str(through)).isoformat() if through else signals.日期.iloc[-1]
    if last < signals.日期.iloc[-1]:
        raise ValueError("估值结束日早于末条指令")
    if through and last != signals.日期.iloc[-1]:
        from .sessions import resolve
        start = signals.日期.iloc[-1]
        _, last = resolve(read_minutes(root, products[0], start, last, "00"), start, last, products[0])
    book, orders = Book(cfg), []
    for day, mapping, stream in market_days(root, products, first, last):
        if progress:
            progress(day)
        batches = schedule(instructions.pop(day, signals.iloc[:0]), mapping, cfg)
        lookup = {(o.group, o.requested): o for batch in batches for o in batch}

        def cancel(t):
            for key in cancellations.get((day, t), ()):
                order = lookup[key]
                if order.filled < order.size:
                    order.cancelled_at, order.reason = t, "信号变化撤单"

        book.session(day, stream, batches, cancel if cancellations and not cfg.guaranteed else None)
        orders.extend(o.record() for group in batches for o in group)
    if instructions:
        raise ValueError("以下指令日缺行情 " + ", ".join(instructions))
    if book.daily[-1]["日期"] != last:
        raise ValueError("估值结束日缺行情，请指定已下载交易日")
    out = results(book, orders, signals)
    if len(products)==1:
        from .benchmark import attach
        return attach(root,products[0],out)
    out["绩效"]["基准说明"] = "混合品种无单一贴水基准"
    return out


def annualized(total, days):
    """Compound over all observed trading days, including flat and idle days."""
    if not days or days < 1 or total is None or not isfinite(total) or total <= -1:
        return None
    try:
        return expm1(log1p(total) * 252 / days)
    except OverflowError:
        return None


def results(book, orders, signals):
    cfg = book.cfg
    daily = pd.DataFrame(book.daily)
    stats = {"净损益": daily.净损益.sum(), "手续费": book.fees, "印花税": book.tax,
             "滑点成本": book.slippage, "已平周期": len(book.cycles),
             "周期胜率": (sum(c["净损益"] > 0 for c in book.cycles)/len(book.cycles)
                          if book.cycles else None)}
    stats["交易日"] = len(daily)
    stats["分红损益"] = daily.分红损益.sum()
    cash = book.cash_events
    stats["分红版本"] = cash.VERSION
    stats["分红覆盖"] = (cash.STATUS if not cash.DISTRIBUTIONS else
                       "已覆盖" if cash.FIRST <= daily.日期.iloc[0] <= daily.日期.iloc[-1] <= cash.LAST
                       else f"仅覆盖 {cash.FIRST} 至 {cash.LAST}，区间外须补核")
    for prefix in ("额度", "实际"):
        nav = daily[prefix+"净值"] = (1+daily[prefix+"收益率"]).cumprod()
        drawdown = daily[prefix+"回撤"] = 1-nav/nav.cummax().clip(lower=1)
        stats[prefix+"年化收益率"] = annualized(nav.iloc[-1]-1, len(daily)) if nav.min() > 0 else None
        stats[prefix+"累计收益率"] = nav.iloc[-1]-1
        stats[prefix+"最大回撤"] = drawdown.max()
    order_table = pd.DataFrame(orders, columns=(
        "日期 交易组 组键 标的 实际标的 方向 数量 开始 结束 预计分钟 首笔成交 末笔成交 成交分钟数 成交 撤销 末次限制 算法 参与率 快速成交 成交率 状态 撤单分钟"
    ).split())
    stats["撤余订单数"] = int(order_table.撤销.gt(0).sum())
    distribution = pd.DataFrame(book.distributions, columns="登记日 除息日 ETF 登记日偏离份数 每份分红 分红损益".split())
    return {"绩效": pd.DataFrame([stats]), "每日": daily, "订单": order_table, "分红": distribution,
            "成交": pd.DataFrame(book.fills, columns=FILL_COLUMNS),
            "持仓": pd.DataFrame(book.positions, columns="日期 实际标的 持仓 成本 收盘价 名义市值 浮动损益".split()),
            "周期": pd.DataFrame(book.cycles, columns="开仓日 开始 平仓日 结束 净损益".split()), "指令": signals, "参数": pd.DataFrame([vars(cfg)])}


def export_results(result, root):
    parent = output_directory(root) / "backtests"
    output_directory(parent)
    parent.mkdir(parents=True, exist_ok=True)
    target = parent / (pd.Timestamp.now().strftime("%Y%m%d_%H%M%S_")+uuid4().hex[:8])
    with TemporaryDirectory(dir=parent) as temp:
        folder = Path(temp)/"result"
        folder.mkdir()
        for key, frame in result.items():
            if key == "指令" and not frame.empty:
                from .signals import write_signals
                write_signals(frame, folder/"指令.csv")
                orders = result["订单"]
                if orders.撤单分钟.ne("").any():
                    keys = ["日期", "交易组", "标的"]
                    replay = frame.merge(orders[keys+["撤单分钟"]], on=keys, how="left", validate="1:1")
                    replay.to_csv(folder/"撤单回放.csv", index=False, encoding="utf-8-sig")
                continue
            frame.to_csv(folder/(key+".csv"), index=False, encoding="utf-8-sig")
        folder.rename(target)
    return target
