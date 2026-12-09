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


def download_discount(symbol, config):
    from .trade_reference import wind_discount

    response = _request(dict(discount=symbol), config, 8)
    sample = wind_discount(response.get('quote'))
    return sample if sample and sample['code'] == symbol else None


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


def discount_report(wind, symbol):
    from dashboard.marketdata.wind_terminal_worker import error_code
    from .trade_reference import decimal_value, wind_discount

    attempts = []
    if not re.fullmatch(r'[0-9]{6}\.(?:SH|SZ)', symbol):
        return dict(quote=None, attempts=attempts)
    for nav_field in ('rt_iopv', 'iopv'):
        fields = ('rt_discount_ratio', 'rt_last', nav_field, 'rt_date', 'rt_time')
        reply = wind.wsq(symbol, ','.join(fields))
        attempt = dict(nav_field=nav_field, error_code=error_code(getattr(reply, 'ErrorCode', None)))
        attempts.append(attempt)
        if attempt['error_code'] != 0 or list(getattr(reply, 'Codes', None) or ()) != [symbol]:
            continue
        names = [str(name).lower() for name in (getattr(reply, 'Fields', None) or ())]
        matrix = getattr(reply, 'Data', None) or ()
        if set(names) != set(fields) or len(matrix) != len(fields) or any(not isinstance(row, (list, tuple)) or len(row) != 1 for row in matrix):
            continue
        values = {key: row[0] for key, row in zip(names, matrix)}
        stamp = _wsq_stamp(values['rt_date'], values['rt_time'])
        attempt.update(code=symbol, time=stamp)
        for key, field in (('price', 'rt_last'), ('iopv', nav_field), ('raw', 'rt_discount_ratio')):
            raw = decimal_value(values[field])
            attempt[key] = str(raw) if raw is not None else None
        sample = wind_discount(attempt)
        if sample:
            return dict(quote=sample, attempts=attempts)
    return dict(quote=None, attempts=attempts)


def discount_quote(wind, symbol):
    return discount_report(wind, symbol)['quote']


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
                wait = 6 if 'discount' in request and not request.get('connection_test') else 10
                start = error_code(getattr(wind.start(waitTime=wait, showmenu=False), 'ErrorCode', None))
                connected = start == 0
                if not connected:
                    response = dict(error='wind_connection', wind_code=start)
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
