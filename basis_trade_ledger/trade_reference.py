"""Time-matched reference prices for the index hedge and trade journal."""
from datetime import datetime, time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from .model import SHANGHAI, borrow_etf_code


PAIR_SECONDS = 3
DISCOUNT_TOLERANCE = Decimal('0.000005')
WIND_RATIO_STEP = Decimal('0.0001')
CLOSE_START = time(15)
CLOSE_END = time(15, 1)


def quote_time(value):
    if not isinstance(value, str) or len(value) < 16 or value[10] not in ' T':
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return stamp.astimezone(SHANGHAI) if stamp.tzinfo else stamp.replace(tzinfo=SHANGHAI)


def distance(first, second):
    first, second = quote_time(first), quote_time(second)
    return abs((first - second).total_seconds()) if first and second else float('inf')


def basis_symbols(config):
    return borrow_etf_code(config['etf']), config['index'], config['futures']


def basis_priority(sample):
    day = sample['time'][:10]
    daily_marks = sum(sample.get(key) == day for key in ('index_time', 'futures_time'))
    return day, daily_marks, sample['time']


def closing_tick(stamp, day):
    value = quote_time(stamp)
    return bool(value and value.date().isoformat() == day and CLOSE_START <= value.time() <= CLOSE_END)


def strategy_basis_snapshot(config, index, futures, discount, *, day=None):
    if not (index and futures and discount):
        return None
    expected = basis_symbols(config)
    if (discount.get('code'), index.get('code'), futures.get('code')) != expected:
        return None
    if any(mark.get('date_status') == 'receipt_date_inferred_unverified' for mark in (index, futures)):
        return None
    stamp = quote_time(discount.get('time'))
    if not stamp:
        return None
    if day:
        if not closing_tick(discount['time'], day) or any(
                mark.get('time') != day and not closing_tick(mark.get('time'), day) for mark in (index, futures)):
            return None
    elif any(distance(first.get('time'), second.get('time')) > PAIR_SECONDS
             for first, second in ((index, futures), (index, discount), (futures, discount))):
        return None
    spot, future, ratio = (decimal_value(value) for value in (index.get('price'), futures.get('price'), discount.get('ratio')))
    if not (spot and spot > 0 and future and future > 0 and ratio is not None):
        return None
    actual = spot - future
    return dict(time=stamp.isoformat(), kind='close' if day else 'live',
                live=not day and index.get('kind') == futures.get('kind') == 'live',
                index_basis=str(actual), corrected_basis=str(spot * (1 + ratio) - future), ratio=str(ratio),
                index_source=index.get('source') or '', index_time=index['time'],
                futures_source=futures.get('source') or '', futures_time=futures['time'])


def closing_strategy_basis(config, closes, reference, discounts, day):
    _, index_code, future_code = basis_symbols(config)

    def close_for(leg, symbol):
        stored = closes.get(symbol)
        if stored and stored.get('time') == day:
            return stored
        mark = reference.get(leg)
        return mark if mark and mark.get('kind') != 'manual' and closing_tick(mark.get('time'), day) else None

    index, future = close_for('index', index_code), close_for('futures', future_code)
    for discount in reversed(discounts):
        if snapshot := strategy_basis_snapshot(config, index, future, discount, day=day):
            return snapshot
    return None


def decimal_value(value):
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() and abs(parsed) <= 10**12 else None


def wind_discount(sample):
    """Accept the field only when its sign and scale agree with the paired IOPV."""
    if not isinstance(sample, dict):
        return None
    price, nav, raw = (decimal_value(sample.get(key)) for key in ('price', 'iopv', 'raw'))
    if not (price and price > 0 and nav and nav > 0 and raw is not None and quote_time(sample.get('time'))):
        return None
    measured = (price - nav) / nav
    matches = [(unit, sign) for unit, scaled in (('ratio', raw), ('percent', raw / 100)) for sign in (1, -1)
               if abs(sign * scaled - measured) <= DISCOUNT_TOLERANCE]
    rounded_ratio = False
    if not matches and raw and abs(abs(raw) - abs(measured)) <= WIND_RATIO_STEP / 2:
        rounded = measured.quantize(WIND_RATIO_STEP, rounding=ROUND_HALF_UP)
        if abs(raw) == abs(rounded):
            matches.append(('ratio', 1 if raw == rounded else -1))
            rounded_ratio = True
    if len(matches) != 1 and not (matches and raw == measured == 0):
        return None
    unit, sign = matches[0] if len(matches) == 1 else ('zero', 0)
    return dict(code=str(sample.get('code') or ''), time=sample['time'], price=str(price), iopv=str(nav), raw=str(raw),
                unit=unit, sign=sign, ratio=str(measured), rounded_ratio=rounded_ratio, source='Wind WSQ · IOPV 核对')


