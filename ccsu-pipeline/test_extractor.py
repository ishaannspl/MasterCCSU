import unittest
from datetime import datetime
from ccsu_pipeline.vendor.inext_extract import classify, discover, edition_url
from ccsu_pipeline.vendor.inext_daily import keyword_spans, containing_region, page_metadata, words_from_tsv


class ExtractorTests(unittest.TestCase):
    def test_hindi_and_spacing(self):
        status, hits = classify('मेरठ: सी सी एस यू में परीक्षा।', 80)
        self.assertEqual(status, 'matched')
        self.assertIn('सीसीएसयू', hits)

    def test_other_university_is_not_ccsu(self):
        self.assertEqual(classify('दिल्ली विश्वविद्यालय में प्रवेश', 80)[0], 'review')

    def test_low_quality_match_requires_review(self):
        self.assertEqual(classify('CCSU', 20)[0], 'review')

    def test_unrelated_clear_text(self):
        self.assertEqual(classify('नगर निगम ने सड़क मरम्मत का कार्य पूरा किया', 90)[0], 'not_matched')

    def test_locale_independent_url(self):
        self.assertIn('15-oct-2026-13-meerut', edition_url(datetime(2026, 10, 15)))

    def test_stale_edition_fails(self):
        with self.assertRaises(RuntimeError):
            discover('<input id="pagedt" value="2026-10-14">', 'https://epaper.inextlive.com', '2026-10-15')

    def test_duplicate_regions_and_page_discovery(self):
        area = '''<area onclick="return show_pop('200','13973','4','2026-10-15',8,13)" coords="1,2,3,4">'''
        html = '<input id="pagedt" value="2026-10-15"><img id="image8" usemap="#Map8" src="page.png">' + area + area
        pages, regions = discover(html, 'https://epaper.inextlive.com/epaper/x.html', '2026-10-15')
        self.assertEqual(list(pages), [8])
        self.assertEqual(len(regions), 1)
        self.assertEqual(regions[0]['story_id'], '13973')

    def test_missing_maps_are_failure(self):
        with self.assertRaises(RuntimeError):
            discover('<input id="pagedt" value="2026-10-15"><img id="image1" usemap="#Map1" src="x.png">',
                     'https://epaper.inextlive.com', '2026-10-15')

    def test_spaced_alias_to_region(self):
        words=[{'text':text,'confidence':90,'bbox':[10+i*3,10,12+i*3,12]}
               for i,text in enumerate(['सी','सी','एस','यू'])]
        span=keyword_spans(words,['सीसीएसयू'])[0]
        regions=[{'id':'caption','region_type':'1','bbox_points':[9,9,23,13]},
                 {'id':'article','region_type':'4','bbox_points':[0,0,30,60]}]
        self.assertEqual(containing_region(span,regions)['id'],'article')

    def test_unmapped_hit_is_not_arbitrary_crop(self):
        self.assertIsNone(containing_region({'words':[{'bbox':[500,500,510,510]}]},
                                           [{'region_type':'4','bbox_points':[0,0,20,20]}]))

    def test_inches_to_pdf_points(self):
        html='''<input id="pagedt" value="2026-10-15">
        <img id="image8" usemap="#Map8" src="page.png"><img id="img8" src="/test0ss.png">
        <area onclick="return show_pop('200','13973','4','2026-10-15',8,13)"
        onmouseover="borderit(this,'black','13973',1,3,2,4,'2026-10-15',200,8,13)">'''
        pdfs,regions=page_metadata(html,'https://epaper.inextlive.com','2026-10-15')
        self.assertEqual(regions[0]['bbox_points'],[144,72,288,216])
        self.assertEqual(pdfs[8],'https://epaper.inextlive.com/test0.pdf')

    def test_actual_tesseract_tsv_without_header(self):
        words=words_from_tsv('5\t1\t1\t1\t1\t1\t100\t200\t50\t25\t90.0\tCCSU\n')
        self.assertEqual(words[0]['text'],'CCSU')
        self.assertEqual(words[0]['bbox'],[40,80,60,90])

    def test_hindi_sentence_punctuation(self):
        words=[{'text':'सीसीएसयू।','confidence':90,'bbox':[1,1,20,20]}]
        self.assertEqual(keyword_spans(words,['सीसीएसयू'])[0]['alias'],'सीसीएसयू')

    def test_hindustan_vivi_abbreviation_regression(self):
        text='चौधरी चरण सिंह विवि कैंपस और संबद्ध कॉलेजों में विषय चयन के पांच दिन बाकी हैं।'
        status,hits=classify(text,90)
        self.assertEqual(status,'matched')
        self.assertIn('चौधरी चरण सिंह विवि',hits)

    def test_short_chowdhary_name_with_punctuation(self):
        self.assertIn('चौ. चरण सिंह विश्वविद्यालय',classify('चौ.चरण सिंह विश्वविद्यालय',90)[1])

if __name__ == '__main__':
    unittest.main()
