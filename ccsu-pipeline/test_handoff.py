from pathlib import Path
import tempfile
import unittest

from PIL import Image

from ccsu_pipeline.collage import load_collage_config
from ccsu_pipeline.common import atomic_json,digest,read_json
from ccsu_pipeline.handoff import export_handoff,read_handoff
from ccsu_pipeline.selection import load_policy,policy_info,make_assessment,fingerprint


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.out=Path(self.temp.name)/'2026-10-22';out=self.out
        (out/'selected').mkdir(parents=True);(out/'collage').mkdir()
        self.policy=load_policy();self.cfg=load_collage_config()
        self.config=Path(self.temp.name)/'config.json';atomic_json(self.config,self.cfg)
        image=out/'selected/story.png';Image.new('RGB',(600,600),'white').save(image)
        decision={'source_sha256':'source','bbox_points':[0,0,100,100]}
        assessment=make_assessment(self.policy,decision,sentiment='neutral',relevance='direct_ccsu',
            category='routine_notice',adverse_context='none',complete_article_checked=True,
            evidence='The complete direct CCSU student notice gives routine application dates without adverse context.')
        clip={'id':'story','publication':'hindustan','headline':'CCSU student notice',
            'image_file':'selected/story.png','image_sha256':digest(image),'source_sha256':'source',
            'reviewed_bbox_points':decision['bbox_points'],'selection_review':assessment}
        atomic_json(out/'ready-clips.json',{'date':out.name,'selection_policy':policy_info(self.policy),
            'delivery_allowed':True,'clips':[clip]})
        atomic_json(out/'collage-review.json',{'date':out.name,'articles':{'story':{}}})
        preview=out/'collage/collage-preview.png';final=out/'collage/collage.png'
        Image.new('RGB',(3332,3744),'white').save(preview);final.write_bytes(preview.read_bytes())
        self.plan={'date':out.name,'status':'approved','posting_allowed':True,
            'selection_policy':policy_info(self.policy),'ready_sha256':digest(out/'ready-clips.json'),
            'config_fingerprint':fingerprint(self.cfg),'template_sha256':digest(self.cfg['template']),
            'ranking_sha256':digest(out/'collage-review.json'),'image_sha256':digest(preview),
            'pages':[{'image_sha256':digest(preview),'image_file':'collage/collage-preview.png','visual_approved':True}],
            'selected':[{'id':'story'}],'omitted':[],'all_eligible_included':True,'layout':{'valid':True},
            'final_image_files':['collage/collage.png']}
        self.save_plan()

    def save_plan(self):atomic_json(self.out/'collage/manifest.json',self.plan)

    def export(self):return export_handoff(self.out,self.policy,self.config)

    def test_approved_handoff_is_portable_and_contains_only_the_final_image(self):
        path,data=self.export();image,read=read_handoff(path,'2026-10-22')
        self.assertEqual(data['article_count'],1);self.assertEqual(data['sentiment_counts'],{'neutral':1})
        self.assertEqual(data['files'][0]['path'],'collage.png')
        self.assertEqual(image.parent,path.parent);self.assertEqual(read,data)
        self.assertFalse(data['external_delivery_performed'])

    def test_incomplete_run_replaces_an_old_ready_handoff_with_blocked(self):
        path,_=self.export();ready=read_json(self.out/'ready-clips.json');ready['delivery_allowed']=False
        atomic_json(self.out/'ready-clips.json',ready)
        with self.assertRaisesRegex(ValueError,'complete coverage'):self.export()
        self.assertFalse(read_json(path)['delivery_allowed']);self.assertEqual(read_json(path)['files'],[])

    def test_changed_final_pixels_cannot_be_exported(self):
        Image.new('RGB',(3332,3744),'red').save(self.out/'collage/collage.png')
        with self.assertRaisesRegex(ValueError,'pixels changed'):self.export()

    def test_changed_review_or_config_requires_a_new_collage(self):
        atomic_json(self.out/'collage-review.json',{'changed':True})
        with self.assertRaisesRegex(ValueError,'inputs changed'):self.export()
        self.plan['ranking_sha256']=digest(self.out/'collage-review.json');self.save_plan()
        atomic_json(self.config,dict(self.cfg,date_font_size=74))
        with self.assertRaisesRegex(ValueError,'inputs changed'):self.export()

    def test_omitted_article_or_missing_visual_approval_blocks_export(self):
        self.plan['omitted']=[{'id':'missing'}];self.save_plan()
        with self.assertRaisesRegex(ValueError,'every eligible article'):self.export()
        self.plan['omitted']=[];self.plan['pages'][0]['visual_approved']=False;self.save_plan()
        with self.assertRaisesRegex(ValueError,'every eligible article'):self.export()

    def test_changed_selected_clipping_blocks_export(self):
        Image.new('RGB',(600,600),'red').save(self.out/'selected/story.png')
        with self.assertRaisesRegex(ValueError,'Selected clipping changed'):self.export()

    def test_consumer_rejects_wrong_date_and_modified_attachment(self):
        path,data=self.export()
        with self.assertRaisesRegex(ValueError,'blocked, stale'):read_handoff(path,'2026-10-23')
        Image.new('RGB',(3332,3744),'red').save(path.parent/'collage.png')
        with self.assertRaisesRegex(ValueError,'checksum mismatch'):read_handoff(path,'2026-10-22')

    def test_consumer_rejects_attachment_paths_outside_its_folder(self):
        path,data=self.export();data['files'][0]['path']='../collage/collage.png';atomic_json(path,data)
        with self.assertRaisesRegex(ValueError,'escapes its folder'):read_handoff(path,'2026-10-22')


if __name__=='__main__':unittest.main()
