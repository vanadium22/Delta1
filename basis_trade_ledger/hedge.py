from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from .model import DIRECTIONS, ZERO, number


HEDGE_METHODS = {
    'futures': '按期货手数',
    'etf': '按 ETF 份额',
    'adjust_etf': '按当前持仓 · 调整 ETF',
    'adjust_futures': '按当前持仓 · 调整期货',
}


@dataclass(frozen=True)
class HedgeSize:
    etf: Decimal
    futures: Decimal
    raw_etf: Decimal
    raw_futures: Decimal
    etf_notional: Decimal
    futures_notional: Decimal
    residual: Decimal
    standard_etf: Decimal | None
    existing_residual: Decimal


def projected_borrow(order, current_etf, used, limit):
    before = max(ZERO, -current_etf)
    after = max(ZERO, -(current_etf + order))
    change = after - before
    projected = used + change
    return dict(change=change, used=projected,
                available=None if limit is None else max(ZERO, limit - projected),
                excess=None if limit is None else max(ZERO, projected - limit))


def _nearest(quantity, unit):
    return (quantity / unit).to_integral_value(rounding=ROUND_HALF_UP) * unit


def hedge_size(method, *, etf_price, basis_price, multiplier, quantity=None, direction='买基差',
               etf_step=100, current_etf=ZERO, current_futures=ZERO, offset_existing=False):
    cash_unit = number(etf_price, 'ETF 价格')
    basis = number(basis_price, '跟踪指数点位')
    factor = number(multiplier, '合约乘数', integer=True)
    if not (cash_unit and basis and factor):
        raise ValueError('待补齐 ETF 价格、跟踪指数点位和合约乘数')
    futures_unit = basis * factor
    existing_etf = existing_futures = ZERO
    standard_etf = None
    if method in ('futures', 'etf'):
        if direction not in ('买基差', '卖基差'):
            raise ValueError('请选择买基差或卖基差')
        anchor = number(quantity, '期货手数' if method == 'futures' else 'ETF 份额', integer=True)
        if anchor is None:
            raise ValueError('填写计划手数或份额后即可换算')
        etf_side, futures_side = DIRECTIONS[direction]
        if method == 'futures':
            standard_etf, raw_futures = anchor * etf_side * futures_unit / cash_unit, anchor * futures_side
            if offset_existing:
                existing_etf, existing_futures = Decimal(current_etf), Decimal(current_futures)
            raw_etf = standard_etf - (existing_etf * cash_unit + existing_futures * futures_unit) / cash_unit
        else:
            raw_etf, raw_futures = anchor * etf_side, anchor * futures_side * cash_unit / futures_unit
    elif method in ('adjust_etf', 'adjust_futures'):
        existing_etf, existing_futures = Decimal(current_etf), Decimal(current_futures)
        if method == 'adjust_etf':
            raw_etf = -existing_futures * futures_unit / cash_unit - existing_etf
            raw_futures = ZERO
        else:
            raw_etf = ZERO
            raw_futures = -existing_etf * cash_unit / futures_unit - existing_futures
    else:
        raise ValueError('请选择对冲换算方式')

    etf, futures = raw_etf, raw_futures
    if method in ('futures', 'adjust_etf'):
        step = number(etf_step, 'ETF 份额步长', integer=True)
        if step is None:
            raise ValueError('请填写 ETF 份额步长')
        etf = _nearest(raw_etf, step)
    if method in ('etf', 'adjust_futures'):
        futures = _nearest(raw_futures, Decimal(1))
    existing_residual = existing_etf * cash_unit + existing_futures * futures_unit
    residual = existing_residual + etf * cash_unit + futures * futures_unit
    return HedgeSize(etf, futures, raw_etf, raw_futures, abs(etf) * cash_unit, abs(futures) * futures_unit,
                     residual, standard_etf, existing_residual)
