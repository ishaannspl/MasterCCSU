import unittest
from unittest import mock

from ccsu_pipeline.collage import choose_layout, load_collage_config, tier_of, balance_for

SIZES = [(2000, 800), (1400, 1300), (900, 2000), (1700, 1100), (1100, 1300), (2300, 900), (800, 1800), (1500, 1000), (1200, 1200)]


def item(i, size, photo=False, vc=False):
    return dict(id=f'a{i}', uid=f'a{i}', article_id=f'a{i}', type='article', size=size, aspect=size[0] / size[1],
                body_text_pixels=34.0, score=70.0 if vc else (67.0 if photo else 64.0),
                scores=dict(importance=4, positivity=3, urgency=2, prominence=3), is_vc=vc, has_photo=photo,
                branding_present=True, masthead_present=True, details=[])


def shares(layout):
    areas = {p['article_id']: (p['image_box'][2] - p['image_box'][0]) * (p['image_box'][3] - p['image_box'][1])
             for p in layout['placements'] if p['type'] == 'article'}
    total = sum(areas.values())
    return {k: v / total for k, v in areas.items()}


class BalanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_collage_config()
        cls.cfg.update(overflow='single_page', max_articles=20, max_detail_panels=0)
        cls.cfg['balance'] = {'mode': 'balanced'}
        cls.plain = [item(i, s, photo=i % 2 == 0) for i, s in enumerate(SIZES)]
        cls.balanced, _, cls.left = choose_layout(cls.plain, cls.cfg)
        cls.with_vc_items = [item(i, s, photo=i % 2 == 0, vc=(i == 3)) for i, s in enumerate(SIZES)]
        cls.with_vc, _, _ = choose_layout(cls.with_vc_items, cls.cfg)
        classic_cfg = dict(cls.cfg, balance={'mode': 'classic'})
        cls.classic, _, _ = choose_layout(cls.plain, classic_cfg)

    def test_tiers(self):
        self.assertEqual(tier_of(item(0, (100, 100), vc=True)), 'A')
        self.assertEqual(tier_of(item(0, (100, 100), photo=True)), 'B')
        self.assertEqual(tier_of(item(0, (100, 100))), 'C')

    def test_balanced_layout_is_valid_and_nothing_is_omitted(self):
        self.assertTrue(self.balanced['valid'])
        self.assertEqual(self.balanced['balance_mode'], 'balanced')
        self.assertEqual(self.left, [])

    def test_no_story_takes_over_the_page_and_none_is_tiny(self):
        s = shares(self.balanced)
        self.assertLessEqual(max(s.values()), 0.19)
        self.assertGreaterEqual(min(s.values()), 0.045)
        self.assertLess(max(s.values()) / min(s.values()), 4.0)

    def test_photo_stories_are_a_little_bigger_than_the_rest_on_average(self):
        s = shares(self.balanced)
        photo = [v for k, v in s.items() if int(k[1:]) % 2 == 0]
        other = [v for k, v in s.items() if int(k[1:]) % 2 == 1]
        self.assertGreater(sum(photo) / len(photo), sum(other) / len(other))

    def test_vice_chancellor_story_is_the_biggest_but_under_its_cap(self):
        s = shares(self.with_vc)
        self.assertEqual(max(s, key=s.get), 'a3')
        self.assertLessEqual(s['a3'], 0.23)

    def test_classic_mode_is_still_available(self):
        self.assertEqual(self.classic['balance_mode'], 'classic')
        self.assertTrue(self.classic['valid'])

    def test_impossible_balance_falls_back_to_classic(self):
        calls = []

        def fake(items, cfg):
            calls.append(cfg['balance']['mode'])
            if cfg['balance']['mode'] == 'balanced':
                return {'valid': False, 'balance_mode': 'balanced'}, [], []
            return {'valid': True, 'balance_mode': 'classic'}, [], []

        with mock.patch('ccsu_pipeline.collage._choose_layout', fake):
            layout, _, _ = choose_layout(self.plain, self.cfg)
        self.assertEqual(calls, ['balanced', 'classic'])
        self.assertEqual(layout['balance_mode'], 'classic')

    def test_balance_is_not_used_for_three_or_fewer_stories(self):
        self.assertIsNone(balance_for(self.cfg, self.plain[:3]))
        self.assertIsNotNone(balance_for(self.cfg, self.plain[:4]))


if __name__ == '__main__':
    unittest.main()
