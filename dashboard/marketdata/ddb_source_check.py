"""Read-only, account-scoped checks of the three overview daily sources."""
import argparse
from datetime import date, datetime, timedelta, timezone
import json
from operator import index
from pathlib import Path
import re
import time
import uuid

if __name__ == "__main__":
    from dashboard.native.bootstrap import configure_qt
    configure_qt()

import numpy as np
import pandas as pd

from dashboard.app_config import MODULE_ROOT, connection_path, rebase_local_profiles, vpn_profile
from dashboard.session_guard import network_lease
from .bars import _atomic_bytes, _json_bytes
from .ddb_connection import app_endpoint, with_endpoint
from .ddb_vpn import VPNCancelled, VPNError
from .history_maintenance import CredentialsUnavailable, open_direct, read_json
from .overview_daily import daily_source, directory
from .overview_sessions import completed_target, latest_completed_session


SOURCE_CHECK_FILE = 'ddb-source-check.json'
START_CHECK = ("import runpy,sys;sys.path.insert(0,'.');"
               "runpy.run_module('dashboard.marketdata.ddb_source_check',run_name='__main__',alter_sys=True)")
SOURCE_CODE = re.compile(r'[A-Za-z0-9_.-]{1,32}')


def case_plan(config, local_root, target):
    from .contract_reference import active_contracts, read_app_reference
    from .overview_reference import ROOTS, load
    from dashboard.native.market_overview import previous_session
    from dashboard.native.overview_instruments import etfs

    dates = tuple(d for d in (previous_session(target), target) if d)
    notes = []
    try:
        reference, _ = read_app_reference(config.get('reference_file'), local_root)
        contracts = {d: active_contracts(reference, d) for d in dates}
    except (OSError, ValueError, TypeError, KeyError) as exc:
        contracts = {d: [] for d in dates}
        notes.append(dict(stage='contract_reference', error_type=type(exc).__name__))
    try:
        reference = load(config, local_root)['data']
    except (OSError, ValueError, TypeError, KeyError) as exc:
        reference = {}
        notes.append(dict(stage='etf_reference', error_type=type(exc).__name__))
    codes = {
        'index': {d: sorted(ROOTS.values()) for d in dates},
        'future': {d: [s for s in contracts[d] if re.fullmatch(r'(?:IC|IF|IH|IM)\d{4}\.CFE', s)] for d in dates},
        'etf': {d: sorted(r['symbol'] for r in etfs(config, reference, d)) for d in dates},
    }
    # A prior gap report can include listed codes missing from the portable
    # reference. Reuse only the matching dated, recognized futures.
    status = read_json(directory(config, local_root) / 'status.json')
    if status.get('target') == target:
        for batch in status.get('pending_details', []):
            day = batch.get('day')
            if batch.get('asset') == 'future' and day in dates:
                listed = batch.get('missing_close_symbols', []) + batch.get('missing_oi_symbols', [])
                codes['future'][day] = sorted(set(codes['future'][day]).union(
                    s for s in listed if re.fullmatch(r'(?:IC|IF|IH|IM)\d{4}\.CFE', s)))
    representatives = {'index': '000300.SH', 'future': 'IF2612.CFE', 'etf': '510300.SH'}
    plan = {}
    for asset, symbol in representatives.items():
        for day, known_codes in codes[asset].items():
            source = daily_source(symbol, asset, day)
            _, _, cases = plan.setdefault((asset, source['db'], source['table']), (asset, source, {}))
            cases[day] = known_codes
    return list(plan.values()), notes


def scalar(value):
    if isinstance(value, pd.DataFrame):
        if value.shape != (1, 1):
            raise ValueError('DDB aggregate shape')
        return value.iat[0, 0]
    if isinstance(value, np.ndarray):
        if value.size != 1:
            raise ValueError('DDB aggregate shape')
        return value.reshape(-1)[0]
    return value


def row_count(value):
    value = scalar(value)
    if isinstance(value, (bool, np.bool_)):
        raise TypeError('DDB count is not an integer')
    count = index(value)
    if count < 0:
        raise ValueError('DDB count is negative')
    return count


def date_value(value):
    value = scalar(value)
    if pd.isna(value):
        return None
    if not isinstance(value, (date, np.datetime64, str)):
        raise TypeError('DDB max date is not a date')
    return pd.Timestamp(value).date().isoformat()


def safe_error(exc):
    detail = dict(error_type=type(exc).__name__)
    message = str(exc).casefold()
    if isinstance(exc, PermissionError) or any(x in message for x in ('permission', 'not authorized', 'access denied', '权限')):
        detail['reason'] = 'permission'
    elif isinstance(exc, TimeoutError) or any(x in message for x in ('timeout', 'timed out', '超时')):
        detail['reason'] = 'timeout'
    return detail


