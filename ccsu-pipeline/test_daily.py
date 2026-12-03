import asyncio
from datetime import datetime,timedelta
from pathlib import Path
import tempfile
import unittest

from ccsu_pipeline.common import IST,read_json
from ccsu_pipeline.daily import collect_with_retries,failure_kind
from ccsu_pipeline.adapters import collect_one

def result(key,status='collected',kind=None):
    return {'publication':key,'status':status,'failure_kind':kind,'pages':[{'page':1}] if status=='collected' else []}

class DailyTests(unittest.TestCase):
    def run_collection(self,collector,**kw):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'status.json'
            value=asyncio.run(collect_with_retries(collector,['a','b'],'2026-10-21',path,retry_delay=0,**kw))
            return value,read_json(path)

    def test_late_edition_retried_without_refetching_success(self):
        calls=[]
        async def collect(key):
            calls.append(key)
            return result(key,'collection_failed','edition_unavailable') if key=='b' and calls.count('b')==1 else result(key)
        values,state=self.run_collection(collect)
        self.assertEqual(calls.count('a'),1)
        self.assertEqual(calls.count('b'),2)
        self.assertTrue(all(v['status']=='collected' for v in values))
        self.assertEqual(len(state['attempts']),3)

    def test_expired_or_denied_access_never_retried(self):
        calls=[]
        async def collect(key):calls.append(key);return result(key,'collection_failed','access_required')
        values,state=self.run_collection(collect)
        self.assertEqual(len(calls),2)
        self.assertTrue(all(v['status']=='collection_failed' for v in values))

    def test_unknown_adapter_error_never_retried(self):
        calls=[]
        async def collect(key):calls.append(key);return result(key,'collection_failed','adapter_error')
        self.run_collection(collect)
        self.assertEqual(len(calls),2)

    def test_unavailable_edition_retry_limit_is_bounded(self):
        calls=[]
        async def collect(key):calls.append(key);return result(key,'collection_failed','edition_unavailable')
        values,state=self.run_collection(collect,max_attempts=3)
        self.assertEqual(len(calls),6)
        self.assertTrue(all(v['status']=='collection_failed' for v in values))

    def test_deadline_stops_wait_but_allows_first_attempt(self):
        now=datetime(2026,10,21,6,40,tzinfo=IST);calls=[]
        async def collect(key):calls.append(key);return result(key,'collection_failed','edition_unavailable')
        _,state=self.run_collection(collect,now=lambda:now,cutoff=now-timedelta(minutes=1))
        self.assertEqual(len(calls),2)
        self.assertEqual(state['stop_reason'],'retry_cutoff_reached')

    def test_failure_classification(self):
        self.assertEqual(failure_kind(PermissionError('Publisher denied access (403)')),'access_required')
        self.assertEqual(failure_kind(RuntimeError('Amar Ujala saved session required')),'access_required')
        self.assertEqual(failure_kind(RuntimeError('Edition date mismatch: requested 2026-10-21, got 2026-10-20')),'edition_unavailable')
        self.assertEqual(failure_kind(RuntimeError('Publisher temporarily unavailable (503)')),'temporary_failure')
        self.assertEqual(failure_kind(RuntimeError('Unexpected Janwani page')),'adapter_error')

    def test_retry_limits_reject_invalid_configuration(self):
        async def collect(key):return result(key)
        for attempts in (0,7):
            with self.assertRaises(ValueError):self.run_collection(collect,max_attempts=attempts)

    def test_corrupt_session_is_contained_as_publisher_access_failure(self):
        class Browser:
            async def new_context(self,**kw):raise AssertionError('Corrupt session must be rejected before browser context creation')
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);state=root/'session.json';state.write_text('{bad json')
            value=asyncio.run(collect_one(Browser(),'hindustan','2026-10-21',root,{'states':{'hindustan':str(state)}},False))
            self.assertEqual(value['status'],'collection_failed')
            self.assertEqual(value['failure_kind'],'access_required')
            self.assertEqual(value['pages'],[])

    def test_missing_required_session_is_contained_without_browser_requests(self):
        class Browser:
            async def new_context(self,**kw):raise AssertionError('Missing required session must stop before network activity')
        with tempfile.TemporaryDirectory() as folder:
            value=asyncio.run(collect_one(Browser(),'amarujala','2026-10-21',Path(folder),{'states':{}},False))
            self.assertEqual(value['failure_kind'],'access_required')
            self.assertEqual(value['pages'],[])

if __name__=='__main__':unittest.main()
