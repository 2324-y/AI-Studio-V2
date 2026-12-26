import unittest

from barlink_studio.cut_contract import InvalidCut
from barlink_studio.k2_trace import Contribution, Trace
from barlink_studio.real_review import pictures, source_rows, voice_only


class UnnumberedTests(unittest.TestCase):
    def test_holds_and_borrow_require_both_reads(self):
        left = Contribution(1, "left", "a"*64, 5, 500, 3000, 7)
        fade = Contribution(1, "left", "a"*64, 5, 500, 3000, 6)
        right = Contribution(2, "right", "b"*64, 0, 0, 3000, 1)
        trace = Trace("", ((left,), (fade, right)), (("1"*64,), ("1"*64, "2"*64)), (), "")
        reads = {("left", 5): ("a"*64, 500, 3000, "1"*64), ("right", 0): ("b"*64, 0, 3000, "2"*64)}
        self.assertEqual(source_rows(trace, reads), 3)
        for row in (None, ("b"*64, 1, 3000, "2"*64), ("b"*64, 0, 3000, "1"*64)):
            reads["right", 0] = row
            with self.assertRaises(InvalidCut):
                source_rows(trace, reads)

    def test_caption_and_clock(self):
        slots, display = (None, ("word",)), [[0], [3000]]
        rows = [[0, 0, 2, 2, None], [1, 3000, 1, 1, [25, 4, 9]]]
        self.assertEqual(pictures(slots, display, rows), 1)
        for field, bad in ((0, 0), (1, 2999), (2, float("nan")), (3, 9),
                           (4, None), (4, [25, 2, 1]), (4, [8, 2, 5])):
            x = list(rows[1])
            x[field] = bad
            with self.assertRaises(InvalidCut):
                pictures(slots, display, (rows[0], x))

    def test_missing_tail(self):
        with self.assertRaises(InvalidCut):
            pictures([None, None], [[0], [1]], [[0, 0, 0, 0, None]])

    def test_audio(self):
        part = dict(start=0, end=4800, total=-21, voice=-21, music=None, bg=None, corr=.98)
        data = dict(mix="a"*64, silence=False, events=[], lag=0, peak=27000, error=-40,
                    near={str(k): .99 if not k else .95 for k in (-1600, -2, -1, 0, 1, 2, 1600)},
                    windows=[part]*3)
        self.assertEqual(voice_only(4800, "a"*64, data, (-2, -2)), 3)
        for changes in (dict(lag=1), dict(windows=[part]), dict(peak=32767), dict(error=-31),
                        dict(windows=[part, part, dict(part, corr=.93)]), dict(mix="b"*64),
                        dict(near={}), dict(windows=[dict(part, bg=-60)]*3)):
            with self.assertRaises(InvalidCut):
                voice_only(4800, "a"*64, {**data, **changes}, (-2, -2))
        with self.assertRaises(InvalidCut):
            voice_only(4800, "a"*64, data, (-2, -.9))
