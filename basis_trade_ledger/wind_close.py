"""Single bounded, read-only WSD request using the configured Wind terminal."""
from contextlib import redirect_stdout
from datetime import date, datetime, time
import json
from pathlib import Path
import re
import subprocess
import sys


WIND_CLOSE = 'Wind 盘后收盘'
WIND_LOCAL_CLOSE = 'Wind 本地收盘'


def _request(payload, config, profile, timeout):
    from dashboard.marketdata.overview_windpy import executable
    from dashboard.python_environment import child_environment

    python = executable(config, profile)
    command = [python, '-B', '-X', 'utf8', '-m', 'basis_trade_ledger.wind_close']
    try:
        process = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], env=child_environment(python),
            input=json.dumps(payload), capture_output=True, text=True, encoding='utf-8',
            timeout=timeout, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=True)
        response = json.loads(process.stdout)
        return response if isinstance(response, dict) else {'error': 'invalid_response'}
    except subprocess.TimeoutExpired:
        return {'error': 'timeout'}
    except (OSError, ValueError, subprocess.CalledProcessError):
        return {'error': 'process'}


def download_closes(codes, day, config, profile):
    response = _request(dict(day=day, codes=codes), config, profile, 20)
    if response.get('error') == 'missing_sdk':
        return {}, 'Wind Python 缺少 WindPy'
    if response.get('error') == 'timeout':
        return {}, 'Wind 盘后查询超时'
    if response.get('error') or response.get('day') != day or not isinstance(response.get('prices'), dict):
        return {}, 'Wind 盘后收盘价未取得'
    return response['prices'], ''


def download_discount(symbol, config, profile):
    from .trade_reference import wind_discount

    response = _request(dict(discount=symbol), config, profile, 8)
    sample = wind_discount(response.get('quote'))
    return sample if sample and sample['code'] == symbol else None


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


def discount_quote(wind, symbol):
    from .trade_reference import wind_discount

    if not re.fullmatch(r'[0-9]{6}\.(?:SH|SZ)', symbol):
        return None
    for nav_field in ('rt_iopv', 'iopv'):
        fields = ('rt_discount_ratio', 'rt_last', nav_field, 'rt_date', 'rt_time')
        reply = wind.wsq(symbol, ','.join(fields))
        if getattr(reply, 'ErrorCode', None) != 0 or list(getattr(reply, 'Codes', ())) != [symbol]:
            continue
        names = [str(name).lower() for name in reply.Fields]
        if set(names) != set(fields) or len(reply.Data) != len(fields) or any(len(row) != 1 for row in reply.Data):
            continue
        values = {key: row[0] for key, row in zip(names, reply.Data)}
        stamp = _wsq_stamp(values['rt_date'], values['rt_time'])
        sample = wind_discount(dict(code=symbol, price=values['rt_last'], iopv=values[nav_field],
                                    raw=values['rt_discount_ratio'], time=stamp))
        if sample:
            return sample
    return None


def main():
    from dashboard.marketdata.wind_terminal_worker import checked, daily
    from index_strategy.instant_dld.quotes import price_number

    request = json.load(sys.stdin)
    wind = None
    try:
        with redirect_stdout(sys.stderr):
            from WindPy import w as wind
            checked(wind.start(waitTime=10, showmenu=False), 'Wind 连接')
            if 'discount' in request:
                response = dict(quote=discount_quote(wind, request['discount']))
            else:
                values = daily(wind, request['codes'], 'close', request['day'], 'PriceAdj=U;Period=D')
                response = dict(day=request['day'], prices={symbol: price for symbol, value in values.items()
                                                            if (price := price_number(value)) is not None})
    except ModuleNotFoundError as exc:
        response = dict(error='missing_sdk' if exc.name == 'WindPy' else 'sdk_dependency')
    except Exception:
        response = dict(error='wind_request')
    finally:
        if wind is not None:
            try:
                with redirect_stdout(sys.stderr):
                    wind.stop()
            except Exception:
                pass
    print(json.dumps(response, ensure_ascii=False, allow_nan=False))


if __name__ == '__main__':
    main()