def clean_snapshot(snapshot, at, *, etf_code=None):
    if not isinstance(snapshot, dict) or not quote_time(at):
        return {}
    result = {}
    for leg in ('index', 'etf'):
        mark = snapshot.get(leg)
        if not isinstance(mark, dict) or distance(mark.get('time'), at) > PAIR_SECONDS:
            continue
        price = decimal_value(mark.get('price'))
        if leg == 'etf' and etf_code and borrow_etf_code(mark.get('code')) != borrow_etf_code(etf_code):
            continue
        if price and price > 0 and mark.get('code'):
            result[leg] = dict(code=str(mark['code']), price=str(price), time=mark['time'],
                               source=str(mark.get('source') or '')[:120])
    discount = wind_discount(snapshot.get('discount'))
    if (discount and discount['code'] and distance(discount['time'], at) <= PAIR_SECONDS
            and (not etf_code or discount['code'] == borrow_etf_code(etf_code))):
        result['discount'] = discount
    return result


def capture_snapshot(config, history, discounts, at):
    def observed(mark):
        return mark and (mark.get('kind') != 'manual' or mark.get('explicit_time')) and (
            mark.get('date_status') != 'receipt_date_inferred_unverified')

    def closest(marks):
        match = min(marks, key=lambda mark: distance(mark.get('time'), at), default=None)
        return match if match and distance(match.get('time'), at) <= PAIR_SECONDS else None

    index = closest(quotes['index'] for quotes in history
                    if observed(quotes.get('index')) and quotes['index'].get('code') == config['index'])
    etf_code = borrow_etf_code(config['etf'])
    etfs = [quotes['etf'] for quotes in history
            if observed(quotes.get('etf')) and borrow_etf_code(quotes['etf'].get('code')) == etf_code]
    if index:
        etfs = [mark for mark in etfs if distance(mark['time'], index['time']) <= PAIR_SECONDS]
    etf = closest(etfs)
    discount = closest(mark for mark in discounts if mark['code'] == etf_code and
                       (not index or distance(mark['time'], index['time']) <= PAIR_SECONDS))
    if not etf and discount:
        etf = dict(discount, source='Wind WSQ · ETF 现价')
    return clean_snapshot(dict(index=index, etf=etf, discount=discount), at)


def trade_values(snapshot, fill_price, futures_price, etf_change, futures_change, etf_net, futures_net, multiplier):
    index, etf = snapshot.get('index'), snapshot.get('etf')
    index_price = Decimal(index['price']) if index else None
    etf_price = Decimal(etf['price']) if etf else None
    discount = snapshot.get('discount')
    coherent = index and etf and distance(index['time'], etf['time']) <= PAIR_SECONDS

    def exposure(shares, lots):
        if (shares and etf_price is None) or (lots and index_price is None) or (shares and lots and not coherent):
            return None
        return (shares * etf_price if shares else Decimal(0)) + (lots * index_price * multiplier if lots else Decimal(0))

    actual = index_price - futures_price if index_price is not None and futures_price else None
    corrected = None
    if actual is not None and fill_price and discount and distance(index['time'], discount['time']) <= PAIR_SECONDS:
        corrected = index_price * fill_price / Decimal(discount['iopv']) - futures_price
    return dict(index_basis=actual, corrected_basis=corrected, added_exposure=exposure(etf_change, futures_change),
                group_exposure=exposure(etf_net, futures_net))