class CheckStopped(Exception):
    pass


def inspect_sources(client, plan, result, *, stop, budget=85):
    deadline = time.monotonic() + budget
    session = client.session

    def query(record, name, read):
        if stop():
            raise CheckStopped('cancelled')
        if time.monotonic() >= deadline:
            raise CheckStopped('time_budget')
        started = time.monotonic()
        try:
            record[name] = read()
        except Exception as exc:
            record.setdefault('errors', {})[name] = safe_error(exc)
        finally:
            record.setdefault('seconds', {})[name] = round(time.monotonic() - started, 3)

    count = 'exec count(*) from sourceCheckTable where '
    for asset, source, cases in plan:
        table = dict(asset=asset, database=source['db'], table=source['table'], cases=[])
        result['tables'].append(table)

        def bind():
            session.upload(dict(sourceCheckDb=source['db'], sourceCheckName=source['table']))
            session.run('sourceCheckTable = loadTable(sourceCheckDb, sourceCheckName)')
            return True

        query(table, 'bound', bind)
        if not table.get('bound'):
            continue
        for day, codes in cases.items():
            codes = [s for s in codes if SOURCE_CODE.fullmatch(s)]
            case = dict(day=day, codes=codes)
            table['cases'].append(case)
            # A server DATE literal provides a control independent of SDK upload.
            predicate = 'TRADE_DT=' + day.replace('-', '.')
            query(case, 'date_rows', lambda:row_count(session.run(count + predicate)))
            if not codes:
                case['finding'] = 'no_verified_codes'
                continue

            def app_filter():
                session.upload(dict(overviewDate=np.datetime64(day, 'D'), overviewCodes=codes))
                return row_count(session.run(count + 'TRADE_DT=overviewDate, S_INFO_WINDCODE in overviewCodes'))

            query(case, 'date_and_code_rows', app_filter)
            if case.get('date_rows', 0) > 0 and case.get('date_and_code_rows') == 0:
                literal = predicate + ', S_INFO_WINDCODE in ' + json.dumps(codes, ensure_ascii=True)
                query(case, 'literal_date_and_code_rows', lambda:row_count(session.run(count + literal)))
                if case.get('literal_date_and_code_rows') == 0:
                    def sample_codes():
                        frame = session.run('select top 5 S_INFO_WINDCODE as symbol from sourceCheckTable where ' + predicate)
                        return sorted({s for s in frame['symbol'] if isinstance(s, str) and SOURCE_CODE.fullmatch(s)})
                    query(case, 'sample_source_codes', sample_codes)
            if case.get('date_rows') == case.get('date_and_code_rows') == 0:
                case['finding'] = 'date_empty_for_account'
            elif case.get('literal_date_and_code_rows', 0) > 0:
                case['finding'] = 'uploaded_filter_mismatch'
            elif case.get('literal_date_and_code_rows') == 0:
                case['finding'] = 'codes_absent_for_account_date'
            elif case.get('date_and_code_rows', 0) > 0:
                case['finding'] = 'matching_rows'
        # Prune old partitions first. A nonempty suffix gives the global max.
        lower = (date.fromisoformat(result['target']) - timedelta(days=90)).strftime('%Y.%m.%d')
        maximum = 'exec max(TRADE_DT) from sourceCheckTable where TRADE_DT'
        query(table, 'latest_visible_trade_date', lambda:date_value(session.run(maximum + '>=' + lower)))
        if 'latest_visible_trade_date' in table and table['latest_visible_trade_date'] is None:
            query(table, 'latest_visible_trade_date', lambda:date_value(session.run(maximum + '<' + lower)))


