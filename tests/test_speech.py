import unittest
from dataclasses import replace
from fractions import Fraction
from uuid import uuid4

from barlink_studio.speech import Analysis, Source, Uncertain, recognize, ticks


class SpeechTests(unittest.TestCase):
    def setUp(self):
        self.voice = Source(uuid4(), "0"*64, 88200, 44100)
        self.pcm = bytes(64000)
        self.model = "1"*64
        self.words = [(0, .3, "原", .8), (.3, .3, "声", .5),
                      (.3, 1, "。", .9), (1, 2, "第二句", .7)]

    def infer(self, pcm):
        self.assertEqual(pcm, self.pcm)
        return "zh", .99, self.words

    def test_source_clock(self):
        self.assertEqual(self.voice.length(48000), 96000)
        self.assertEqual(ticks(Fraction(1, 96000), 48000), 1)
        self.assertEqual(ticks(Fraction(1, 3), 44100), 14700)

    def test_preserve_text(self):
        result = recognize(self.voice, self.pcm, self.model, self.infer)
        self.assertEqual("".join(x["text"] for x in result.pages()), "原声。第二句")
        self.assertEqual(result.words[1].start, result.words[1].end)
        self.assertEqual(result.pages()[-1]["end"], self.voice.samples)

    def test_missing_samples(self):
        for pcm in (self.pcm[:-2], self.pcm[:-1], self.pcm + bytes(2)):
            with self.assertRaisesRegex(Uncertain, "speech_truncated"):
                recognize(self.voice, pcm, self.model, self.fail)

    def test_bad_observations(self):
        for rows in ([], [(0, 2.01, "尾", 1)], [(0, 1, "字", float("nan"))],
                     [(.2, .6, "甲", 1), (.5, .7, "乙", 1)]):
            self.words = rows
            with self.assertRaises(Uncertain):
                recognize(self.voice, self.pcm, self.model, self.infer)

    def test_cannot_invent_word_time(self):
        self.words = [(0, .2, "过短", .6)]
        with self.assertRaisesRegex(Uncertain, "caption_timing"):
            recognize(self.voice, self.pcm, self.model, self.infer).pages()

    def test_reuse_only_for_same_source_and_settings(self):
        cache = Analysis()
        facts = cache.once(self.voice, self.model, self.pcm, self.infer)
        self.assertIs(facts, cache.once(self.voice, self.model, self.pcm, self.fail))
        for changed in ((replace(self.voice, sha256="2"*64), self.model, self.pcm),
                        (self.voice, "3"*64, self.pcm), (self.voice, self.model, b"a"*64000)):
            with self.assertRaises(Uncertain):
                cache.once(*changed, self.fail)
