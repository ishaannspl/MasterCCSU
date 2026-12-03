from pathlib import Path
import tempfile
import unittest
import pymupdf
from PIL import Image

from ccsu_pipeline.common import atomic_json,digest
from ccsu_pipeline.inspection import make_proof,review_packet

class InspectionTests(unittest.TestCase):
    def setup_source(self,root,image=True):
        cache=root/'cache';out=root/'runs/2026-10-21';key='amarujala' if image else 'jagran'
        folder=cache/key/out.name;folder.mkdir(parents=True);out.mkdir(parents=True)
        source=folder/('page.jpg' if image else 'page.pdf')
        if image:Image.new('RGB',(500,750),'white').save(source,format='WEBP')
        else:
            with pymupdf.open() as doc:
                p=doc.new_page(width=200,height=300);p.insert_text((10,20),'CCSU');doc.save(source)
        item={'page':1,'section':'main','image' if image else 'pdf':source.name}
        candidate={'id':'test','source_sha256':digest(source),'publication':key,'page':1,'section':'main',
                   'crop_bbox_points':[20,40,120,140],'review_status':'pending_review'}
        atomic_json(folder/'metadata.json',{'pages':[item]})
        atomic_json(out/'manifest.json',{'status':'needs_review','candidates':[candidate]})
        return out,cache,source,candidate

    def test_image_proof_retains_native_pixels_and_point_transform(self):
        with tempfile.TemporaryDirectory() as d:
            out,cache,source,c=self.setup_source(Path(d))
            proof=make_proof(out,cache,'test')
            with Image.open(proof['full_page_file']) as im:self.assertEqual(im.size,(500,750))
            with Image.open(proof['crop_file']) as im:self.assertEqual(im.size,(250,250))
            self.assertEqual(proof['full_page_pixels_per_point'],2.5)

    def test_pdf_proof_exports_original_page_and_crop(self):
        with tempfile.TemporaryDirectory() as d:
            out,cache,source,c=self.setup_source(Path(d),False)
            proof=make_proof(out,cache,'test')
            self.assertTrue(Path(proof['crop_file']).is_file())
            self.assertEqual(proof['page_points'],[0,0,200,300])

    def test_changed_source_cannot_be_proved_against_old_decision(self):
        with tempfile.TemporaryDirectory() as d:
            out,cache,source,c=self.setup_source(Path(d))
            Image.new('RGB',(500,750),'red').save(source,format='WEBP')
            with self.assertRaisesRegex(ValueError,'Source changed'):make_proof(out,cache,'test')

    def test_outside_proof_crop_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            out,cache,source,c=self.setup_source(Path(d))
            with self.assertRaises(ValueError):make_proof(out,cache,'test',[0,0,999,999])

if __name__=='__main__':unittest.main()
