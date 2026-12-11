from contextlib import closing, contextmanager
import json
from pathlib import Path
import re
import sqlite3

from shared_data.paths import DataPaths

from .model import LEGS, borrow_etf_code, code, group_config, group_index, now, number, plan_config, trade_data
from .trade_reference import basis_priority, basis_symbols, clean_snapshot, closing_tick, quote_time, wind_discount
from .wind_environment import python_path


BORROW_LIMIT_PREFIX = 'borrow-limit:'
BASIS_REFERENCE_PREFIX = 'strategy-basis:'
CLOSING_DISCOUNT_PREFIX = 'closing-discount:'
TRADED_FIELDS = ('etf', 'futures', 'multiplier')
GROUP_EDIT_FIELDS = ('name', *LEGS, 'multiplier')


def data_paths(root=None):
    return DataPaths.for_repo(Path(__file__).resolve().parents[1], data_root=root)


def encode(value):
    return json.dumps(value, ensure_ascii=False, default=str, allow_nan=False)


class Ledger:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection(write=True) as con:
            version = con.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1, 2):
                raise ValueError('台账数据库版本较新，请更新应用')
            if version == 0:
                self._create_schema(con)
            if version < 2:
                con.execute('ALTER TABLE groups ADD COLUMN deleted TEXT')
                con.execute('ALTER TABLE trades ADD COLUMN deleted TEXT')
                con.execute('PRAGMA user_version=2')

    @staticmethod
    def _create_schema(con):
        statements = (
            '''
                CREATE TABLE IF NOT EXISTS groups (
                    id INTEGER PRIMARY KEY, config TEXT NOT NULL, created TEXT NOT NULL,
                    import_key TEXT UNIQUE, audit TEXT)''',
            '''
                CREATE TABLE IF NOT EXISTS trades (
                    id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES groups(id),
                    version INTEGER NOT NULL DEFAULT 1, data TEXT NOT NULL, updated TEXT NOT NULL)''',
            'CREATE INDEX IF NOT EXISTS trades_group ON trades(group_id, id)',
            '''
                CREATE TABLE IF NOT EXISTS revisions (
                    trade_id INTEGER NOT NULL REFERENCES trades(id), version INTEGER NOT NULL,
                    data TEXT NOT NULL, updated TEXT NOT NULL, reason TEXT NOT NULL,
                    PRIMARY KEY (trade_id, version))''',
            '''
                CREATE TABLE IF NOT EXISTS marks (
                    group_id INTEGER NOT NULL REFERENCES groups(id), code TEXT NOT NULL,
                    kind TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (group_id, code, kind))''',
            'CREATE TABLE IF NOT EXISTS preferences (key TEXT PRIMARY KEY, value TEXT NOT NULL)',
        )
        for statement in statements:
            con.execute(statement)

    @contextmanager
    def connection(self, write=False, timeout=3):
        with closing(sqlite3.connect(self.path, timeout=timeout)) as con, con:
            con.row_factory = sqlite3.Row
            con.execute('PRAGMA foreign_keys=ON')
            if write:
                con.execute('BEGIN IMMEDIATE')
            yield con

    def groups(self):
        with self.connection() as con:
            return self._groups(con)

    @staticmethod
    def _groups(con):
        return [dict(json.loads(row['config']), id=row['id'], imported=bool(row['import_key']))
                for row in con.execute('SELECT id,config,import_key FROM groups WHERE deleted IS NULL ORDER BY id DESC')]

    def portfolio(self):
        from .portfolio import group_rollup

        with self.connection() as con:
            con.execute('BEGIN')
            records = []
            for group in self._groups(con):
                group_id = group['id']
                trades = [json.loads(row[0]) for row in con.execute(
                    'SELECT data FROM trades WHERE group_id=? AND deleted IS NULL ORDER BY id', (group_id,))]
                records.append(group_rollup(group, trades, self._quotes(con, group_id, group),
                                            self._closing_marks(con, group_id)))
            return records

    def recent(self):
        with self.connection() as con:
            row = con.execute('''SELECT groups.id FROM groups JOIN preferences ON groups.id=preferences.value
                                 WHERE key='recent' AND groups.deleted IS NULL''').fetchone()
            return int(row[0]) if row else None

    def wind_python(self):
        with self.connection() as con:
            row = con.execute("SELECT value FROM preferences WHERE key='wind-python'").fetchone()
            return row[0] if row else ''

    def set_wind_python(self, value):
        path = python_path(value)
        if not path:
            raise ValueError('请选择本机已存在的 python.exe')
        with self.connection(write=True) as con:
            con.execute("INSERT OR REPLACE INTO preferences VALUES ('wind-python', ?)", (str(path),))
        return str(path)

    def strategy_basis_references(self, config):
        key = BASIS_REFERENCE_PREFIX + ':'.join(basis_symbols(config))
        with self.connection() as con:
            return {name.removeprefix(key + ':'): json.loads(value) for name, value in con.execute(
                'SELECT key,value FROM preferences WHERE key IN (?,?)', (key + ':live', key + ':close'))}

    def save_strategy_basis(self, config, sample):
        key = BASIS_REFERENCE_PREFIX + ':'.join((*basis_symbols(config), sample['kind']))
        with self.connection(write=True, timeout=.05) as con:
            row = con.execute('SELECT value FROM preferences WHERE key=?', (key,)).fetchone()
            previous = json.loads(row[0]) if row else None
            if previous and basis_priority(previous) > basis_priority(sample):
                return previous
            if previous != sample:
                con.execute('INSERT OR REPLACE INTO preferences VALUES (?, ?)', (key, encode(sample)))
            return sample

    def closing_discount(self, etf):
        with self.connection() as con:
            row = con.execute('SELECT value FROM preferences WHERE key=?', (CLOSING_DISCOUNT_PREFIX + etf,)).fetchone()
            return json.loads(row[0]) if row else None

    def save_closing_discount(self, sample):
        sample = wind_discount(sample)
        if not sample or not sample['code'] or not closing_tick(sample['time'], quote_time(sample['time']).date().isoformat()):
            return None
        key = CLOSING_DISCOUNT_PREFIX + sample['code']
        with self.connection(write=True, timeout=.05) as con:
            row = con.execute('SELECT value FROM preferences WHERE key=?', (key,)).fetchone()
            previous = json.loads(row[0]) if row else None
            if previous and quote_time(previous['time']) > quote_time(sample['time']):
                return previous
            if previous != sample:
                con.execute('INSERT OR REPLACE INTO preferences VALUES (?, ?)', (key, encode(sample)))
            return sample

    def borrow_limits(self):
        with self.connection() as con:
            # When both spellings were saved by an older version, use the explicit exchange code.
            return {borrow_etf_code(key.removeprefix(BORROW_LIMIT_PREFIX)): json.loads(value)
                    for key, value in con.execute('SELECT key,value FROM preferences WHERE key GLOB ? ORDER BY length(key)',
                                                  (BORROW_LIMIT_PREFIX + '*',))}

    def set_borrow_limit(self, values, *, create=False):
        etf = borrow_etf_code(values.get('etf'))
        index = code(values.get('index'))
        if not re.fullmatch(r'[0-9]{6}(?:\.(?:SH|SZ))?', etf):
            raise ValueError('请填写六位 ETF 代码，例如 510500 或 510500.SH')
        if index and not re.fullmatch(r'[A-Z0-9]+(?:\.[A-Z0-9]+)?', index):
            raise ValueError('请填写有效的跟踪指数代码')
        value = values.get('limit')
        shares = '' if value is None else str(value).strip()
        provided = bool(shares)
        shares = shares.removesuffix('份').strip().replace('，', ',')
        if provided and not shares:
            raise ValueError('请填写可融券上限的整数份额')
        limit = number(shares, '可融券上限（份）', zero=True, integer=True)
        if create and limit is None:
            raise ValueError('请填写可融券上限')
        key = BORROW_LIMIT_PREFIX + etf
        bare = etf.partition('.')[0]
        legacy_key = BORROW_LIMIT_PREFIX + bare if borrow_etf_code(bare) == etf else key
        rule = None if limit is None else dict(index=index, limit=int(limit))
        with self.connection(write=True) as con:
            keys = key, legacy_key
            if create and con.execute('SELECT 1 FROM preferences WHERE key IN (?,?)', keys).fetchone():
                raise ValueError('该 ETF 已设置额度，请选择该行修改')
            con.execute('DELETE FROM preferences WHERE key IN (?,?)', keys)
            if rule is not None:
                con.execute('INSERT INTO preferences VALUES (?, ?)', (key, encode(rule)))
        return etf, rule

    @staticmethod
    def _set_recent(con, group_id):
        con.execute("INSERT OR REPLACE INTO preferences VALUES ('recent',?)", (str(group_id),))

    def open_group(self, group_id):
        with self.connection(write=True) as con:
            row = self._group_row(con, group_id)
            config = json.loads(row['config'])
            trades = [self._trade(row) for row in con.execute(
                'SELECT * FROM trades WHERE group_id=? AND deleted IS NULL ORDER BY id', (group_id,))]
            self._set_recent(con, group_id)
            return config, trades, self._quotes(con, group_id, config), json.loads(row['audit'] or 'null')

    @staticmethod
    def _group_row(con, group_id):
        row = con.execute('SELECT config,audit FROM groups WHERE id=? AND deleted IS NULL', (group_id,)).fetchone()
        if row is None:
            raise ValueError('找不到这个交易组，可能已在另一窗口删除')
        return row

    @staticmethod
    def _trade(row):
        return dict(json.loads(row['data']), id=row['id'], version=row['version'], updated=row['updated'])

    @staticmethod
    def _quotes(con, group_id, config):
        config = dict(config, index=group_index(config))
        marks = {(row['code'], row['kind']): json.loads(row['data']) for row in con.execute(
            'SELECT code,kind,data FROM marks WHERE group_id=?', (group_id,))}
        return {leg: next((marks[(config[leg], kind)] for kind in ('manual', 'local', 'excel')
                           if (config[leg], kind) in marks), None) for leg in LEGS}

    def group_quotes(self, group_id, config):
        with self.connection() as con:
            return self._quotes(con, group_id, config)

    def closing_marks(self, group_id):
        with self.connection() as con:
            return self._closing_marks(con, group_id)

    @staticmethod
    def _closing_marks(con, group_id):
        return {row['code']: json.loads(row['data']) for row in con.execute(
            "SELECT code,data FROM marks WHERE group_id=? AND kind='local'", (group_id,))}

    def create(self, values):
        config = group_config(values)
        with self.connection(write=True) as con:
            group_id = self._insert_group(con, config)
            self._set_recent(con, group_id)
            return group_id

    @staticmethod
    def _insert_group(con, config, import_key=None, audit=None):
        return con.execute('INSERT INTO groups(config,created,import_key,audit) VALUES (?,?,?,?)',
                           (encode(config), now().isoformat(), import_key, encode(audit) if audit else None)).lastrowid

    def update_plan(self, group_id, values):
        plan = plan_config(values)
        with self.connection(write=True) as con:
            row = self._group_row(con, group_id)
            con.execute('UPDATE groups SET config=? WHERE id=?', (encode(dict(json.loads(row[0]), **plan)), group_id))

    def rename_group(self, group_id, name):
        name = str(name or '').strip()
        if not name or '\n' in name or '\r' in name:
            raise ValueError('请填写一行交易组名称')
        with self.connection(write=True) as con:
            row = self._group_row(con, group_id)
            con.execute('UPDATE groups SET config=? WHERE id=?', (encode(dict(json.loads(row[0]), name=name)), group_id))
        return name

    def update_group(self, group_id, values, *, expected=None):
        changes = {key: values[key] for key in GROUP_EDIT_FIELDS if key in values}
        with self.connection(write=True) as con:
            current = json.loads(self._group_row(con, group_id)['config'])
            if expected and any(current[key] != expected[key] for key in GROUP_EDIT_FIELDS):
                raise ValueError('交易组已由另一窗口修改，请重开该组后再编辑')
            values = dict(current, **changes)
            default_name = f"{current['etf']} / {current['futures']}"
            if values['name'] == current['name'] == default_name:
                values['name'] = ''
            validated = group_config(values)
            config = dict(current, **{key: validated[key] for key in GROUP_EDIT_FIELDS})
            if any(str(config[key]) != str(current[key]) for key in TRADED_FIELDS) and con.execute('''
                SELECT 1 FROM trades WHERE group_id=? AND deleted IS NULL
                AND json_extract(data, '$.status')='posted' LIMIT 1''', (group_id,)).fetchone():
                raise ValueError('组内已有入账成交，ETF、期货合约和乘数已锁定')
            obsolete = {current['etf'], current['futures'], group_index(current)} - {
                config['etf'], config['futures'], group_index(config)}
            con.executemany('DELETE FROM marks WHERE group_id=? AND code=?',
                            ((group_id, symbol) for symbol in obsolete))
            con.execute('UPDATE groups SET config=? WHERE id=?', (encode(config), group_id))
            return config

    def delete_group(self, group_id):
        with self.connection(write=True) as con:
            self._group_row(con, group_id)
            con.execute('UPDATE groups SET deleted=? WHERE id=?', (now().isoformat(), group_id))
            con.execute("DELETE FROM preferences WHERE key='recent' AND value=?", (str(group_id),))

    @staticmethod
    def _insert_trade(con, group_id, data, *, version=1, updated=None):
        return con.execute('INSERT INTO trades(group_id,data,updated,version) VALUES (?,?,?,?)',
                           (group_id, encode(data), updated or now().isoformat(), version)).lastrowid

    def save_trade(self, group_id, values, status, *, trade_id=None, version=None, reason='', expected=None, snapshot=None):
        with self.connection(write=True) as con:
            current = json.loads(self._group_row(con, group_id)['config'])
            if expected and any(current[key] != expected[key] for key in TRADED_FIELDS):
                raise ValueError('标的或乘数已由另一窗口修改，请重开该组后再保存成交')
            saved = now().isoformat(timespec='seconds')
            data = trade_data(dict(values, time=str(values.get('time') or '').strip() or saved), status)
            evidence = clean_snapshot(snapshot, data['time'], etf_code=current['etf']) if status == 'posted' else {}
            if expected and current['index'] != expected['index'] and evidence:
                raise ValueError('跟踪指数已由另一窗口修改，请重开该组后再保存成交')
            if evidence:
                data['trade_snapshot'] = evidence
            if trade_id is None:
                return self._insert_trade(con, group_id, data, updated=saved)
            row = con.execute('SELECT * FROM trades WHERE id=? AND group_id=? AND deleted IS NULL',
                              (trade_id, group_id)).fetchone()
            if row is None or row['version'] != version:
                raise ValueError('这笔成交已由另一窗口修改，请重开该组后再更正')
            old = json.loads(row['data'])
            if old['time'] == data['time'] and old.get('trade_snapshot'):
                data['trade_snapshot'] = old['trade_snapshot']
            if old['status'] == 'posted':
                if status != 'posted' or not reason.strip():
                    raise ValueError('更正已入账成交时请填写原因')
                con.execute('INSERT INTO revisions VALUES (?,?,?,?,?)',
                            (trade_id, version, row['data'], row['updated'], reason.strip()))
            for key in ('origin', 'import_origin', 'pair', 'pair_lots', 'source_status', 'entry_type'):
                if key in old:
                    data[key] = old[key]
            con.execute('UPDATE trades SET data=?, version=version+1, updated=? WHERE id=?',
                        (encode(data), saved, trade_id))
            return trade_id

    def delete_trade(self, group_id, trade_id, version):
        with self.connection(write=True) as con:
            config = json.loads(self._group_row(con, group_id)['config'])
            deleted = encode(dict(time=now().isoformat(), config=config))
            updated = con.execute('''UPDATE trades SET deleted=? WHERE id=? AND group_id=?
                                     AND version=? AND deleted IS NULL''', (deleted, trade_id, group_id, version))
            if not updated.rowcount:
                raise ValueError('这笔流水已由另一窗口修改或删除，请重开该组后再操作')

    def revisions(self, group_id, trade_id):
        with self.connection() as con:
            return [dict(json.loads(row['data']), version=row['version'], reason=row['reason'], updated=row['updated'])
                    for row in con.execute('''SELECT r.* FROM revisions r JOIN trades t ON t.id=r.trade_id
                    JOIN groups g ON g.id=t.group_id WHERE t.group_id=? AND t.id=?
                    AND t.deleted IS NULL AND g.deleted IS NULL ORDER BY r.version''', (group_id, trade_id))]

    @staticmethod
    def _save_marks(con, group_id, marks, kind):
        for mark in marks:
            con.execute('INSERT OR REPLACE INTO marks VALUES (?,?,?,?)',
                        (group_id, mark['code'], kind, encode(dict(mark, kind=kind))))

    def set_marks(self, group_id, marks, kind, *, clear=()):
        with self.connection(write=True) as con:
            allowed = json.loads(self._group_row(con, group_id)['config'])
            symbols = {allowed['etf'], allowed['futures'], group_index(allowed)} - {''}
            if (set(clear) | {mark['code'] for mark in marks}) - symbols:
                raise ValueError('估值代码与当前组不符')
            for symbol in clear:
                con.execute('DELETE FROM marks WHERE group_id=? AND code=? AND kind=?', (group_id, symbol, kind))
            for mark in marks:
                if number(mark['price'], '估值价') is None:
                    raise ValueError('请填写估值价')
            if kind == 'local':
                from .quotes import newer_closes
                marks = newer_closes(marks, self._closing_marks(con, group_id))
            self._save_marks(con, group_id, marks, kind)

    def exchange_groups(self, group_id=None):
        with self.connection() as con:
            con.execute('BEGIN')
            query = 'SELECT id,config FROM groups WHERE deleted IS NULL'
            selected = con.execute(query + ' AND id=?', (group_id,)) if group_id else con.execute(query + ' ORDER BY id')
            groups = []
            for row in selected:
                key = row['id']
                trades = [self._trade(trade) for trade in con.execute(
                    'SELECT * FROM trades WHERE group_id=? AND deleted IS NULL ORDER BY id', (key,))]
                marks = [json.loads(mark['data']) for mark in con.execute(
                    'SELECT data FROM marks WHERE group_id=? ORDER BY code,kind', (key,))]
                revisions = [dict(json.loads(r['data']), id=r['trade_id'], version=r['version'],
                                  updated=r['updated'], reason=r['reason']) for r in con.execute('''
                    SELECT r.* FROM revisions r JOIN trades t ON t.id=r.trade_id
                    WHERE t.group_id=? AND t.deleted IS NULL ORDER BY r.trade_id,r.version''', (key,))]
                groups.append(dict(id=key, config=json.loads(row['config']), trades=trades, marks=marks, revisions=revisions))
            return groups

    def import_groups(self, previews):
        added, skipped = [], 0
        with self.connection(write=True) as con:
            for group in previews:
                if con.execute('SELECT 1 FROM groups WHERE import_key=? AND deleted IS NULL', (group.key,)).fetchone():
                    skipped += 1
                    continue
                con.execute('UPDATE groups SET import_key=NULL WHERE import_key=? AND deleted IS NOT NULL', (group.key,))
                group_id = self._insert_group(con, group.config, group.key, group.audit)
                for order, trade in enumerate(group.trades, 1):
                    data = dict(trade)
                    trade_id = self._insert_trade(con, group_id, data, version=data.pop('version', 1),
                                                  updated=data.pop('updated', None))
                    for revision in (group.revisions or {}).get(order, ()):
                        data = dict(revision)
                        version, updated, reason = (data.pop(key) for key in ('version', 'updated', 'reason'))
                        con.execute('INSERT INTO revisions VALUES (?,?,?,?,?)', (
                            trade_id, version, encode(data), updated, reason))
                if group.marks is None:
                    self._save_marks(con, group_id, group.quotes.values(), 'excel')
                else:
                    for mark in group.marks:
                        self._save_marks(con, group_id, [mark], mark['kind'])
                added.append(group_id)
            if added:
                self._set_recent(con, added[0])
        return added, skipped
