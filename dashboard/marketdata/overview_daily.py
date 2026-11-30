"""Audited dated close cache, separate from the original bar stores.

The caller owns the existing DDB network lease/session. No credentials, VPN or
connections here. Raw selected rows and previous cache revisions are retained.
"""
from datetime import date,datetime,timezone
import hashlib
import json
from pathlib import Path
import time
import uuid
from functools import lru_cache

import pandas as pd

from .bars import _atomic_bytes,_json_bytes,_writer_lock
from .overview_reference import load as reference_load,finite,ROOTS


def directory(config,local_root):
    return Path(config.get('overview_daily_root') or Path(local_root)/'overview_daily')


@lru_cache(maxsize=1)
def side_sources():
    return json.loads(Path(__file__).with_name('overview_sources.json').read_text(encoding='utf8'))['sources']


# Wind's old TSDB copies stop at 2026-11-09 for these three daily
# sources. The PKEY copies matched dated overlap in price, units and OI.
PKEY_DAILY_START = '2026-11-10'
PKEY_DAILY_DATABASES = {
    'index': 'dfs://ods_pkey_y_wind',
    'future': 'dfs://ods_pkey_wind',
    'etf': 'dfs://ods_pkey_y_wind',
}


def daily_source(symbol, asset, day):
    from index_strategy.history.catalog import route
    if asset in ('stock','etf'):
        source=next(s for s in side_sources() if s['kind']==asset)
    else:
        _,source=route(symbol,'1d',asset)
    if day>=PKEY_DAILY_START and asset in PKEY_DAILY_DATABASES:
        return {**source,'db':PKEY_DAILY_DATABASES[asset]}
    return source


def read_day(config,local_root,day):
    if not day:return {}
    try:
        path=directory(config,local_root)/'days'/(str(day)+'.json')
        value=json.loads(path.read_text(encoding='utf8'))
        if not isinstance(value,dict) or value.get('schema')!='overview-daily-v1' or value.get('trade_date')!=day or not isinstance(value.get('rows'),dict):return {}
        for symbol,row in value['rows'].items():
            if not isinstance(row,dict) or row.get('symbol')!=symbol or row.get('trade_date')!=day or row.get('is_final') is not True or not finite(row.get('close')) or row['close']<=0:return {}
            if row.get('source_at')!=day+'T15:00:00+08:00' or not isinstance(row.get('source'),str):return {}
        return value
    except (OSError,ValueError,TypeError):return {}


def publish_day(config,local_root,day,rows,*,missing_only=False,prepare=None):
    root=directory(config,local_root);path=root/'days'/(day+'.json')
    with _writer_lock(root/'publication'):
        prior=read_day(config,local_root,day)
        if prepare is not None:rows=prepare(rows,prior.get('rows',{}))
        if missing_only:rows={s:r for s,r in rows.items() if s not in prior.get('rows',{})}
        if not rows:return prior
        value=dict(schema='overview-daily-v1',trade_date=day,source='audited daily closes; individual row sources retained',
            fetched_at=datetime.now(timezone.utc).isoformat(),rows={**prior.get('rows',{}),**rows})
        if path.exists():
            raw=path.read_bytes();digest=hashlib.sha256(raw).hexdigest()[:16]
            archive=root/'archive'/(day+'-'+digest+'.json')
            if not archive.exists():_atomic_bytes(archive,raw)
        _atomic_bytes(path,_json_bytes(value))
        return value


