import json
from pathlib import Path
import tempfile
import unittest
from PIL import Image
import asyncio

import pymupdf
from ccsu_pipeline.adapters import jagran_regions,janwani_regions,janwani_page_url,validate_janwani_html,janwani
from ccsu_pipeline.common import aliases_in,require_date,validate_pages
from ccsu_pipeline.engine import apply_decision,checked_crop,propose_region,summarize,scan_page,janwani_crop_box
from ccsu_pipeline.__main__ import run_lock
from ccsu_pipeline.selection import load_policy,make_assessment

class PipelineTests(unittest.TestCase):
    @staticmethod
    def janwani_html(date='2026-10-16',page=2,total=12,image_date='16102026'):
        return f'''<input id="pgdate1" value="{date}"><input id="edcode" value="71">
        <input id="pgnum" value="{page}"><input id="totalpages" value="{total}">
        <img usemap="#paper" src="epaperimages/{image_date}/{image_date}-md-hr-{page}.jpg">'''

    def test_janwani_archive_route_selects_requested_date_and_page(self):
        self.assertEqual(janwani_page_url('2026-10-16',2),'http://janwani.in/epaper_1_2_71_2026-10-16_a.html')
        validate_janwani_html(self.janwani_html(),'2026-10-16',2)

    def test_janwani_zero_page_archive_is_unavailable(self):
        with self.assertRaisesRegex(RuntimeError,'edition unavailable.*zero pages'):
            validate_janwani_html(self.janwani_html(total=0),'2026-10-16',2)

    def test_janwani_correct_date_field_does_not_hide_stale_image(self):
        with self.assertRaisesRegex(RuntimeError,'image date differs'):
            validate_janwani_html(self.janwani_html(image_date='20102026'),'2026-10-16',2)

    def test_janwani_cached_wrong_page_rejected(self):
        with self.assertRaisesRegex(RuntimeError,'Unexpected Janwani page'):
            validate_janwani_html(self.janwani_html(page=1),'2026-10-16',2)

    def test_janwani_empty_edition_stops_before_asset_requests(self):
        class Response:
            async def text(inner):return self.janwani_html(page=1,total=0)
        class Viewer:
            def __init__(inner):inner.urls=[]
            async def get(inner,url):inner.urls.append(url);return Response()
        fetch=Viewer()
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(RuntimeError,'edition unavailable'):
                asyncio.run(janwani(None,fetch,Path(folder),'2026-10-16',False,{}))
            self.assertFalse((Path(folder)/'page-01.html').exists())
        self.assertEqual(fetch.urls,[janwani_page_url('2026-10-16',1)])

    def test_stale_date_rejected(self):
        with self.assertRaises(RuntimeError):require_date('2026-10-20','2026-10-21')

    def test_iso_datetime_date_accepted(self):
        require_date('2026-10-21T00:00:00Z','2026-10-21')

    def test_missing_and_duplicate_pages_rejected(self):
        for pages in ([{'page':1}],[{'page':1},{'page':1}]):
            with self.assertRaises(RuntimeError):validate_pages(pages,2)

    def test_hindi_short_form_matches(self):
        self.assertIn('चौधरी चरण सिंह विवि',aliases_in('चौधरी चरण सिंह विवि में आज परीक्षा'))

    def test_other_university_is_not_ccsu(self):
        self.assertEqual(aliases_in('दिल्ली विश्वविद्यालय में परीक्षा'),[])

    def test_generic_and_person_names_do_not_match_institution(self):
        for text in ['University of Sydney research', 'IIT university course',
                     'जौहर विश्वविद्यालय', 'सुभारती यूनिवर्सिटी',
                     'CCS stadium', 'पिता चरण सिंह', 'पूर्व प्रधानमंत्री चौधरी चरण सिंह पुरस्कार']:
            with self.subTest(text=text):self.assertEqual(aliases_in(text),[])

    def test_explicit_ccsu_variants_match(self):
        for text in ['C. C. S. U. admissions', 'CCS University forms',
                     'सी सी एस यू परीक्षा', 'चौ. चरण सिंह विवि प्रवेश']:
            with self.subTest(text=text):self.assertTrue(aliases_in(text))

    def test_generic_ocr_mentions_cannot_create_candidates(self):
        class GenericOCR:
            async def recognize(self,path,cache):
                return {'text':'University Charan Singh','confidence':90,'tsv':
                    'level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n'
                    '5\t1\t1\t1\t1\t1\t20\t20\t50\t12\t90\tUniversity\n'}
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);cache=root/'cache';cache.mkdir();out=root/'2026-10-22'/'jagran';out.mkdir(parents=True)
            doc=pymupdf.open();doc.new_page(width=200,height=300);doc.save(cache/'page.pdf');doc.close()
            item={'page':1,'section':'main','pdf':'page.pdf','regions':[],'source_url':'https://example.test/page'}
            record,clips=asyncio.run(scan_page('jagran',item,cache,out,GenericOCR(),{}))
            self.assertGreater(record['generic_mentions'],0)
            self.assertEqual(clips,[])
            self.assertEqual(record['candidate_search']['id'],'explicit-ccsu-only')

    def test_cached_generic_stories_are_filtered_again(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);cache=root/'cache';cache.mkdir();out=root/'2026-10-22'/'hindustan';out.mkdir(parents=True)
            doc=pymupdf.open();doc.new_page(width=200,height=300);doc.save(cache/'page.pdf');doc.close()
            candidates=[{'id':'other','text':'University of Sydney','aliases':['University'],'bbox_points':[10,20,80,100]},
                        {'id':'ccsu','text':'CCSU admission forms','aliases':['University'],'bbox_points':[10,110,80,200]}]
            item={'page':1,'section':'main','pdf':'page.pdf','regions':[],'source_url':'https://example.test/page',
                  'text_search':True,'articles_checked':2,'candidates':candidates}
            record,clips=asyncio.run(scan_page('hindustan',item,cache,out,None,{}))
            self.assertEqual(len(clips),1)
            self.assertEqual(clips[0]['aliases'],['CCSU'])
            self.assertTrue(clips[0]['semantic_match'])

    def test_janwani_headline_and_body_are_joined(self):
        markup="<area coords='10,20,100,40' onclick=\"show_pophead('12','345','4')\"><area coords='10,40,100,200' onclick=\"show_pop('12','345','1')\">"
        r=janwani_regions(markup,1320)
        self.assertEqual(len(r),1)
        self.assertEqual(r[0]['bbox_points'],[20,40,200,400])

    def test_jagran_separate_headline_is_joined(self):
        markup="<area onclick=\"show_pop('a','h','1')\" onmouseover=\"borderit(this,'black','x',1,2,1,3)\"><area onclick=\"show_pop('a','b','1')\" onmouseover=\"borderit(this,'black','x',2.02,6,1,3)\">"
        r=jagran_regions({'fullxml_json':{'page':{'page_map_large':markup}}})
        self.assertEqual(len(r),1)
        self.assertEqual(r[0]['bbox_points'],[72,72,216,432])

    def test_janwani_title_glyphs_above_map_are_preserved(self):
        box=[682.512,757.144,943.597,1465.44]
        title=[{'bbox':[680,752.8,900.8,768.8]}]
        crop=janwani_crop_box(box,title)
        self.assertLessEqual(crop[0],680)
        self.assertLessEqual(crop[1],749.8)
        self.assertGreater(crop[2],943.597)

    def test_amar_proposal_requires_boundary_review(self):
        span={'words':[{'bbox':[5,5,20,10],'confidence':90}]}
        region=propose_region(span,[{'id':'one','region_type':'proposal','bbox_points':[0,0,30,30]}],pymupdf.Rect(0,0,200,200))
        self.assertTrue(region['layout_review_required'])
        self.assertEqual(region['layout_method'],'ocr_block_proposal')

    def test_changed_source_invalidates_approval(self):
        c={'source_sha256':'new'}
        self.assertEqual(apply_decision(c,{'decision':'accept','source_sha256':'old'}),'pending_review')

    def test_no_decision_means_not_approved(self):
        self.assertEqual(apply_decision({'source_sha256':'a'},None),'pending_review')

    def test_reviewed_source_can_be_approved(self):
        decision={'decision':'accept','source_sha256':'a','bbox_points':[0,0,20,20]}
        decision['selection_review']=make_assessment(load_policy(),decision,sentiment='positive',relevance='direct_ccsu',
            category='research',adverse_context='none',evidence='CCSU faculty published a new research result; full source article checked.',complete_article_checked=True)
        self.assertEqual(apply_decision({'source_sha256':'a'},decision),'approved')

    def test_approval_without_reviewed_bounds_is_not_applied(self):
        self.assertEqual(apply_decision({'source_sha256':'a'},{'decision':'accept','source_sha256':'a'}),'pending_review')

    def test_invalid_crop_rejected(self):
        for box in ([0,0,0,30],[300,300,400,400],[20,20,10,10]):
            with self.assertRaises(ValueError):checked_crop(box,pymupdf.Rect(0,0,200,200))

    def test_incomplete_newspaper_blocks_complete_batch(self):
        report={'publication':'janwani','name':'Janwani','status':'incomplete','expected_pages':0,'pages':[],'articles':[],
                'counts':{'approved':0,'excluded':0,'pending_review':0}}
        with tempfile.TemporaryDirectory() as folder:
            result=summarize([report],Path(folder),'2026-10-21')
            self.assertFalse(result['delivery_allowed'])

    def test_complete_paper_cannot_hide_missing_paper(self):
        complete={'publication':'jagran','name':'Jagran','status':'complete','expected_pages':1,
                  'pages':[{'status':'processed'}],'articles':[],
                  'counts':{'approved':0,'excluded':0,'pending_review':0}}
        missing={'publication':'inext','name':'iNext','status':'incomplete','expected_pages':0,
                 'pages':[],'articles':[],'error':'Publisher resource unavailable (404)',
                 'counts':{'approved':0,'excluded':0,'pending_review':0}}
        with tempfile.TemporaryDirectory() as folder:
            result=summarize([complete,missing],Path(folder),'2026-10-27')
            self.assertEqual(result['status'],'complete')
            self.assertTrue(result['delivery_allowed'])

    def test_selected_publications_never_allow_complete_delivery(self):
        report={'publication':'jagran','name':'Jagran','status':'complete','expected_pages':1,
                'pages':[{'status':'processed'}],'articles':[],'counts':{'approved':0,'excluded':0,'pending_review':0}}
        with tempfile.TemporaryDirectory() as folder:
            result=summarize([report],Path(folder),'2026-10-21',full_scope=False)
            self.assertFalse(result['delivery_allowed'])
            self.assertIn('Delivery allowed: False',(Path(folder)/'report.html').read_text(encoding='utf-8'))

    def test_duplicate_run_prevented(self):
        with tempfile.TemporaryDirectory() as folder:
            with run_lock(Path(folder),'2026-10-21'):
                with self.assertRaises(RuntimeError):
                    with run_lock(Path(folder),'2026-10-21'):pass
            self.assertFalse((Path(folder)/'locks/2026-10-21.lock').exists())

    def test_webp_served_with_jpg_name_and_empty_ocr_needs_review(self):
        class EmptyOCR:
            async def recognize(self,path,cache):
                return {'text':'','confidence':0,'tsv':''}
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);cache=root/'cache';cache.mkdir();out=root/'2026-10-21'/'amarujala';out.mkdir(parents=True)
            Image.new('RGB',(300,450),'white').save(cache/'main-01.jpg',format='WEBP')
            item={'page':1,'section':'main','image':'main-01.jpg','regions':[],'source_url':'https://example.test/page'}
            record,clips=asyncio.run(scan_page('amarujala',item,cache,out,EmptyOCR(),{}))
            self.assertEqual(record['status'],'processed')
            self.assertTrue(record['page_review_required'])
            self.assertTrue((cache/'main-01-original-pixels.png').exists())
            self.assertEqual(clips,[])

if __name__=='__main__':unittest.main()
