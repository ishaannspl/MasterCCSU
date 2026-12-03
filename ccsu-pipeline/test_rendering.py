from pathlib import Path
import tempfile
import unittest

import pymupdf
from PIL import Image
from ccsu_pipeline.rendering import save_clip,valid_rect

class RenderingTests(unittest.TestCase):
    def test_image_story_parts_keep_pixels_and_blank_neighbor(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);source=root/'page.png';dest=root/'clip.png'
            Image.new('RGB',(500,750),'red').save(source)
            with pymupdf.open() as doc:
                page=doc.new_page(width=200,height=300)
                save_clip(page,source,dest,pymupdf.Rect(0,0,200,200),True,[[0,0,200,50],[0,50,100,200]])
            with Image.open(dest) as im:
                self.assertEqual(im.size,(500,500))
                self.assertEqual(im.getpixel((400,50)),(255,0,0))
                self.assertEqual(im.getpixel((100,400)),(255,0,0))
                self.assertEqual(im.getpixel((400,400)),(255,255,255))

    def test_pdf_story_parts_preserve_source_positions(self):
        with tempfile.TemporaryDirectory() as d:
            dest=Path(d)/'clip.png'
            with pymupdf.open() as doc:
                page=doc.new_page(width=200,height=300)
                page.draw_rect(page.rect,fill=(1,0,0))
                save_clip(page,None,dest,pymupdf.Rect(0,0,200,200),parts=[[0,0,200,50],[0,50,100,200]])
            with Image.open(dest) as im:
                self.assertEqual(im.getpixel((int(im.width*.8),int(im.height*.8))),(255,255,255))
                self.assertEqual(im.getpixel((int(im.width*.2),int(im.height*.8))),(255,0,0))

    def test_invalid_or_nonfinite_story_parts_rejected(self):
        for part in ([0,0,300,300],[0,0,float('nan'),20],[0,0,float('inf'),20],[20,20,10,10]):
            with self.assertRaises(ValueError):valid_rect(part,pymupdf.Rect(0,0,200,200))

    def test_pdf_float32_intersection_does_not_reject_exact_reviewed_parts(self):
        reviewed=[606.045,485.095,945.045,711]
        intersection=pymupdf.Rect(reviewed) & pymupdf.Rect(0,0,977,1528)
        result=valid_rect(reviewed,intersection)
        self.assertAlmostEqual(result.width,339,places=3)
        with self.assertRaises(ValueError):valid_rect([605,485.095,945.045,711],intersection)

if __name__=='__main__':unittest.main()