def requests(config,local_root,target,metadata,*,reference_data=None):
    from dashboard.native.market_overview import previous_session
    from dashboard.native.overview_instruments import etfs
    reference=reference_load(config,local_root)['data'] if reference_data is None else reference_data
    current={s for s,r in metadata.items() if s[:2] in ROOTS and r['listing_date']<=target<=r['expiry_date']}
    equities={r['symbol'] for g in reference.get('indices',{}).values() for r in g.get('rows',[])} if config.get('overview_stock_daily_enabled',False) else set()
    funds={r['symbol'] for r in etfs(config,reference,target)}
    symbols=set(ROOTS.values())|current|equities|funds
    day_symbols={d:set(symbols) for d in (target,previous_session(target)) if d}
    from .overview_percentiles import requirements
    from .overview_basis import annual_min_days
    for item in requirements(metadata,target,min_annual_days=annual_min_days(config))['rows']:
        day_symbols.setdefault(item['day'],set()).add(item['symbol'])
    if config.get('_indicator_analysis_request'):
        from .indicator_analysis import maintenance_rows
        for item in maintenance_rows(target,config['_indicator_analysis_request'],metadata):
            day_symbols.setdefault(item['day'],set()).add(item['symbol'])
    for group in reference.get('indices',{}).values():
        if not config.get('overview_stock_daily_enabled',False):continue
        anchor=group.get('as_of')
        if anchor and 0<=(date.fromisoformat(target)-date.fromisoformat(anchor)).days<=14:
            # Retain the official-weight day's unadjusted close and factor so
            # later rolls can detect source-reported corporate action changes.
            needed={r['symbol'] for r in group.get('rows',[])}
            if needed:day_symbols.setdefault(anchor,set()).update(needed)
    result=[]
    from index_strategy.history.catalog import identify
    for day in sorted(day_symbols):
        saved=read_day(config,local_root,day).get('rows',{})
        groups={}
        for symbol in sorted(day_symbols[day]):
            if symbol in metadata and not metadata[symbol]['listing_date']<=day<=metadata[symbol]['expiry_date']:continue
            need_oi=day==target and symbol in current
            if symbol in saved and (not need_oi or finite(saved[symbol].get('oi')) and saved[symbol]['oi']>=0):continue
            info=identify(symbol);groups.setdefault(info['asset'],[]).append(symbol)
        for asset in ('index','future','etf','stock'):
            codes=groups.get(asset,[])
            result.extend(dict(day=day,asset=asset,symbols=codes[i:i+100],requires_oi=asset=='future' and day==target) for i in range(0,len(codes),100))
    # Show latest headline closes first, then the full stock universe and older anchors.
    result.sort(key=lambda r:(r['asset']=='stock',-date.fromisoformat(r['day']).toordinal(),('index','future','etf','stock').index(r['asset'])))
    return result


def usable_records(frame):
    if frame is None or frame.empty:return []
    return [row for row in frame.to_dict('records') if row.get('is_final')==True and finite(row.get('close')) and row['close']>0]


def merge_daily(frame,additions):
    """A bad standard close cannot mask a verified side-cache close of that day."""
    rows=usable_records(frame)+list(additions)
    if not rows:return pd.DataFrame()
    result=pd.DataFrame(rows)
    result['trade_date']=result.trade_date.astype(str).str[:10]
    selected={}
    for row in result.to_dict('records'):
        day=row['trade_date'];old=selected.get(day)
        if old is None or (not finite(old.get('open_interest')) and finite(row.get('open_interest')) and row['open_interest']>=0):selected[day]=row
    return pd.DataFrame(selected.values()).sort_values('trade_date')


def local_copy_plan(jobs,daily):
    """Classify cache absence without copying, connecting or assuming remote supply."""
    available={s:{str(r['trade_date'])[:10] for r in usable_records(f)} for s,f in daily.items()}
    positions={s:{str(r['trade_date'])[:10] for r in usable_records(f) if finite(r.get('open_interest')) and r['open_interest']>=0} for s,f in daily.items()}
    local=[];remaining=[]
    for job in jobs:
        codes=[s for s in job['symbols'] if job['asset'] in ('index','future') and job['day'] in available.get(s,set()) and
            (not job.get('requires_oi') or job['day'] in positions.get(s,set()))]
        if codes:local.append(dict(job,symbols=codes))
        pending=[s for s in job['symbols'] if s not in codes]
        if pending:remaining.append(dict(job,symbols=pending))
    return dict(local_copy_rows=sum(len(j['symbols']) for j in local),local_copy_batches=local,
                remaining_rows=sum(len(j['symbols']) for j in remaining),remaining_batches=remaining)


