"""Bounded, read-only requests using the configured Wind terminal."""
from contextlib import redirect_stdout
from datetime import date, datetime, time
import json
import os
from pathlib import Path
import re
import subprocess
import sys


WIND_CLOSE = 'Wind 盘后收盘'
WIND_LOCAL_CLOSE = 'Wind 本地收盘'
WIND_SNAPSHOT = 'Wind WSQ'
TEST_ETF = '510500.SH'


def _request(payload, config, timeout):
    from dashboard.python_environment import child_environment
    from .wind_environment import inherited_python, local_path, python_path

    selected = config.get('ledger_wind_python')
    python = python_path(selected) if selected else inherited_python(config)
    if not python:
        return {'error': 'python_path'}
    python = str(python)
    command = [python, '-B', '-X', 'utf8', '-m', 'basis_trade_ledger.wind_close']
    environment = child_environment(python)
    extra = [part for part in environment.get('PYTHONPATH', '').split(os.pathsep) if local_path(part)]
    if extra:
        environment['PYTHONPATH'] = os.pathsep.join(extra)
    else:
        environment.pop('PYTHONPATH', None)
    try:
        process = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], env=environment,
            input=json.dumps(payload), capture_output=True, text=True, encoding='utf-8',
            timeout=timeout, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=True)
        response = json.loads(process.stdout)
        return response if isinstance(response, dict) else {'error': 'invalid_response'}
    except subprocess.TimeoutExpired:
        return {'error': 'timeout'}
    except (OSError, ValueError, subprocess.CalledProcessError):
        return {'error': 'process'}


def download_closes(codes, day, config, profile):
    response = _request(dict(day=day, codes=codes), config, 20)
    if response.get('error') == 'missing_sdk':
        return {}, 'Wind Python 缺少 WindPy'
    if response.get('error') == 'python_path':
        return {}, 'Wind Python 路径不可用'
    if response.get('error') == 'timeout':
        return {}, 'Wind 盘后查询超时'
    if response.get('error') or response.get('day') != day or not isinstance(response.get('prices'), dict):
        return {}, 'Wind 盘后收盘价未取得'
    return response['prices'], ''


def download_basis_quotes(codes, config):
    from .trade_reference import wind_discount

    response = _request(dict(basis_codes=codes), config, 12)
    sample = wind_discount(response.get('discount'))
    if not sample or sample['code'] != codes[0]:
        return None
    marks = response.get('marks')
    return dict(marks=marks if isinstance(marks, dict) else {}, discount=sample)


def probe_python(python):
    return _request({'probe': True}, {'ledger_wind_python': str(python)}, 5).get('ready') is True


def verify_connection(python):
    return _request({'discount': TEST_ETF, 'connection_test': True}, {'ledger_wind_python': str(python)}, 18)


def _wsq_stamp(raw_day, raw_time):
    day = str(raw_day).split(' ', 1)[0].removesuffix('.0')
    clock = str(raw_time).removesuffix('.0')
    if re.fullmatch(r'\d{5,9}', clock):
        if len(clock) > 6:
            clock = clock.zfill(9)
            clock = f'{clock[:2]}:{clock[2:4]}:{clock[4:6]}.{clock[6:]}'
        else:
            clock = clock.zfill(6)
            clock = f'{clock[:2]}:{clock[2:4]}:{clock[4:6]}'
    try:
        return datetime.combine(date.fromisoformat(day), time.fromisoformat(clock)).isoformat()
    except ValueError:
        return None


def _wsq_rows(wind, codes, fields):
    """WSQ returns one row per field, with columns in returned code order."""
    from dashboard.marketdata.wind_terminal_worker import error_code

    reply = wind.wsq(','.join(codes), ','.join(fields))
    status = error_code(getattr(reply, 'ErrorCode', None))
    returned = list(getattr(reply, 'Codes', None) or ())
    names = [str(name).lower() for name in (getattr(reply, 'Fields', None) or ())]
    matrix = getattr(reply, 'Data', None) or ()
    if (status != 0 or len(returned) != len(codes) or set(returned) != set(codes)
            or len(names) != len(fields) or set(names) != set(fields) or len(matrix) != len(fields)
            or any(not isinstance(row, (list, tuple)) or len(row) != len(codes) for row in matrix)):
        return {}, status
    return {code: dict(zip(names, column)) for code, column in zip(returned, zip(*matrix))}, status


