import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ccsu_pipeline import engine


class PrewarmTests(unittest.TestCase):
    def run_prewarm(self, recs, fail_on=None):
        calls = []

        async def fake_scan_page(key, item, cache, out, ocr, decisions, policy=None, boundaries=None, additions=None):
            if fail_on and (key, item['page']) == fail_on:
                raise RuntimeError('ocr broke')
            calls.append((key, item['page'], str(cache.name)))
            return {}, []

        class FakeOCR:
            def __init__(self, *a, **k): pass
            async def close(self): pass

        async def go():
            with tempfile.TemporaryDirectory() as d:
                out = Path(d) / 'runs' / '2026-11-18'; out.mkdir(parents=True)
                pw = engine.OcrPrewarm(Path(d) / 'cache', out, {'ocr_workers': 2})
                with mock.patch.object(engine, 'scan_page', fake_scan_page), mock.patch.object(engine, 'OCR', FakeOCR):
                    pw.start()
                    for r in recs:
                        pw.submit(r)
                    await asyncio.sleep(2.5)
                    await pw.finish()
                self.assertFalse((out / '.prewarm').exists())
                return pw

        pw = asyncio.run(go())
        return pw, sorted(calls)

    def test_pages_of_collected_papers_are_read_early(self):
        recs = [{'publication': 'jagran', 'status': 'collected', 'pages': [{'page': 1, 'section': 'main'}, {'page': 2, 'section': 'main'}]},
                {'publication': 'inext', 'status': 'collected', 'pages': [{'page': 1, 'section': 'main'}]}]
        pw, calls = self.run_prewarm(recs)
        self.assertEqual([(k, p) for k, p, _ in calls], [('inext', 1), ('jagran', 1), ('jagran', 2)])
        self.assertEqual({d for _, _, d in calls}, {'2026-11-18'})

    def test_failed_or_empty_collections_and_repeats_are_ignored(self):
        recs = [{'publication': 'a', 'status': 'collection_failed', 'pages': [{'page': 1, 'section': 'main'}]},
                {'publication': 'b', 'status': 'collected', 'pages': []},
                {'publication': 'c', 'status': 'collected', 'pages': [{'page': 1, 'section': 'main'}]},
                {'publication': 'c', 'status': 'collected', 'pages': [{'page': 1, 'section': 'main'}]}]
        pw, calls = self.run_prewarm(recs)
        self.assertEqual([(k, p) for k, p, _ in calls], [('c', 1)])

    def test_an_ocr_error_never_stops_the_others(self):
        recs = [{'publication': 'x', 'status': 'collected', 'pages': [{'page': 1, 'section': 'main'}, {'page': 2, 'section': 'main'}]}]
        pw, calls = self.run_prewarm(recs, fail_on=('x', 1))
        self.assertEqual([(k, p) for k, p, _ in calls], [('x', 2)])


if __name__ == '__main__':
    unittest.main()
