from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import numpy as np
import pandas as pd

from dashboard.marketdata import ddb_source_check as check

NOW = datetime.fromisoformat('2026-11-30T11:35:00+08:00')
TARGET = '2026-11-27'


class SourceCheckTests(unittest.TestCase):
    def test_three_sources_report_date_controls_and_account_max(self):
        class Session:
            def __init__(self):
                self.log = []

            def upload(self, values):
                if 'sourceCheckName' in values:
                    self.table = values['sourceCheckName']
                else:
                    self.log.append(('filters', str(values['overviewDate']), values['overviewCodes']))

            def run(self, script):
                self.log.append(script)
                if script.startswith('sourceCheckTable ='):
                    return None
                if script.startswith('exec max'):
                    if self.table == 'aindexeodprices' and '>=' in script:
                        return None
                    return np.array(['2026-08-01' if self.table == 'aindexeodprices' else '2026-11-27'],
                                    dtype='datetime64[D]')
                if script.startswith('select top'):
                    return pd.DataFrame(dict(symbol=['510300', 'drop; secret']))
                if 'overviewDate' in script:
                    return np.array([0])
                if ' in [' in script:
                    return 1 if self.table == 'cindexfutureseodprices' else 0
                return pd.DataFrame([[0 if self.table == 'aindexeodprices' else 84]])

        session = Session()
        client = Mock(session=session)
        factory = Mock(return_value=client)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / 'profile.json'
            profile.write_text('{"protected":{"canary":"PRIVATE_PROFILE"}}',encoding='utf8')
            ref = root / 'reference.json'
            ref.write_text(json.dumps(dict(schema_version='cn_index_reference_v1',aliases=[],contracts=[
                dict(instrument_id='IF2612.CFE',known_at='2026-11-25T02:00:00Z',
                     listing_date='2026-07-20',expiry_date='2026-12-18')])),encoding='utf8')
            config = dict(history_connection_file=str(profile), reference_file=str(ref),
                          history_ddb_host='test.example',history_ddb_port=8904)
            result = check.run_check(config,root,target=TARGET,now=NOW,
                                     direct_factory=factory,use_current_route=True)
            self.assertFalse((root / 'overview_daily').exists())
        factory.assert_called_once_with(profile,endpoint=dict(host='test.example',port=8904,source='app_setting'))
        client.close.assert_called_once()
        self.assertTrue(result['authenticated'])
        self.assertEqual(result['state'],'complete')
        index, future, etf=result['tables']
        self.assertEqual(index['database'],'dfs://ods_pkey_y_wind')
        self.assertEqual(future['database'],'dfs://ods_pkey_wind')
        self.assertEqual(etf['database'],'dfs://ods_pkey_y_wind')
        self.assertEqual(index['latest_visible_trade_date'],'2026-08-01')
        self.assertEqual([c['day'] for c in index['cases']],['2026-11-26',TARGET])
        self.assertEqual(index['cases'][0]['finding'],'date_empty_for_account')
        self.assertEqual(future['cases'][0]['finding'],'uploaded_filter_mismatch')
        self.assertEqual(future['cases'][0]['codes'],['IF2612.CFE'])
        self.assertEqual(etf['cases'][1]['finding'],'codes_absent_for_account_date')
        self.assertEqual(etf['cases'][1]['sample_source_codes'],['510300'])
        self.assertNotIn('PRIVATE_PROFILE',json.dumps(result))
        for command in session.log:
            if isinstance(command,str):
                self.assertTrue(command.startswith(('sourceCheckTable = loadTable','exec count','exec max','select top 5')))

    def test_source_check_tracks_both_databases_across_the_cutover(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan,_=check.case_plan({},Path(tmp),'2026-11-10')
        by_asset={}
        for asset,source,dates in plan:
            by_asset.setdefault(asset,[]).append((source['db'],list(dates)))
        self.assertEqual(by_asset['index'],[
            ('dfs://ods_tsdb_m_wind',['2026-11-09']),
            ('dfs://ods_pkey_y_wind',['2026-11-10']),
        ])
        self.assertEqual(by_asset['future'],[
            ('dfs://ods_tsdb_y_wind',['2026-11-09']),
            ('dfs://ods_pkey_wind',['2026-11-10']),
        ])
        self.assertEqual(by_asset['etf'],[
            ('dfs://ods_tsdb_y_wind',['2026-11-09']),
            ('dfs://ods_pkey_y_wind',['2026-11-10']),
        ])

    def test_permission_error_is_not_an_empty_result_and_does_not_stop_other_tables(self):
        session = Mock()
        session.run.side_effect = [PermissionError('PRIVATE_TOKEN'),None,0,0,np.datetime64('2026-11-20','D')]
        client = Mock(session=session)
        result = dict(target=TARGET,tables=[])
        check.inspect_sources(client,[('first',dict(db='dfs://test',table='one'),{TARGET:['a']}),
            ('second',dict(db='dfs://test',table='two'),{TARGET:['b']})],result,stop=lambda:False)
        first, second = result['tables']
        self.assertEqual(first['errors']['bound']['reason'],'permission')
        self.assertNotIn('latest_visible_trade_date',first)
        self.assertEqual(second['cases'][0]['date_rows'],0)
        self.assertEqual(second['latest_visible_trade_date'],'2026-11-20')
        self.assertNotIn('PRIVATE_TOKEN',json.dumps(result))

    def test_cooperative_stop_keeps_completed_evidence(self):
        client = Mock()
        client.session.run.side_effect = [None,1]
        result = dict(target=TARGET,tables=[])
        stop = iter([False,False,True])
        with self.assertRaisesRegex(check.CheckStopped,'cancelled'):
            check.inspect_sources(client,[('test',dict(db='dfs://test',table='one'),{TARGET:['a']})],
                                  result,stop=lambda:next(stop))
        self.assertEqual(result['tables'][0]['cases'][0]['date_rows'],1)
        self.assertNotIn('date_and_code_rows',result['tables'][0]['cases'][0])


if __name__ == '__main__':
    unittest.main()
