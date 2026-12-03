import unittest
from ccsu_pipeline.common import clamp_box


class GuardTests(unittest.TestCase):
    def test_clamp_pulls_a_small_overshoot_back_inside(self):
        self.assertEqual(clamp_box([691, 414, 921.2, 677], (919.82, 1502.36)), [691.0, 414.0, 919.82, 677.0])

    def test_clamp_leaves_good_and_far_boxes_alone(self):
        self.assertEqual(clamp_box([1, 1, 100, 100], (919.82, 1502.36)), [1.0, 1.0, 100.0, 100.0])
        self.assertEqual(clamp_box([691, 414, 950, 677], (919.82, 1502.36)), [691.0, 414.0, 950.0, 677.0])
        self.assertEqual(clamp_box([1, 1, 100, 100], None), [1, 1, 100, 100])

    def test_edge_fix_restores_a_cut_column(self):
        import agent_tools as T
        words = [{'bbox': [2, 1100 + 12 * i, 108, 1110 + 12 * i]} for i in range(20)]   # one column of text, x 2..108
        new, notes = T.edge_fix(words, [96, 1093, 575, 1493], [1, 1093, 575, 1493])
        self.assertEqual(new[0], 1.0)
        self.assertTrue(notes)
        same, none = T.edge_fix(words, [1, 1093, 575, 1493], [1, 1093, 575, 1493])
        self.assertEqual(same, [1.0, 1093.0, 575.0, 1493.0])
        self.assertFalse(none)


if __name__ == '__main__':
    unittest.main()
