from pathlib import Path
import tempfile
import unittest

from PIL import Image
import pymupdf

from ccsu_pipeline.articles import article_id,expand_articles,add_reviewed_candidates,mark_identical_captures,validate_duplicate_targets
from ccsu_pipeline.rendering import save_clip
from ccsu_pipeline.selection import load_policy,make_assessment,assessment_problem


class ArticleTests(unittest.TestCase):
    def discovery(self):
        return dict(publication='inext',section='main',page=3,key='cricket',source_sha256='source',
                    headline='University tournament',verified_source_text='Chaudhary Charan Singh University cricket tournament',
                    bbox_points=[10,20,90,100],complete_source_page_reviewed=True,
                    note='Complete source page and the tournament caption visually inspected.')

    def test_reviewed_discovery_recovers_candidate_without_approving_it(self):
        found=add_reviewed_candidates([], 'inext', {'section':'main','page':3}, 'source',
                                      [self.discovery()], pymupdf.Rect(0,0,200,200))
        self.assertEqual(found[0]['id'],'manual-cricket')
        self.assertNotIn('selection_review',found[0])
        self.assertNotIn('review_status',found[0])

    def test_manual_discovery_rejects_changed_sources_invalid_bounds_or_unreviewed_text(self):
        for changes in ({'source_sha256':'old'},{'bbox_points':[10,20,900,100]},
                        {'complete_source_page_reviewed':False},{'verified_source_text':'A university event'},
                        {'note':'short'}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                add_reviewed_candidates([], 'inext', {'section':'main','page':3}, 'source',
                                        [dict(self.discovery(),**changes)],pymupdf.Rect(0,0,200,200))

    def test_discovery_scope_and_duplicate_keys(self):
        self.assertEqual(add_reviewed_candidates([], 'jagran', {'section':'main','page':3}, 'other',
                                                 [self.discovery()],pymupdf.Rect(0,0,200,200)),[])
        with self.assertRaises(ValueError):
            add_reviewed_candidates([], 'inext', {'section':'main','page':3}, 'source',
                                    [self.discovery(),self.discovery()],pymupdf.Rect(0,0,200,200))

    def test_same_story_pixels_from_different_newspapers_are_retained(self):
        clips=[dict(id=p,publication=p,date='2026-10-22',image_sha256='same-pixels',review_status='approved')
               for p in ['hindustan','janwani','jagran','amarujala']]
        mark_identical_captures(clips)
        self.assertTrue(all(c['review_status']=='approved' for c in clips))

    def test_only_repeated_capture_within_same_newspaper_date_is_removed(self):
        clips=[dict(id='a',publication='janwani',date='2026-10-22',image_sha256='same',review_status='approved'),
               dict(id='b',publication='janwani',date='2026-10-22',image_sha256='same',review_status='approved'),
               dict(id='c',publication='janwani',date='2026-10-22',image_sha256='different',review_status='approved'),
               dict(id='d',publication='janwani',date='2026-10-23',image_sha256='same',review_status='approved')]
        mark_identical_captures(clips)
        self.assertEqual([c['review_status'] for c in clips],['approved','excluded','approved','approved'])
        self.assertEqual(clips[1]['duplicate_of'],'a')

    def test_editorial_duplicate_cannot_point_to_another_newspaper(self):
        clip={'id':'janwani-1','publication':'janwani','date':'2026-10-22'}
        with self.assertRaisesRegex(ValueError,'same newspaper'):
            validate_duplicate_targets(clip,[{'id':'hindustan-1','publication':'hindustan','date':'2026-10-22'}])
        validate_duplicate_targets(clip,[{'id':'janwani-2','publication':'janwani','date':'2026-10-22'}])

    def test_group_split_requires_source_bound_complete_boundary_review(self):
        item={'section':'main','page':13};c={'id':'publisher-group','bbox_points':[0,0,200,300]}
        parent=article_id('hindustan',item,c)
        boundary={'source_sha256':'source','independent_articles_verified':True,
                  'note':'Full page inspected: admissions and the separately headed negative box are independent stories.',
                  'articles':[{'key':'admissions','headline':'CCSU admissions','parts_points':[[0,0,100,100]]},
                              {'key':'negative','headline':'Separate incident','parts_points':[[100,0,200,100]]}]}
        children=expand_articles([c],'hindustan',item,'source',{parent:boundary})
        self.assertEqual(len(children),2)
        self.assertNotEqual(children[0]['id'],children[1]['id'])
        self.assertTrue(all(x['parent_candidate_id']==parent for x in children))
        self.assertEqual(expand_articles([c],'hindustan',item,'changed',{parent:boundary})[0]['id'],c['id'])
        boundary['independent_articles_verified']=False
        with self.assertRaises(ValueError):expand_articles([c],'hindustan',item,'source',{parent:boundary})

    def test_reading_order_retains_source_components_without_neighbor(self):
        with tempfile.TemporaryDirectory() as folder:
            dest=Path(folder)/'article.png'
            with pymupdf.open() as doc:
                page=doc.new_page(width=200,height=250)
                page.draw_rect(pymupdf.Rect(0,0,200,50),fill=(1,0,0),color=None)
                page.draw_rect(pymupdf.Rect(0,50,100,200),fill=(0,1,0),color=None)
                page.draw_rect(pymupdf.Rect(100,50,200,200),fill=(0,0,1),color=None)
                save_clip(page,None,dest,pymupdf.Rect(0,0,200,200),parts=[[0,0,200,50],[0,50,100,200]],
                          parts_layout='reading_order',parts_width_points=100)
            with Image.open(dest) as im:
                self.assertEqual(im.getpixel((im.width//2,20)),(255,0,0))
                self.assertEqual(im.getpixel((im.width//2,im.height-20)),(0,255,0))
                self.assertNotIn((0,0,255),[color for count,color in im.getcolors(im.width*im.height)])

    def test_component_layout_changes_need_renewed_editorial_review(self):
        policy=load_policy();d={'source_sha256':'source','bbox_points':[0,0,100,100],
                              'parts_points':[[0,0,100,100]],'parts_layout':'reading_order','parts_width_points':100}
        a=make_assessment(policy,d,sentiment='neutral',relevance='direct_ccsu',category='routine_notice',
                          adverse_context='none',evidence='The complete CCSU admission notice has been checked, including its continuation.',complete_article_checked=True)
        self.assertIsNone(assessment_problem(policy,a,'source',d['bbox_points'],d['parts_points'],'reading_order',100))
        self.assertIsNotNone(assessment_problem(policy,a,'source',d['bbox_points'],d['parts_points'],'reading_order',80))


if __name__=='__main__':unittest.main()