def seed_local(repo,frozen,config,local_root,target,metadata,*,stop=lambda:False):
    """Build missing close cache from usable original bars before any network."""
    jobs=requests(config,local_root,target,metadata);wanted={};positions=set()
    for job in jobs:
        if job['asset'] in ('index','future'):
            for symbol in job['symbols']:
                wanted.setdefault(symbol,set()).add(job['day'])
                if job.get('requires_oi'):positions.add((symbol,job['day']))
    pending={}
    for symbol,days in sorted(wanted.items()):
        if stop():break
        count=max(65,(date.fromisoformat(target)-date.fromisoformat(min(days))).days+2) if config.get('_indicator_analysis_request') else 65
        try:frame=repo.read_window(symbol,'1d',count=count,as_of=pd.Timestamp(target+'T23:59:59+08:00'),
            fields=('open','high','low','close','volume','turnover','open_interest'),frozen=frozen)
        except ValueError:continue
        for row in usable_records(frame):
            day=str(row['trade_date'])[:10]
            if (symbol,day) in positions and (not finite(row.get('open_interest')) or row['open_interest']<0):
                # Preserve a newly available price independently of OI. Once
                # cached, repeating a price-only row is not position progress.
                existing=read_day(config,local_root,day).get('rows',{}).get(symbol,{})
                if finite(existing.get('close')) and existing['close']>0:continue
            if day not in days:continue
            values={k:float(row[k]) if finite(row.get(k)) else None for k in ('open','high','low','close','volume')}
            values.update(amount=float(row['turnover']) if finite(row.get('turnover')) else None,
                oi=float(row['open_interest']) if finite(row.get('open_interest')) else None)
            pending.setdefault(day,{})[symbol]=dict(symbol=symbol,trade_date=day,source_at=day+'T15:00:00+08:00',
                is_final=True,source='local published normalized bars',acquisition='local_copy_no_network',
                original_event_time=str(row.get('event_time')),original_recorded_at=str(row.get('recorded_at')),
                source_versions={k:v.get('version') for k,v in frozen.items()},
                units={'volume':'lot','amount':'CNY','oi':'lot'},unit_factors={},**values)
    count=0
    for day,rows in pending.items():
        if stop():break
        publish_day(config,local_root,day,rows);count+=len(rows)
    return count


def fetch_batch(client,job,raw_root,*,evidence=None):
    import numpy as np
    from index_strategy.history.catalog import identify,field_map
    from index_strategy.history.transforms import normalize_units,units
    audit={} if evidence is None else evidence
    symbols=job['symbols'];day=job['day'];asset=job['asset']
    audit['stage']='source_mapping'
    info=identify(symbols[0],asset)
    source=daily_source(symbols[0],asset,day)
    if any(identify(s,asset)['asset']!=info['asset'] for s in symbols):raise ValueError('日线批次类型不一致')
    audit['source_database']=source['db']
    audit['source_table']=source['table']
    mapping,_=field_map(source,asset=asset,depth=0,oi=asset=='future')
    if 'close' not in mapping:raise ValueError('日线源缺收盘字段')
    audit['oi_column']=mapping.get('oi')
    columns={c['name'] for c in source['columns']}
    for column,key in (('S_DQ_PRECLOSE','source_prev_close'),('S_DQ_ADJFACTOR','adjustment_factor')):
        if column in columns:mapping[key]=column
    fields=['S_INFO_WINDCODE as symbol','TRADE_DT as trade_date']+[v+' as '+k for k,v in mapping.items()]
    audit['stage']='bind_source'
    client.bind(source,symbols[0])
    audit['stage']='upload_filters'
    client.session.upload(dict(overviewCodes=symbols,overviewDate=np.datetime64(day,'D')))
    audit['stage']='select'
    # A single bounded SELECT avoids a second scan and a separate SDK scalar
    # conversion. The extra row detects multiplicity without choosing a version.
    frame=client.session.run(f'select top {len(symbols)+1} '+','.join(fields)+
        ' from downloadSource where TRADE_DT=overviewDate, S_INFO_WINDCODE in overviewCodes')
    audit['stage']='validate_result_type'
    if not isinstance(frame,pd.DataFrame):raise TypeError('DDB日线回包并非数据表')
    audit['returned_rows']=len(frame)
    if frame.empty:
        audit.update(returned_symbols=[],validated_rows=0,validated_close_rows=0,validated_oi_rows=0)
        return {}
    audit['stage']='validate_symbols'
    if len(frame)>len(symbols) or not set(frame.symbol).issubset(symbols) or frame.symbol.duplicated().any():
        raise ValueError('DDB日线标的或唯一性不匹配')
    audit['stage']='validate_trade_date'
    if not pd.to_datetime(frame.trade_date).dt.date.eq(date.fromisoformat(day)).all():
        raise ValueError('DDB日线日期不匹配')
    audit['returned_symbols']=sorted(frame.symbol.tolist())
    audit['stage']='validate_fields'
    normal,factors=normalize_units(frame,info,'1d');result={}
    # These auxiliary fields also arrive as Decimal in the Wind PKEY tables.
    for key in ('source_prev_close','adjustment_factor'):
        if key in normal:normal[key]=pd.to_numeric(normal[key],errors='coerce').astype('float64')
    valid_close=[];valid_oi=[];invalid_ohl=[]
    for row in normal.to_dict('records'):
        symbol=str(row['symbol'])
        values={k:float(row[k]) if finite(row.get(k)) else None for k in
            ('open','high','low','close','volume','amount','oi','source_prev_close','adjustment_factor')}
        if values['close'] is not None and values['close']>0:valid_close.append(symbol)
        else:values['close']=None
        if asset=='future' and values['oi'] is not None and values['oi']>=0:valid_oi.append(symbol)
        else:values['oi']=None
        # An invalid open/high/low must not discard a verified close or a
        # valid closing position. Drop the inconsistent price fields together.
        o,h,l,c=(values[k] for k in ('open','high','low','close'))
        if all(v is not None for v in (o,h,l,c)) and not l<=min(o,c)<=max(o,c)<=h:
            values.update(open=None,high=None,low=None)
            invalid_ohl.append(symbol)
        if values['close'] is None and values['oi'] is None:continue
        result[symbol]=dict(symbol=symbol,trade_date=day,source_at=day+'T15:00:00+08:00',
            source='DDB '+source['table'],source_database=source['db'],units=units(info),unit_factors=factors,is_final=True,**values)
    audit.update(validated_rows=len(result),validated_close_rows=len(valid_close),validated_oi_rows=len(valid_oi),
        invalid_close_symbols=sorted(set(audit['returned_symbols'])-set(valid_close)),
        invalid_oi_symbols=sorted(set(audit['returned_symbols'])-set(valid_oi)) if asset=='future' else [],
        inconsistent_ohl_symbols=sorted(invalid_ohl))
    audit['stage']='archive_raw'
    raw_root=Path(raw_root);raw_root.mkdir(parents=True,exist_ok=True)
    raw_file=raw_root/(uuid.uuid4().hex+'.parquet');frame.to_parquet(raw_file,index=False)
    _atomic_bytes(raw_file.with_suffix('.json'),_json_bytes(dict(source=source['table'],source_database=source['db'],trade_date=day,
        sha256=hashlib.sha256(raw_file.read_bytes()).hexdigest(),rows=len(frame),field_mapping=mapping,
        raw_units='source native units; see audited catalog',fetched_at=datetime.now(timezone.utc).isoformat())))
    return result


