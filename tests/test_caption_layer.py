import unittest

from barlink_studio.caption_layer import schedule
from barlink_studio.cut_contract import InvalidCut


class Captions(unittest.TestCase):
    def setUp(self):
        self.page = dict(start=735, end=5145, text="Prueba de voz")
        self.cue = dict(cue=0, target=[1, 4], lines=["Prueba de vo", "z"])
        self.plan = dict(frames=6, captions=[self.cue])

    def test_round_native_sample_half_up(self):
        lines = tuple(self.cue["lines"])
        self.assertEqual(schedule(self.plan, [self.page], 44100),
                         (None, lines, lines, lines, None, None))

    def test_misplaced(self):
        self.cue["target"] = [0, 4]
        with self.assertRaises(InvalidCut):
            schedule(self.plan, [self.page], 44100)

    def test_different_text(self):
        self.page["text"] += "!"
        with self.assertRaises(InvalidCut):
            schedule(self.plan, [self.page], 44100)

    def test_missing(self):
        with self.assertRaises(InvalidCut):
            schedule(self.plan, [], 44100)
