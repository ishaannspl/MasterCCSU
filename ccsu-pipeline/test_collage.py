from pathlib import Path
import shutil
import tempfile
import unittest

from PIL import Image

from ccsu_pipeline.common import atomic_json,digest,read_json
from ccsu_pipeline.collage import (checked_clips,load_collage_config,reviewed_items,choose_layout,
                                  build_collage,approve_collage,invalidate_stale_collage,measure)
from ccsu_pipeline.collage import reviewed_layout,date_presentation
from ccsu_pipeline.selection import load_policy,policy_info,make_assessment
from ccsu_pipeline.selection import fingerprint


class CollageTests(unittest.TestCase):
    def setUp(self):
        self.policy=load_policy();self.cfg=load_collage_config()
        # Existing pagination/approval tests exercise that explicit supported mode.
        # The owner's new default single-page policy has separate tests below.
        self.cfg.update(max_articles=6,max_detail_panels=3,overflow='additional_pages')
        self.settings=tempfile.TemporaryDirectory();self.addCleanup(self.settings.cleanup)
        self.test_config=Path(self.settings.name)/'config.json';atomic_json(self.test_config,self.cfg)

    def build(self,*args):
        return build_collage(*args,self.test_config) if len(args)==2 else build_collage(*args)

    def approve(self,*args):
        return approve_collage(*args,self.test_config) if len(args)==4 else approve_collage(*args)

    def fixture(self,root,delivery=False):
        out=Path(root)/'2026-10-21';(out/'selected').mkdir(parents=True)
        image=out/'selected/test.png';Image.new('RGB',(600,600),'#eee8dc').save(image)
        decision={'source_sha256':'source','bbox_points':[0,0,100,100]}
        review=make_assessment(self.policy,decision,sentiment='neutral',relevance='direct_ccsu',category='routine_notice',
            adverse_context='none',evidence='The complete CCSU exam notice provides factual student deadlines without adverse coverage.',complete_article_checked=True)
        c={'id':'test','publication':'amarujala','headline':'CCSU exam notice','image_file':'selected/test.png',
           'image_sha256':digest(image),'source_sha256':'source','reviewed_bbox_points':decision['bbox_points'],'selection_review':review}
        atomic_json(out/'ready-clips.json',{'date':out.name,'selection_policy':policy_info(self.policy),'delivery_allowed':delivery,'clips':[c]})
        rank={'source_sha256':'source','image_sha256':c['image_sha256'],'policy_fingerprint':policy_info(self.policy)['fingerprint'],
              'scores':dict(importance=4,positivity=0,urgency=5,prominence=3),'body_text_pixels':15,'branding_present':False,
              'reason':'A time-sensitive direct CCSU student notice deserves prominent placement.',
              'details':[{'box_pixels':[0,0,210,600],'description':'Reviewed narrow source detail from this same clipping','reviewed':True}]}
        atomic_json(out/'collage-review.json',{'date':out.name,'selection_policy':policy_info(self.policy),'articles':{'test':rank}})
        return out

    def test_negative_or_mixed_article_cannot_enter_collage(self):
        for sentiment in ('negative','mixed'):
            with tempfile.TemporaryDirectory() as d:
                out=self.fixture(d);ready=read_json(out/'ready-clips.json');ready['clips'][0]['selection_review']['sentiment']=sentiment
                atomic_json(out/'ready-clips.json',ready)
                with self.assertRaisesRegex(ValueError,'Ineligible collage'):checked_clips(out,self.policy)

    def test_modified_selected_pixels_are_blocked(self):
        with tempfile.TemporaryDirectory() as d:
            out=self.fixture(d);Image.new('RGB',(600,600),'red').save(out/'selected/test.png')
            with self.assertRaisesRegex(ValueError,'changed'):checked_clips(out,self.policy)

    def test_neutral_cannot_get_positive_points_and_bad_details_are_blocked(self):
        with tempfile.TemporaryDirectory() as d:
            out=self.fixture(d);_,clips=checked_clips(out,self.policy);r=read_json(out/'collage-review.json')
            r['articles']['test']['scores']['positivity']=3
            with self.assertRaisesRegex(ValueError,'Neutral'):reviewed_items(clips,r,self.policy,self.cfg)
            r['articles']['test']['scores']['positivity']=0
            r['articles']['test']['details']=[{'box_pixels':[0,0,700,400],'description':'Source photo','reviewed':True}]
            with self.assertRaisesRegex(ValueError,'outside'):reviewed_items(clips,r,self.policy,self.cfg)

    def test_priority_order_and_space_omission_preserve_editorial_eligibility(self):
        items=[]
        for i in range(8):
            items.append(dict(id=str(i),uid=str(i),article_id=str(i),type='article',size=(600,600),aspect=1,
                score=100-i,scores={'importance':5 if i==0 else 2},body_text_pixels=30,details=[]))
        plan,selected,omitted=choose_layout(items,self.cfg)
        self.assertTrue(plan['valid']);self.assertLessEqual(len(selected),6)
        self.assertEqual([c['id'] for c in selected],[str(i) for i in range(len(selected))])
        self.assertGreater(len(omitted),0)
        self.assertGreaterEqual(plan['hero_fraction'],self.cfg['hero_min_area_fraction'])

    def test_intact_images_keep_aspect_and_are_inside_content(self):
        with tempfile.TemporaryDirectory() as d:
            out=self.fixture(d);p=self.build(out,self.policy)
            with Image.open(out/p['image_file']) as im:self.assertEqual(im.size,(3332,3744))
            self.assertTrue(p['layout']['valid'])
            for a in p['layout']['placements']:
                x,y,r,b=a['image_box'];l,t,rr,bb=self.cfg['content_box']
                self.assertTrue(l<=x<r<=rr and t<=y<b<=bb)
                self.assertAlmostEqual((r-x)/(b-y),1 if a['type']=='article' else 0.35,places=2)

    def test_incomplete_coverage_can_only_approve_preview(self):
        with tempfile.TemporaryDirectory() as d:
            out=self.fixture(d);p=self.build(out,self.policy)
            result=self.approve(out,self.policy,p['image_sha256'],'Full articles, labels, date and complete image geometry visually checked.')
            self.assertFalse(result['posting_allowed']);self.assertFalse((out/'collage/collage.png').exists())

    def test_complete_approved_collage_invalidates_when_upstream_changes(self):
        with tempfile.TemporaryDirectory() as d:
            out=self.fixture(d,True);p=self.build(out,self.policy)
            approved=self.approve(out,self.policy,p['image_sha256'],'Full articles, labels, date and complete image geometry visually checked.')
            self.assertTrue(approved['posting_allowed']);self.assertTrue((out/'collage/collage.png').exists())
            ready=read_json(out/'ready-clips.json');ready['delivery_allowed']=False;atomic_json(out/'ready-clips.json',ready)
            invalidate_stale_collage(out)
            self.assertFalse((out/'collage/collage.png').exists())
            self.assertFalse(read_json(out/'collage/manifest.json')['posting_allowed'])

    def test_changed_preview_or_rank_cannot_be_approved(self):
        with tempfile.TemporaryDirectory() as d:
            out=self.fixture(d);p=self.build(out,self.policy)
            with self.assertRaisesRegex(ValueError,'pixels changed'):
                self.approve(out,self.policy,'wrong','A sufficiently detailed visual approval note for this test.')
            r=read_json(out/'collage-review.json');r['articles']['test']['scores']['urgency']=0;atomic_json(out/'collage-review.json',r)
            with self.assertRaisesRegex(ValueError,'inputs changed'):
                self.approve(out,self.policy,p['image_sha256'],'A sufficiently detailed visual approval note for this test.')

    def test_replacing_a_logo_requires_new_visual_approval(self):
        with tempfile.TemporaryDirectory() as d:
            out=self.fixture(d);logo=Path(d)/'amarujala.png'
            shutil.copyfile(self.cfg['logos']['amarujala'],logo)
            cfg=dict(self.cfg,logos=dict(self.cfg['logos'],amarujala=str(logo)))
            config=Path(d)/'collage-config.json';atomic_json(config,cfg)
            p=self.build(out,self.policy,config)
            Image.new('RGB',(300,50),'red').save(logo)
            with self.assertRaisesRegex(ValueError,'inputs changed'):
                self.approve(out,self.policy,p['image_sha256'],'Inspecting a prior collage cannot approve changed newspaper branding.',config)

    def test_existing_branding_and_detail_panels_do_not_add_duplicate_headers(self):
        with tempfile.TemporaryDirectory() as d:
            out=self.fixture(d);r=read_json(out/'collage-review.json')
            r['articles']['test']['branding_present']=True;atomic_json(out/'collage-review.json',r)
            p=self.build(out,self.policy)
            self.assertTrue(p['layout']['valid'])
            self.assertFalse(any(a['header_added'] for a in p['layout']['placements']))
            r['articles']['test']['branding_present']=False;atomic_json(out/'collage-review.json',r)
            p=self.build(out,self.policy)
            self.assertEqual(sum(a['header_added'] for a in p['layout']['placements']),1)
            self.assertFalse(any(a['header_added'] for a in p['layout']['placements'] if a['type']=='detail'))

    def test_small_publisher_byline_does_not_suppress_a_missing_masthead(self):
        with tempfile.TemporaryDirectory() as d:
            out=self.fixture(d);r=read_json(out/'collage-review.json');entry=r['articles']['test']
            entry.update(branding_present=True,masthead_present=False,
                masthead_review_note='Publisher appears only in the small byline; no standalone masthead/logo above the story.')
            atomic_json(out/'collage-review.json',r);p=self.build(out,self.policy)
            self.assertEqual(sum(a['header_added'] for a in p['layout']['placements']),1)
            entry.update(masthead_present=True,masthead_review_note='A readable publisher masthead/logo is already printed above this complete source clipping.')
            atomic_json(out/'collage-review.json',r);p=self.build(out,self.policy)
            self.assertFalse(any(a['header_added'] for a in p['layout']['placements']))

    def test_real_inner_padding_keeps_all_article_pixels_away_from_stroke(self):
        with tempfile.TemporaryDirectory() as d:
            out=self.fixture(d);cfg=dict(self.cfg,article_padding=20)
            path=Path(d)/'padding.json';atomic_json(path,cfg);p=self.build(out,self.policy,path)
            self.assertTrue(p['layout']['valid'])
            self.assertGreater(p['layout']['image_fill_of_available_space'],p['layout']['image_occupancy'])
            for a in p['layout']['placements']:
                if a['type']!='article':continue
                l,t,r,b=a['frame'];x,y,rr,bb=a['image_box']
                self.assertGreaterEqual(x-l,20);self.assertGreaterEqual(r-rr,20)
                self.assertGreaterEqual(y-t,20+cfg['label_height']);self.assertGreaterEqual(b-bb,20)

    def test_overlapping_or_outside_frames_cannot_count_as_filled_space(self):
        c=dict(id='a',uid='a',article_id='a',type='article',size=(600,600),aspect=1,
            body_text_pixels=30,branding_present=True,score=50,scores=dict(importance=3,positivity=0))
        d=dict(c,id='b',uid='b',article_id='b')
        self.assertIsNone(measure([(c,[60,980,1600,2400]),(d,[1500,1000,2700,2400])],[c,d],self.cfg))
        self.assertIsNone(measure([(c,[0,980,1600,2400])],[c],self.cfg))

    def test_short_notice_cannot_pass_in_an_oversized_blank_frame(self):
        c=dict(id='a',uid='a',article_id='a',type='article',size=(600,200),aspect=3,
            body_text_pixels=30,branding_present=True,score=50,scores=dict(importance=3,positivity=0))
        cfg=dict(self.cfg,content_box=[60,980,2060,2980],min_image_occupancy=.8,min_article_fill=.9)
        plan=measure([(c,cfg['content_box'])],[c],cfg)
        self.assertGreater(plan['min_body_text_pixels'],26)
        self.assertLess(plan['min_article_fill'],.4)
        self.assertFalse(plan['valid'])

    def test_large_single_page_batch_keeps_configured_readability_and_fill_gates(self):
        cfg=dict(self.cfg,overflow='single_page',content_box=[0,0,2700,300],
                 article_padding=0,header_style='none',min_article_fill=0,
                 min_body_text_pixels=26,min_image_occupancy=.9)
        for size,glyph in [((300,300),20),((300,240),50)]:
            with self.subTest(size=size,glyph=glyph):
                items=[dict(id=str(i),uid=str(i),article_id=str(i),type='article',
                            size=size,body_text_pixels=glyph,branding_present=True,
                            score=50,scores=dict(importance=3,positivity=0)) for i in range(9)]
                frames=[(c,[i*300,0,(i+1)*300,300]) for i,c in enumerate(items)]
                result=measure(frames,items,cfg); self.assertTrue(result is None or not result['valid'])

    def test_neighbouring_vc_context_does_not_promote_an_unrelated_clipping(self):
        with tempfile.TemporaryDirectory() as d:
            out=self.fixture(d);_,clips=checked_clips(out,self.policy)
            clips[0]['context_text']='Vice Chancellor Sangeeta Shukla addressed a different neighbouring article.'
            clips[0]['text']=clips[0]['context_text']
            items=reviewed_items(clips,read_json(out/'collage-review.json'),self.policy,self.cfg)
            self.assertFalse(items[0]['is_vc'])
            self.assertEqual(items[0]['scores']['importance'],4)

    def test_reviewed_composition_is_bound_to_exact_cards_and_config(self):
        with tempfile.TemporaryDirectory() as d:
            out=self.fixture(d);_,clips=checked_clips(out,self.policy);review=read_json(out/'collage-review.json')
            review['articles']['test'].update(body_text_pixels=30,branding_present=True)
            cfg=dict(self.cfg,content_box=[60,980,1060,1980])
            items=reviewed_items(clips,review,self.policy,cfg)
            composition=dict(reviewed=True,config_fingerprint=fingerprint(cfg),
                article_cards={'test':digest(items[0]['image_path'])},frames={'test':cfg['content_box']},
                note='Inspect this exact compact source article composition with the configured inner padding.')
            review['layout_presentation']=composition
            self.assertTrue(reviewed_layout(items,review,cfg)['valid'])
            with self.assertRaisesRegex(ValueError,'configuration changed'):
                reviewed_layout(items,review,dict(cfg,article_padding=18))
            composition['article_cards']['test']='changed'
            with self.assertRaisesRegex(ValueError,'pixels changed'):
                reviewed_layout(items,review,cfg)
            composition['article_cards']['test']=digest(items[0]['image_path']);composition['frames']={}
            with self.assertRaisesRegex(ValueError,'every article exactly once'):
                reviewed_layout(items,review,cfg)

    def test_reviewed_composition_cannot_override_readability(self):
        with tempfile.TemporaryDirectory() as d:
            out=self.fixture(d);_,clips=checked_clips(out,self.policy);review=read_json(out/'collage-review.json')
            cfg=dict(self.cfg,content_box=[60,980,1060,1980]);items=reviewed_items(clips,review,self.policy,cfg)
            review['layout_presentation']=dict(reviewed=True,config_fingerprint=fingerprint(cfg),
                article_cards={'test':digest(items[0]['image_path'])},frames={'test':cfg['content_box']},
                note='This exact source card remains too small and must fail the ordinary body readability gate.')
            with self.assertRaisesRegex(ValueError,'fails spacing, readability'):
                reviewed_layout(items,review,cfg)

    def test_date_stays_large_on_the_label_baseline_for_every_month(self):
        cfg=load_collage_config()
        for month in range(1,13):
            date=date_presentation(f'2026-{month:02d}-22',cfg)
            self.assertEqual(date['font_size'],cfg['date_font_size'])
            self.assertEqual(date['anchor'],'ls');self.assertEqual(date['position'],[cfg['date_box'][0],cfg['date_baseline']])
            l,t,r,b=date['ink_box'];a,c,d,e=cfg['date_box']
            self.assertTrue(a<=l<r<=d and c<=t<b<=e)
        with self.assertRaisesRegex(ValueError,'overflow'):
            date_presentation('2026-10-22',dict(cfg,date_baseline=cfg['date_box'][1]))

    def test_overflow_retains_every_clip_and_every_page_needs_exact_review(self):
        with tempfile.TemporaryDirectory() as d:
            out=self.fixture(d,True);ready=read_json(out/'ready-clips.json');rank=read_json(out/'collage-review.json')
            base=ready['clips'][0];score=rank['articles']['test'];clips=[];ranks={}
            for i in range(8):
                cid='article-'+str(i);image=out/'selected'/(cid+'.png')
                Image.new('RGB',(600,600),(230,i*20,180)).save(image)
                clips.append(dict(base,id=cid,image_file='selected/'+image.name,image_sha256=digest(image)))
                ranks[cid]=dict(score,image_sha256=digest(image))
            ready['clips']=clips;rank['articles']=ranks
            atomic_json(out/'ready-clips.json',ready);atomic_json(out/'collage-review.json',rank)
            config=Path(d)/'collage-config.json';atomic_json(config,dict(self.cfg,min_image_occupancy=0.8))
            (out/'collage').mkdir();stale=out/'collage/collage-preview-99.png';stale.write_bytes(b'old preview')
            plan=self.build(out,self.policy,config)
            self.assertFalse(stale.exists())
            self.assertGreater(len(plan['pages']),1);self.assertEqual(len(plan['selected']),8)
            self.assertEqual(plan['omitted'],[]);self.assertTrue(plan['all_eligible_included'])
            with self.assertRaisesRegex(ValueError,'exact collage page'):
                self.approve(out,self.policy,plan['image_sha256'],'All complete story components and publisher logos inspected.',config)
            first=plan['pages'][0]
            second=out/plan['pages'][1]['image_file'];original_pixels=second.read_bytes()
            Image.new('RGB',(3332,3744),'red').save(second)
            with self.assertRaisesRegex(ValueError,'pixels changed'):
                self.approve(out,self.policy,first['image_sha256'],'Prior first-page inspection cannot approve modified second-page pixels.',config,1)
            second.write_bytes(original_pixels)
            result=self.approve(out,self.policy,first['image_sha256'],'First page full stories and newspaper logos inspected.',config,1)
            self.assertFalse(result['posting_allowed']);self.assertFalse((out/'collage/collage.png').exists())
            for page in plan['pages'][1:]:
                result=self.approve(out,self.policy,page['image_sha256'],'Further page full stories and newspaper logos inspected.',config,page['page_number'])
            self.assertTrue(result['posting_allowed'])
            self.assertTrue(all((out/p).exists() for p in result['final_image_files']))
            ready['delivery_allowed']=False;atomic_json(out/'ready-clips.json',ready);invalidate_stale_collage(out)
            self.assertFalse(any((out/p).exists() for p in result['final_image_files']))

    def test_spatial_reordering_keeps_the_entire_ranked_mixed_shape_batch(self):
        sizes=[(463,359),(355,984),(934,959),(1038,684),(901,847)]
        items=[]
        for i,(w,h) in enumerate(sizes):
            items.append(dict(id=str(i),uid=str(i),article_id=str(i),type='article',size=(w,h),aspect=w/h,
                              score=46-i,scores={'importance':3,'positivity':0},body_text_pixels=30 if i==1 else 32,
                              branding_present=i==3,details=[]))
        items[-1]['details']=[dict(uid='4:photo',article_id='4',type='detail',size=(877,450),aspect=877/450,
                                  box_pixels=[10,115,887,565],description='Complete source photograph',body_text_pixels=32)]
        plan,chosen,remaining=choose_layout(items,self.cfg)
        self.assertTrue(plan['valid']);self.assertEqual(remaining,[])
        self.assertEqual([c['id'] for c in chosen],['0','1','2','3','4'])

    def single_page_fixture(self,root,body_size):
        out=self.fixture(root,True);ready=read_json(out/'ready-clips.json');rank=read_json(out/'collage-review.json')
        base=ready['clips'][0];scores=rank['articles']['test'];clips=[];reviews={}
        for i in range(9):
            cid='news-'+str(i);image=out/'selected'/(cid+'.png')
            Image.new('RGB',(800,600),(210,i*20,180)).save(image)
            clips.append(dict(base,id=cid,image_file='selected/'+image.name,image_sha256=digest(image)))
            reviews[cid]=dict(scores,image_sha256=digest(image),body_text_pixels=body_size,branding_present=True,details=[])
        ready['clips']=clips;rank['articles']=reviews
        atomic_json(out/'ready-clips.json',ready);atomic_json(out/'collage-review.json',rank)
        cfg=dict(self.cfg,max_articles=12,max_detail_panels=0,overflow='single_page')
        path=Path(root)/'single.json';atomic_json(path,cfg)
        return out,path

    def test_single_page_keeps_all_nine_articles_once_without_details(self):
        with tempfile.TemporaryDirectory() as d:
            out,cfg=self.single_page_fixture(d,32);plan=build_collage(out,self.policy,cfg)
            self.assertEqual(len(plan['pages']),1);self.assertEqual(len(plan['selected']),9)
            self.assertEqual(len({p['article_id'] for p in plan['layout']['placements']}),9)
            self.assertTrue(all(p['type']=='article' for p in plan['layout']['placements']))
            self.assertTrue(plan['all_eligible_included']);self.assertEqual(plan['omitted'],[])
            self.assertTrue(plan['layout']['valid'])
            approved=approve_collage(out,self.policy,plan['image_sha256'],'All nine complete stories, original headlines and exact single-page pixels inspected.',cfg)
            self.assertTrue(approved['posting_allowed']);self.assertEqual(len(approved['final_image_files']),1)
            boxes=[p['frame'] for p in plan['layout']['placements']]
            for i,a in enumerate(boxes):
                for b in boxes[i+1:]:
                    self.assertFalse(min(a[2],b[2])>max(a[0],b[0]) and min(a[3],b[3])>max(a[1],b[1]))

    def test_single_page_unreadable_batch_cannot_drop_articles_or_release_second_page(self):
        with tempfile.TemporaryDirectory() as d:
            out,cfg=self.single_page_fixture(d,5);plan=build_collage(out,self.policy,cfg)
            self.assertEqual(len(plan['pages']),1);self.assertEqual(len(plan['selected']),9)
            self.assertEqual(plan['omitted'],[]);self.assertFalse(plan['layout']['valid'])
            self.assertEqual(plan['status'],'visual_review_required');self.assertTrue(plan['layout_warning'])
            self.assertTrue(plan['all_eligible_included'])
            self.assertFalse((out/'collage/collage.png').exists())   # nothing is released before the owner approves


if __name__=='__main__':unittest.main()