def valid_oi(row):
    return finite(row.get('oi')) and row['oi']>=0


def gap_batches(config,local_root,jobs):
    batches=[]
    for job in jobs:
        saved=read_day(config,local_root,job['day']).get('rows',{})
        closes=[s for s in job['symbols'] if s not in saved]
        positions=[s for s in job['symbols'] if not valid_oi(saved.get(s,{}))] if job.get('requires_oi') else []
        batches.append(dict(day=job['day'],asset=job['asset'],missing_close_symbols=closes,missing_oi_symbols=positions))
    return batches


def publish_fetched(config,local_root,day,rows):
    counts=dict(inserted_rows=0,filled_close_rows=0,filled_oi_rows=0,oi_waiting_close_symbols=[])
    def updates(rows,saved):
        changed={}
        for symbol,row in rows.items():
            prior=saved.get(symbol)
            if prior is None:
                if not finite(row.get('close')) or row['close']<=0:
                    counts['oi_waiting_close_symbols'].append(symbol)
                    continue
                changed[symbol]=row
                counts['filled_close_rows']+=1
                counts['filled_oi_rows']+=int(valid_oi(row))
            elif valid_oi(row) and not valid_oi(prior):
                changed[symbol]={**prior,'oi':row['oi'],'oi_source':row['source']}
                if row.get('source_database'):changed[symbol]['oi_source_database']=row['source_database']
                counts['filled_oi_rows']+=1
        counts['inserted_rows']=len(changed)
        return changed

    if rows:publish_day(config,local_root,day,rows,prepare=updates)
    return counts


def batch_key(batch):
    return batch['day'],batch['asset']