def _attempt(symbol, nav_field, row, status):
    from .trade_reference import decimal_value

    attempt = dict(nav_field=nav_field, error_code=status)
    if row:
        attempt.update(code=symbol, time=_wsq_stamp(row['rt_date'], row['rt_time']))
        for key, field in (('price', 'rt_last'), ('iopv', nav_field), ('raw', 'rt_discount_ratio')):
            raw = decimal_value(row[field])
            attempt[key] = str(raw) if raw is not None else None
    return attempt


def _discount_fields(nav_field):
    return 'rt_discount_ratio', 'rt_last', nav_field, 'rt_date', 'rt_time'


def discount_report(wind, symbol):
    from .trade_reference import wind_discount

    attempts = []
    if not re.fullmatch(r'[0-9]{6}\.(?:SH|SZ)', symbol):
        return dict(quote=None, attempts=attempts)
    for nav_field in ('rt_iopv', 'iopv'):
        rows, status = _wsq_rows(wind, (symbol,), _discount_fields(nav_field))
        attempt = _attempt(symbol, nav_field, rows.get(symbol), status)
        attempts.append(attempt)
        sample = wind_discount(attempt)
        if sample:
            return dict(quote=sample, attempts=attempts)
    return dict(quote=None, attempts=attempts)


def discount_quote(wind, symbol):
    return discount_report(wind, symbol)['quote']


def _basis_marks(codes, rows):
    from .trade_reference import decimal_value

    marks = {}
    for leg, code in zip(('index', 'futures'), codes[1:]):
        row = rows[code]
        price = decimal_value(row['rt_last'])
        stamp = _wsq_stamp(row['rt_date'], row['rt_time'])
        if price and price > 0 and stamp:
            marks[leg] = dict(code=code, price=str(price), time=stamp, source=WIND_SNAPSHOT, kind='live')
    return marks


def basis_quote_report(wind, codes):
    from .trade_reference import decimal_value, wind_discount

    etf = codes[0]
    batch_possible = len(codes) == 3 and all(codes) and len(set(codes)) == 3
    if batch_possible:
        for nav_field in ('rt_iopv', 'iopv'):
            rows, status = _wsq_rows(wind, codes, _discount_fields(nav_field))
            if discount := wind_discount(_attempt(etf, nav_field, rows.get(etf), status)):
                return dict(discount=discount, marks=_basis_marks(codes, rows))
    discount = discount_quote(wind, etf)
    if discount and batch_possible:
        # Some terminals restrict ETF fields in mixed requests. Join the
        # ETF-only fields only when they describe the same tick in the batch.
        rows, _ = _wsq_rows(wind, codes, ('rt_last', 'rt_date', 'rt_time'))
        if row := rows.get(etf):
            if (_wsq_stamp(row['rt_date'], row['rt_time']) == discount['time']
                    and decimal_value(row['rt_last']) == decimal_value(discount['price'])):
                return dict(discount=discount, marks=_basis_marks(codes, rows))
    return dict(discount=discount, marks={})


def main():
    from dashboard.marketdata.wind_terminal_worker import daily, error_code
    from index_strategy.instant_dld.quotes import price_number

    request = json.load(sys.stdin)
    wind = None
    connected = False
    try:
        with redirect_stdout(sys.stderr):
            from WindPy import w as wind
            if request.get('probe'):
                from .trade_reference import wind_discount

                response = dict(ready=callable(wind_discount) and callable(getattr(wind, 'wsq', None)))
            else:
                wait = 6 if 'basis_codes' in request or 'discount' in request and not request.get('connection_test') else 10
                start = error_code(getattr(wind.start(waitTime=wait, showmenu=False), 'ErrorCode', None))
                connected = start == 0
                if not connected:
                    response = dict(error='wind_connection', wind_code=start)
                elif 'basis_codes' in request:
                    response = basis_quote_report(wind, request['basis_codes'])
                elif 'discount' in request:
                    response = discount_report(wind, request['discount'])
                else:
                    values = daily(wind, request['codes'], 'close', request['day'], 'PriceAdj=U;Period=D')
                    response = dict(day=request['day'], prices={symbol: price for symbol, value in values.items()
                                                                if (price := price_number(value)) is not None})
    except ModuleNotFoundError as exc:
        response = dict(error='missing_sdk' if exc.name == 'WindPy' else 'sdk_dependency')
    except Exception:
        response = dict(error='wind_request')
    finally:
        if connected:
            try:
                with redirect_stdout(sys.stderr):
                    wind.stop()
            except Exception:
                pass
    print(json.dumps(response, ensure_ascii=False, allow_nan=False))


if __name__ == '__main__':
    main()
