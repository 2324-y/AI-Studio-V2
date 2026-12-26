"""Known display geometry and bounded motion observation counterexamples."""
import unittest
from dataclasses import replace
from fractions import Fraction

from barlink_studio.frame_clock import DisplayClock, MappingUnknown
from barlink_studio.workers.analysis import motion_windows


class InputTests(unittest.TestCase):
    source = DisplayClock("v", "1"*64, 0, 1920, 1080, 270, Fraction(1),
                          Fraction(1, 600), (47, 67, 108, 133), 152)

    def test_display_not_coded(self):
        for angle, op in ((270, "clock"), (90, "cclock")):
            c = replace(self.source, rotation=angle)
            args = c.stream_args("clip", (1080, 1920), 1, 4)
            self.assertIn("-noautorotate", args)
            self.assertEqual(args[args.index("-vf")+1],
                             f"trim=start_frame=1:end_frame=4,transpose={op},"
                             "scale=1080:1920:flags=bicubic,setsar=1")
            self.assertNotIn("-ss", args)
            self.assertEqual(c.index(Fraction(60, 600)), 1)
            self.assertEqual(c.index(Fraction(61, 600)), 2)

    def test_nonsquare_and_scaled(self):
        for width, sar in [(1280, Fraction(1)), (960, Fraction(4, 3))]:
            c = replace(self.source, width=width, height=720, sar=sar)
            self.assertEqual(c.aspect, Fraction(9, 16))
            self.assertIn("-an", c.stream_args("c", (1080, 1920), 0, 4))

    def test_no_inferred_sar_or_crop(self):
        for c in [replace(self.source, rotation=0), replace(self.source, sar=None),
                  replace(self.source, sar=Fraction(4, 3))]:
            with self.assertRaises(MappingUnknown):
                c.stream_args("c", (1080, 1920), 0, 2)
        with self.assertRaises(MappingUnknown):
            self.source.stream_args("c", (1080, 1920), 1, 5)

    def test_movement_and_split(self):
        grids = (bytes([x])*576 for x in [1, 1, 1, 120, 130, 131])
        cuts, choices = motion_windows(grids, [5, 25, 45, 65, 85, 105, 125], 600,
                                       (2, 30), cut_delta=32)
        self.assertEqual(cuts, [3])
        self.assertEqual(choices[0], (3, 5, 10000))
        self.assertTrue(all(a >= 3 or b <= 3 for a, b, _ in choices))

    def test_tail_is_not_rounded_down(self):
        for tail, ok in [(139, False), (140, True)]:
            _, choices = motion_windows([bytes(576)]*2, [100, 119, tail], 600,
                                         (1601, 48000), cut_delta=32)
            self.assertEqual(bool(choices), ok)

    def test_incomplete_or_corrupt(self):
        for grids in [[], [bytes(575)], [bytes(576)]*2]:
            with self.assertRaises(ValueError):
                motion_windows(grids, [0, 20], 600, (1, 30), cut_delta=32)
        for ts in [[0, 0], [7, 5], [0, True]]:
            with self.assertRaises(ValueError):
                motion_windows([bytes(576)], ts, 600, (1, 30), cut_delta=32)

    def test_bounded_choices_and_order(self):
        _, options = motion_windows([bytes(576)]*75, list(range(76)), 30,
                                    (1, 30), cut_delta=32)
        self.assertEqual(options, [(i, i+1, 0) for i in range(20)])
