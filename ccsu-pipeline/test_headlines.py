import unittest
from PIL import Image, ImageDraw
from ccsu_pipeline.headlines import headline_card


class HeadlineTests(unittest.TestCase):
    def fixture(self):
        source = Image.new('RGB', (240, 360), 'white')
        draw = ImageDraw.Draw(source)
        for x in (10, 85, 160):
            draw.rectangle((x, 5, x+55, 24), fill='black')
        draw.rectangle((10, 45, 220, 145), fill='#284b61')
        draw.rectangle((10, 195, 220, 340), fill='#bf7642')
        spec = dict(reviewed=True, lines_pixels=[[0, 0, 240, 35]], body_start_y=35,
                    scale=1.5, note='Complete printed headline and all body/photo boundaries visually reviewed.')
        return source, spec

    def test_enlarged_printed_heading_does_not_change_body_or_photo_pixels(self):
        source, spec = self.fixture();card, meta = headline_card(source, spec)
        self.assertEqual(meta['headline_lines'], 2)
        self.assertEqual(card.crop((0, meta['body_output_y'], 240, card.height)).tobytes(),
                         source.crop((0, 35, 240, 360)).tobytes())
        self.assertEqual(source.getpixel((10, 5)), (0, 0, 0))

    def test_column_reflow_retains_both_complete_source_parts_in_reading_order(self):
        source, spec = self.fixture();spec['body_split_y'] = 180
        card, meta = headline_card(source, spec)
        for src, dst in zip(meta['body_source_boxes'], meta['body_column_boxes']):
            l, t, r, b = dst;y = meta['body_output_y']
            self.assertEqual(card.crop((l, t+y, r, b+y)).tobytes(), source.crop(src).tobytes())

    def test_body_column_cut_through_text_or_photo_is_rejected(self):
        source, spec = self.fixture();spec['body_split_y'] = 90
        with self.assertRaisesRegex(ValueError, 'split printed text or a photograph'):
            headline_card(source, spec)

    def test_unreviewed_or_incomplete_heading_boundaries_fail(self):
        source, spec = self.fixture();spec['reviewed'] = False
        with self.assertRaisesRegex(ValueError, 'review'):
            headline_card(source, spec)
        spec['reviewed'] = True;spec['lines_pixels'] = [[0, 0, 120, 35]]
        with self.assertRaisesRegex(ValueError, 'drop other source text'):
            headline_card(source, spec)

    def test_overlapping_source_headline_lines_cannot_duplicate_words(self):
        source, spec = self.fixture();spec['lines_pixels'].append([0, 10, 240, 35])
        with self.assertRaisesRegex(ValueError, 'overlap'):
            headline_card(source, spec)

    def test_enlarged_small_bullet_block_retains_complete_body_and_photo(self):
        source,spec=self.fixture();spec.update(body_start_y=155,card_width_pixels=300,
            standfirst=dict(reviewed=True,box_pixels=[0,35,240,155],scale=1.25,
                body_text_pixels=19,remaining_body_text_pixels=30,
                note='Complete small-font source bullet block reviewed; retain it once above all unchanged body rows.'))
        card,meta=headline_card(source,spec);block=meta['standfirst'];box=block['output_box_pixels']
        self.assertEqual(card.crop(box).tobytes(),source.crop([0,35,240,155]).resize((300,150),Image.Resampling.LANCZOS).tobytes())
        self.assertEqual(meta['body_text_pixels'],23.75)
        for src,dst in zip(meta['body_source_boxes'],meta['body_column_boxes']):
            l,t,r,b=dst;y=meta['body_output_y']
            self.assertEqual(card.crop((l,t+y,r,b+y)).tobytes(),source.crop(src).tobytes())

    def test_unreviewed_bullet_block_or_overlap_with_heading_is_blocked(self):
        source,spec=self.fixture();spec.update(body_start_y=155,card_width_pixels=300,
            standfirst=dict(reviewed=False,box_pixels=[0,35,240,155],scale=1.25,
                body_text_pixels=19,remaining_body_text_pixels=30,
                note='The complete source block requires explicit visual review before rearranging.'))
        with self.assertRaisesRegex(ValueError,'Review the complete standfirst'):
            headline_card(source,spec)
        spec['standfirst'].update(reviewed=True,box_pixels=[0,20,240,155])
        with self.assertRaisesRegex(ValueError,'overlaps the original headline'):
            headline_card(source,spec)

    def test_reviewed_date_digits_wrap_as_one_group(self):
        source=Image.new('RGB',(80,120),'white');draw=ImageDraw.Draw(source)
        for a,b in ((0,29),(40,44),(53,57)):
            draw.rectangle((a,5,b,20),fill='black')
        draw.rectangle((5,45,75,110),fill='black')
        spec=dict(reviewed=True,lines_pixels=[[0,0,80,30]],body_start_y=30,
            scale=2,keep_together_boxes=[[40,0,58,30]],
            note='The two source date digits must remain together when a printed headline wraps.')
        card,meta=headline_card(source,spec)
        self.assertEqual(meta['headline_lines'],2)
        first=card.crop((0,0,80,32)).convert('L').point(lambda p:255 if p<175 else 0).getbbox()
        self.assertEqual(first[2]-first[0],60)
        spec['keep_together_boxes']=[[40,0,90,30]]
        with self.assertRaisesRegex(ValueError,'no-break group'):
            headline_card(source,spec)


if __name__ == '__main__':
    unittest.main()