def fill(client,config,local_root,target,metadata,*,stop=lambda:False,budget=45,fetcher=None):
    root=directory(config,local_root);deadline=time.monotonic()+budget
    jobs=requests(config,local_root,target,metadata)
    status_file=root/'status.json'
    try:prior=json.loads(status_file.read_text(encoding='utf8'))
    except (OSError,ValueError):prior={}
    # Continue untouched dates first when a previous run used its time budget.
    prior_gaps=prior.get('pending_details',[]) if prior.get('target')==target else []
    deferred={batch_key(b) for b in prior_gaps if 'time_budget' in b.get('reasons',{})}
    if deferred:jobs=sorted(jobs,key=lambda job:batch_key(job) not in deferred)
    batches=[];failed=[];exit_reason='all_batches_attempted'
    for job in jobs:
        if stop():exit_reason='cancelled';break
        if time.monotonic()>=deadline:exit_reason='time_budget';break
        audit=dict(day=job['day'],asset=job['asset'],symbols=job['symbols'],requested_rows=len(job['symbols']),
            returned_rows=None,validated_rows=None,validated_close_rows=None,validated_oi_rows=None,
            inserted_rows=0,filled_close_rows=0,filled_oi_rows=0,stage='select')
        started=time.monotonic()
        try:
            if fetcher is None:
                rows=fetch_batch(client,job,root/'downloads',evidence=audit)
            else:
                rows=fetcher(client,job,root/'downloads')
                audit.update(returned_rows=len(rows),validated_rows=len(rows),
                    validated_close_rows=sum(finite(r.get('close')) and r['close']>0 for r in rows.values()),
                    validated_oi_rows=sum(valid_oi(r) for r in rows.values()))
            audit['stage']='publish'
            audit.update(publish_fetched(config,local_root,job['day'],rows))
            audit['stage']='complete'
        except Exception as exc:
            audit['error_type']=type(exc).__name__
            failed.append({k:audit[k] for k in ('day','asset','symbols','stage','error_type')})
            if not isinstance(exc,(ValueError,KeyError,TypeError)):exit_reason='batch_error'
        finally:
            audit['seconds']=round(time.monotonic()-started,3)
            batches.append(audit)
        if exit_reason=='batch_error':break

    remaining=requests(config,local_root,target,metadata)
    pending=gap_batches(config,local_root,remaining)
    attempts={(batch['day'],batch['asset'],symbol):batch for batch in batches for symbol in batch['symbols']}
    for detail in pending:
        reasons={}
        for field in ('close','oi'):
            for symbol in detail[f'missing_{field}_symbols']:
                audit=attempts.get((*batch_key(detail),symbol))
                if audit is None:reason=exit_reason
                elif audit.get('error_type'):reason=audit['stage']+'_error'
                elif symbol not in audit.get('returned_symbols',[]):reason='source_no_row'
                elif field=='oi' and symbol in audit.get('oi_waiting_close_symbols',[]):reason='oi_needs_close'
                elif field=='oi' and audit.get('oi_column') is None:reason='oi_column_missing'
                else:reason=f'invalid_or_missing_{field}'
                reasons.setdefault(reason,{}).setdefault(field,[]).append(symbol)
        detail['reasons']=reasons
        detail['reason']=next(iter(reasons)) if len(reasons)==1 else 'mixed'
    counts={k:sum(b[k] or 0 for b in batches) for k in
        ('requested_rows','returned_rows','validated_rows','validated_close_rows','validated_oi_rows',
         'inserted_rows','filled_close_rows','filled_oi_rows')}
    value=dict(schema='overview-daily-status-v1',target=target,inserted=counts['inserted_rows'],
        pending_batches=len(remaining),pending_rows=sum(len(j['symbols']) for j in remaining),
        pending_close_rows=sum(len(b['missing_close_symbols']) for b in pending),
        pending_oi_rows=sum(len(b['missing_oi_symbols']) for b in pending),
        status='complete' if not remaining else 'partial',error_types=[b['error_type'] for b in failed],
        failed_batches=failed,pending_details=pending,ddb_query=dict(**counts,exit_reason=exit_reason,
            planned_batches=len(jobs),attempted_batches=len(batches),batches=batches),
        updated_at=datetime.now(timezone.utc).isoformat())
    _atomic_bytes(status_file,_json_bytes(value));return value


def quote_rows(config,local_root,day):
    """Completed bars retain source close time, distinct from acquisition time."""
    data=read_day(config,local_root,day);rows=data.get('rows',{})
    from dashboard.native.market_overview import previous_session
    prior=read_day(config,local_root,previous_session(day)).get('rows',{}) if rows else {}
    result={}
    for symbol,row in rows.items():
        if not row.get('is_final') or row.get('trade_date')!=day:continue
        before=prior.get(symbol,{}).get('close')
        result[symbol]=dict(close=row['close'],prev_close=before,volume_total=row.get('volume'),
            open=row.get('open'),high=row.get('high'),low=row.get('low'),amount_cny=row.get('amount'),
            source_event_time=row['source_at'],observed_at=data.get('fetched_at'),
            source_kind='completed_daily',trade_date=day,source=row['source'],units=row.get('units'),
            adjustment_factor=row.get('adjustment_factor'))
    return result
