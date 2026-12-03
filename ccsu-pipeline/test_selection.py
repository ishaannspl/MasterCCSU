import copy
from pathlib import Path
import tempfile
import unittest
from PIL import Image

from ccsu_pipeline.common import digest,read_json
from ccsu_pipeline.engine import apply_decision,summarize
from ccsu_pipeline.selection import load_policy,make_assessment,assessment_problem,fingerprint

class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.policy=load_policy()

    def decision(self,**changes):
        decision={'decision':'accept','source_sha256':'source','bbox_points':[0,0,20,20]}
        fields={'sentiment':'positive','relevance':'direct_ccsu','category':'research','adverse_context':'none',
                'evidence':'CCSU researchers developed a new technique; the complete story identifies their direct role.',
                'complete_article_checked':True}
        fields.update(changes)
        decision['selection_review']=make_assessment(self.policy,decision,**fields)
        return decision

    def test_old_broad_approval_is_not_reused(self):
        old={'decision':'accept','source_sha256':'source','bbox_points':[0,0,20,20]}
        self.assertEqual(apply_decision({'source_sha256':'source'},old),'pending_review')

    def test_negative_mixed_and_uncertain_sentiment_cannot_pass(self):
        for sentiment in ['negative','mixed','uncertain',None]:
            self.assertEqual(apply_decision({'source_sha256':'source'},self.decision(sentiment=sentiment)),'pending_review')

    def test_positive_and_neutral_can_pass(self):
        for sentiment in ['positive','neutral']:
            self.assertEqual(apply_decision({'source_sha256':'source'},self.decision(sentiment=sentiment)),'approved')

    def test_affiliation_venue_and_incidental_references_do_not_pass(self):
        for relevance in ['affiliated_only','venue_only','incidental','unrelated','uncertain',None]:
            self.assertEqual(apply_decision({'source_sha256':'source'},self.decision(relevance=relevance)),'pending_review')

    def test_neutral_notices_can_pass_only_without_adverse_context(self):
        for category in ['routine_notice','security_restriction','other']:
            self.assertEqual(apply_decision({'source_sha256':'source'},self.decision(sentiment='neutral',category=category)),'approved')
            self.assertEqual(apply_decision({'source_sha256':'source'},self.decision(sentiment='neutral',category=category,adverse_context='present')),'pending_review')

    def test_unsupported_categories_do_not_pass(self):
        for category in ['unrecognised',None]:
            self.assertEqual(apply_decision({'source_sha256':'source'},self.decision(category=category)),'pending_review')

    def test_policy_loader_rejects_enabling_negative_sentiment(self):
        policy=copy.deepcopy(self.policy);policy['allowed_sentiments'].append('negative')
        with tempfile.TemporaryDirectory() as d:
            from ccsu_pipeline.common import atomic_json
            path=Path(d)/'policy.json';atomic_json(path,policy)
            with self.assertRaises(ValueError):load_policy(path)

    def test_previous_policy_assessment_requires_new_review(self):
        old=copy.deepcopy(self.policy)
        old.update(id='strict-positive-ccsu',version=1,allowed_sentiment='positive',allowed_categories=old['allowed_categories'][:6])
        old.pop('allowed_sentiments')
        decision=self.decision()
        decision['selection_review']=make_assessment(old,decision,sentiment='positive',relevance='direct_ccsu',category='research',adverse_context='none',evidence='CCSU research was reviewed in the complete original source article.',complete_article_checked=True)
        self.assertEqual(apply_decision({'source_sha256':'source'},decision),'pending_review')

    def test_final_export_gate_blocks_negative_mixed_and_adverse_neutral(self):
        for changes in [{'sentiment':'negative'},{'sentiment':'mixed'},{'sentiment':'neutral','adverse_context':'present'}]:
            candidate=self.candidate(self.decision(**changes))
            with tempfile.TemporaryDirectory() as d:
                result=summarize([self.report(candidate)],Path(d),'2026-10-21')
                self.assertEqual(result['counts']['approved_clips'],0)
                self.assertFalse(result['delivery_allowed'])

    def test_positive_heading_does_not_override_adverse_context(self):
        for context in ['present','uncertain',None]:
            self.assertEqual(apply_decision({'source_sha256':'source'},self.decision(adverse_context=context)),'pending_review')

    def test_complete_article_check_and_evidence_are_required(self):
        self.assertEqual(apply_decision({'source_sha256':'source'},self.decision(complete_article_checked=False)),'pending_review')
        self.assertEqual(apply_decision({'source_sha256':'source'},self.decision(evidence='nice news')),'pending_review')

    def test_positive_research_on_a_social_problem_can_pass(self):
        decision=self.decision(evidence='CCSU researchers developed a low-cost cancer screening technique; cancer is the research problem, not adverse coverage of CCSU.')
        self.assertEqual(apply_decision({'source_sha256':'source'},decision),'approved')

    def test_policy_change_invalidates_prior_selection(self):
        decision=self.decision();changed=copy.deepcopy(self.policy);changed['rules'].append('New editorial rule')
        self.assertEqual(apply_decision({'source_sha256':'source'},decision,changed),'pending_review')

    def test_changing_crop_or_parts_invalidates_positive_review(self):
        for field,value in [('bbox_points',[0,0,21,20]),('parts_points',[[0,0,10,20]])]:
            decision=self.decision();decision[field]=value
            self.assertEqual(apply_decision({'source_sha256':'source'},decision),'pending_review')

    def candidate(self,decision):
        return {'id':'jagran-main-p01-test','publication':'jagran','section':'main','page':1,'headline':'CCSU research',
                'source_sha256':'source','reviewed_bbox_points':decision['bbox_points'],'crop_bbox_points':decision['bbox_points'],
                'review_status':'approved','selection_review':decision.get('selection_review'),'page_preview':'pages/main-01.jpg'}

    def report(self,candidate):
        return {'publication':'jagran','name':'Dainik Jagran','status':'complete','expected_pages':1,
                'pages':[{'status':'processed'}],'articles':[candidate],'counts':{'approved':1,'excluded':0,'pending_review':0}}

    def test_final_manifest_also_blocks_approval_without_selection_review(self):
        candidate=self.candidate({'bbox_points':[0,0,20,20]})
        with tempfile.TemporaryDirectory() as d:
            out=Path(d);result=summarize([self.report(candidate)],out,'2026-10-21')
            self.assertEqual(result['status'],'needs_review')
            self.assertFalse(result['delivery_allowed'])
            self.assertEqual(read_json(out/'ready-clips.json')['clips'],[])

    def test_only_approved_positive_images_are_exported_and_stale_exports_removed(self):
        candidate=self.candidate(self.decision())
        with tempfile.TemporaryDirectory() as d:
            out=Path(d);source=out/'jagran/candidates'/f"{candidate['id']}.png";source.parent.mkdir(parents=True)
            Image.new('RGB',(100,100),'green').save(source)
            candidate.update(image_file='candidates/'+source.name,image_sha256=digest(source))
            summarize([self.report(candidate)],out,'2026-10-21')
            ready=read_json(out/'ready-clips.json');selected=out/ready['clips'][0]['image_file']
            self.assertEqual(selected.parent,out/'selected')
            self.assertEqual(ready['selection_policy']['fingerprint'],fingerprint(self.policy))
            self.assertEqual(digest(selected),digest(source))
            candidate['review_status']='excluded';report=self.report(candidate)
            result=summarize([report],out,'2026-10-21')
            self.assertEqual(result['counts']['approved_clips'],0)
            self.assertFalse(selected.exists())
            self.assertTrue(source.exists())

    def test_export_gate_rejects_changed_bounds_even_with_valid_assessment(self):
        candidate=self.candidate(self.decision());candidate['crop_bbox_points']=[0,0,25,20]
        with tempfile.TemporaryDirectory() as d:
            result=summarize([self.report(candidate)],Path(d),'2026-10-21')
            self.assertFalse(result['delivery_allowed'])
            self.assertEqual(result['counts']['approved_clips'],0)

    def test_pending_editorial_review_blocks_an_otherwise_complete_batch(self):
        candidate=self.candidate(self.decision(sentiment='uncertain'));candidate['review_status']='pending_review'
        with tempfile.TemporaryDirectory() as d:
            result=summarize([self.report(candidate)],Path(d),'2026-10-21')
            self.assertEqual(result['status'],'needs_review')
            self.assertFalse(result['delivery_allowed'])

    def test_complete_day_with_no_positive_stories_can_have_empty_output(self):
        report=self.report(self.candidate(self.decision()));report['articles']=[]
        with tempfile.TemporaryDirectory() as d:
            result=summarize([report],Path(d),'2026-10-21')
            self.assertEqual(result['status'],'complete')
            self.assertEqual(result['counts']['approved_clips'],0)
            self.assertEqual(read_json(Path(d)/'ready-clips.json')['clips'],[])

if __name__=='__main__':unittest.main()
