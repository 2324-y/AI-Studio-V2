"""Offline stream regression. Only synthetic presentation clocks and raw byte fixtures."""
from contextlib import contextmanager
from dataclasses import replace
from fractions import Fraction
import unittest

from barlink_studio.cut_contract import InvalidCut, fingerprint, pack, sha
from barlink_studio.cut_render import (
    RenderPermit, cpu_arguments, draw, pixel_bound, prepare, stream, verify_narration,
)
from barlink_studio.frame_clock import DisplayClock, MappingUnknown, decode_clock
from cut_fixtures import chain, cover, replay, scope


def clock(sar="1:1", dar="9:16", count=3, duration=120):
    head = dict(index=0, width=18, height=32, codec_type="video", start_pts=50,
                nb_frames=count, time_base="1/600", duration_ts=duration,
                disposition=dict(attached_pic=0))
    if sar:
        head.update(sample_aspect_ratio=sar)
    if dar:
        head.update(display_aspect_ratio=dar)
    frames = [dict(stream_index=0, width=18, height=32, pts=t, duration=d)
              for t, d in ((50, 20), (70, 70), (140, 30))]
    return decode_clock("film", "0"*64, pack(dict(streams=[head], frames=frames)),
                        clean_exit=True)


def material(rate=48000, slow=False):
    s = scope(rate=rate, samples=rate*6)
    f = cover(replay(s))
    if slow:
        f["menu"]["v0"]["options"][0]["speed"] = [1, 2]
    ref, body, k1, _ = chain(s, f)
    permit = RenderPermit("batch", s["snapshot"], fingerprint(s), sha(body),
                          fingerprint(k1), "render", 1)
    return pack(s), pack(f), pack(ref), body, permit


def decoder(v, digest, size):
    return DisplayClock(v, digest, 0, *size, 0, Fraction(1), Fraction(1, 3000),
                        tuple(range(9000, 27000, 100)), 27000)


class StreamTests(unittest.TestCase):
    def test_nonzero_irregular_trim(self):
        c = clock()
        self.assertEqual([c.index(Fraction(x, 600)) for x in [0, 19, 20, 89, 90]], [0, 0, 1, 1, 2])
        args = c.range_args("local", (18, 32), 1, 3)
        self.assertIn("trim=start_frame=1:end_frame=3,", args[args.index("-vf")+1])
        self.assertNotIn("-ss", args)
        for start, stop in [(-1, 3), (1, 4), (1, 1), (True, 2)]:
            with self.assertRaises(MappingUnknown):
                c.range_args("local", (18, 32), start, stop)

    def test_no_count_or_tick_tolerance(self):
        for options in (dict(count=4), dict(duration=119), dict(duration=121)):
            with self.assertRaises(MappingUnknown):
                clock(**options)

    def test_ratio_evidence(self):
        self.assertEqual(clock().aspect, Fraction(9, 16))
        self.assertEqual(clock("4:3", "3:4").aspect, Fraction(3, 4))
        for sar, dar in [(None, "9:16"), ("1:1", "16:9"), ("0:1", None)]:
            with self.assertRaises(MappingUnknown):
                clock(sar, dar).display(18, 32)
        self.assertEqual(replace(clock(), rotation=270).aspect, Fraction(16, 9))

    def setUp(self):
        self.live = True
        self.active = self.peak = self.pulls = 0
        self.fault = None
        self.size = (18, 32)

    def accept(self, permit):
        return self.live

    @staticmethod
    def frame(v, i):
        return bytes([(i+int(v[-1])*19) % 256])*864

    @contextmanager
    def open_range(self, v, digest, size, first, end):
        c = decoder(v, digest, size)
        if self.fault == "drift":
            c = replace(c, tail=c.tail+1)
        if self.fault == "wrong":
            digest = "0"*64

        def items():
            for i in range(first, end+int(self.fault == "extra")-int(self.fault == "early")):
                self.pulls += 1
                buf = self.frame(v, i)
                yield i+int(self.fault == "index"), buf[:-1] if self.fault == "short" else buf

        self.active += 1
        self.peak = max(self.active, self.peak)
        try:
            yield c, digest, items()
        finally:
            self.active -= 1

    def test_old_pixels_and_repeated_frame(self):
        def source(v, digest, size):
            return (decoder(v, digest, size), digest,
                    b"".join(self.frame(v, i) for i in range(180)))

        args = (*material(slow=True), self.accept)
        sheet, data = draw(*args, source, self.size)
        produced = bytearray()

        def emit(t, b):
            self.assertEqual(len(produced), t*864)
            produced.extend(b)
            return len(b)

        self.assertEqual(stream(*args, self.open_range, emit, self.size), sheet)
        self.assertEqual(produced, data)
        self.assertEqual((self.active, self.peak), (0, 2))
        self.assertLess(self.pulls, sum(map(len, sheet.frames)))

    def test_early_stop_and_rejected_decoders(self):
        for failure in ["index", "extra", "early", "short", "drift", "wrong", "sink"]:
            self.fault = failure
            with self.subTest(failure=failure), self.assertRaises(InvalidCut):
                stream(*material(), self.accept, self.open_range,
                       lambda t, b: 0 if failure == "sink" else len(b), self.size)
            self.assertEqual(self.active, 0)

    def test_loss_inside_blend(self):
        calls = []

        def emit(t, b):
            calls.append(t)
            if self.active == 2:
                self.live = False
            return len(b)

        with self.assertRaisesRegex(InvalidCut, "stale"):
            stream(*material(), self.accept, self.open_range, emit, self.size)
        self.assertEqual(self.active, 0)
        self.assertFalse(self.live)
        self.assertLess(len(calls), 180)

    def test_budget_and_movie_clock(self):
        self.assertEqual(pixel_bound((1080, 1920)), 31104000)
        for rate, unit in ((22050, "44100"), (48000, "48000")):
            sheet = prepare(*material(rate), self.accept)
            verify_narration(sheet, sheet.narration[0], True, rate, 6*rate)
            args = cpu_arguments(sheet, (1080, 1920), "voice", "out")
            self.assertEqual(args[args.index("-movie_timescale")+1], unit)
            self.assertNotIn("-ar", args)
            self.assertNotIn("-shortest", args)
        with self.assertRaises(InvalidCut):
            cpu_arguments(prepare(*material(44100), self.accept), (1080, 1920), "v", "o")
        with self.assertRaisesRegex(InvalidCut, "memory"):
            draw(*material(), self.accept, self.fail, (1080, 1920))