def run_check(config, local_root, *, target=None, stop=lambda: False, use_current_route=False, now=None,
              direct_factory=open_direct, budget=85):
    result = dict(schema='ddb-daily-source-check-v1', state='checking', tables=[],
                  authenticated=False, target=target, read_only=True, network='existing_route')
    stage = 'calendar'
    client = None
    try:
        if stop():
            raise CheckStopped('cancelled')
        latest = latest_completed_session(now)
        day = completed_target(target, latest) if target is not None else latest
        result['target'] = day
        stage = 'reference'
        plan, result['notes'] = case_plan(config, local_root, day)
        stage = 'endpoint'
        endpoint = app_endpoint(config)
        result['endpoint'] = endpoint
        stage = 'network_lock'
        with network_lease(config):
            stage = 'credentials'
            profile = connection_path(config)
            if not profile.is_file():
                raise CredentialsUnavailable()
            if not use_current_route and config.get('history_vpn_mode', 'auto') == 'auto':
                from index_strategy.history.credentials import load_config
                from .ddb_vpn import ensure_connected
                try:
                    account = with_endpoint(load_config(profile), endpoint)
                except Exception:
                    raise CredentialsUnavailable() from None
                try:
                    stage = 'vpn'
                    vpn = vpn_profile(config, local_root)
                    outcome = ensure_connected(account, vpn['config'], vpn['trust'], stop_file=stop,
                                               interpreter=vpn['powershell'])
                    result['network'] = outcome.get('mode')
                finally:
                    account.clear()
            if stop():
                raise CheckStopped('cancelled')
            stage = 'connection'
            client = direct_factory(profile, endpoint=endpoint)
            result['authenticated'] = True
            try:
                stage = 'source_query'
                inspect_sources(client, plan, result, stop=stop, budget=budget)
                partial = any(t.get('errors') or any(c.get('errors') or c.get('finding') == 'no_verified_codes'
                    for c in t['cases']) for t in result['tables'])
                result['state'] = 'partial' if partial else 'complete'
            finally:
                try:
                    client.close()
                except Exception as exc:
                    result.setdefault('notes', []).append(dict(stage='disconnect', **safe_error(exc)))
    except (CheckStopped, VPNCancelled) as exc:
        result['state'] = exc.args[0] if isinstance(exc, CheckStopped) else 'cancelled'
    except Exception as exc:
        stage = getattr(exc, 'stage', None) or stage
        result.update(state='busy' if stage == 'network_lock' and getattr(exc, 'lock_operation', '') == 'acquire_byte_lock'
                      else 'failed', stage=stage, **safe_error(exc))
        if isinstance(exc, VPNError):
            result['error_code'] = exc.code
    result['finished_at'] = datetime.now(timezone.utc).isoformat()
    return result


def local_profile():
    base = MODULE_ROOT / 'localsetting'
    for folder in (base / 'app', base, base / 'numeric_excel'):
        if (folder / 'native.json').is_file():
            return folder
    return base / 'app'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date', help='Completed Shanghai trading day (YYYY-MM-DD)')
    parser.add_argument('--local-root', type=Path, help='Existing dashboard settings folder containing native.json')
    parser.add_argument('--output', type=Path, help='Safe JSON report destination')
    parser.add_argument('--current-route', action='store_true', help='Use existing network only, skip automatic VPN setup')
    parser.add_argument('--configured-python', action='store_true', help='Honor the configured history interpreter')
    parser.add_argument('--reference-file', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--run-id', type=uuid.UUID, help=argparse.SUPPRESS)
    parser.add_argument('--owner-pid', type=int)
    parser.add_argument('--stop-file', type=Path)
    import sys
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(argv)
    from dashboard.process_lifetime import LauncherLifetime
    root = args.local_root.resolve() if args.local_root else local_profile()
    config_file = root / 'native.json'
    if config_file.is_file():
        config = rebase_local_profiles(read_json(config_file), root)
        if args.reference_file:
            config['reference_file'] = str(args.reference_file)
        if args.configured_python:
            import subprocess
            from dashboard.app_config import history_python
            from dashboard.python_environment import child_environment
            interpreter = Path(history_python(config))
            if interpreter.name.lower() == 'pythonw.exe':
                interpreter = interpreter.with_name('python.exe')
            if interpreter.resolve() != Path(sys.executable).resolve():
                forwarded = [value for value in argv if value != '--configured-python']
                try:
                    return subprocess.call([str(interpreter), '-B', '-s', '-X', 'utf8', '-c', START_CHECK, *forwarded],
                        cwd=MODULE_ROOT.parent, env=child_environment(interpreter))
                except OSError:
                    print('Configured history Python could not start.')
                    return 2
        with LauncherLifetime(args.owner_pid, stop_file=args.stop_file) as lifetime:
            result = run_check(config, root, target=args.date, use_current_route=args.current_route,
                stop=lambda:lifetime.stopped.is_set() or bool(args.stop_file and args.stop_file.exists()))
    else:
        result = dict(schema='ddb-daily-source-check-v1', state='failed', stage='configuration',
                      error_type='NativeConfigMissing', tables=[])
    if args.output is None:
        folder = MODULE_ROOT / 'runtime' / 'ddb_source_check'
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        output = folder / f'ddb-source-{stamp}-{uuid.uuid4().hex[:6]}.json'
    else:
        output = args.output.resolve()
    result['run_id'] = args.run_id.hex if args.run_id else uuid.uuid4().hex
    _atomic_bytes(output, _json_bytes(result))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f'JSON · {output}')
    return 0 if result['state'] == 'complete' else 2


if __name__ == '__main__':
    raise SystemExit(main())
