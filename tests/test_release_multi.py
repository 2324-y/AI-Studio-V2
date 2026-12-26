import unittest
from pathlib import Path
import json
from tempfile import TemporaryDirectory
from barlink_studio.host_checks import Stopped
from barlink_studio.manual import settle
from barlink_studio.closure import Isolation
from live_batch import view
from live_reject import rejected
from station import previous


class MultiTests(unittest.TestCase):
    def setUp(self):
        self.frozen = dict(versions=[dict(id='audio', i=0), dict(id='other', i=0),
                                     dict(id='a', i=1), dict(id='b', i=2)])
        self.goal = dict(number=2, voice='audio', plan='out', pool=['a'])

    def test_narrow_pool(self):
        item = view(self.frozen, self.goal)
        self.assertEqual(item['target'], 'out')
        self.assertEqual([v['id'] for v in item['versions']], ['audio', 'a'])
        self.assertEqual(len(self.frozen['versions']), 4)

    def test_missing_source(self):
        with self.assertRaises(Stopped):
            view(self.frozen, dict(self.goal, pool=['c']))

    def test_voice_in_pool(self):
        with self.assertRaises(Stopped):
            view(self.frozen, dict(self.goal, pool=['other']))

    def test_reject_real_peak(self):
        self.assertTrue(rejected(-.7))
        self.assertFalse(rejected(-1))
        self.assertFalse(rejected(-6.1))

    def test_no_invented_peak_failure(self):
        for v in (True, None, float('nan'), float('inf'), '-0.7'):
            self.assertFalse(rejected(v))

    def test_control_history(self):
        with TemporaryDirectory() as d:
            p = Path(d)
            self.assertIsNone(previous(p, False))
            with self.assertRaises(Stopped):
                previous(p, True)
            for i,code in enumerate([0,78]):
                slot=p/f'service-{i}'
                slot.mkdir()
                (slot/'ready.json').write_text('{}')
                (slot/'exit.json').write_text(json.dumps(dict(observed=i,code=code)))
            with self.assertRaises(Stopped):
                previous(p, False)
            self.assertEqual(previous(p, True)['code'], 78)

    def test_preserve_only_untouched_queue(self):
        class DB:
            def __init__(self,dirty):
                self.dirty=dirty
            def execute(self,sql,*_):
                if not sql.strip().startswith('SELECT'):
                    raise AssertionError('queued rows must not be rewritten')
                self.sql=sql
                return self
            def fetchall(self):
                return [('batch','QUEUED')] if 'FROM studio.batches' in self.sql else []
            def fetchone(self):
                return (1,) if self.dirty else None
        safety=Isolation(True,True,True,True,True)
        settle(DB(False),safety,{},True)
        with self.assertRaises(Stopped):
            settle(DB(True),safety,{},True)
        with self.assertRaises(Stopped):
            settle(DB(False),safety,{},False)
