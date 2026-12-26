"""Offline direct execution on unnumbered, nearly identical planar test images."""
import io
import unittest
from contextlib import contextmanager
from dataclasses import replace
from fractions import Fraction

from barlink_studio import cut_render, k2_trace
from barlink_studio.accounts import Rejected
from barlink_studio.cut_bridge import check_contributions
from barlink_studio.cut_contract import InvalidCut, fingerprint, pack, sha, unpack
from barlink_studio.frame_clock import DisplayClock
from cut_fixtures import chain, cover, related, replay, scope


SIZE = (18, 32)


def make(fps=25, *, pair=False):
    if pair:
        s, f = related(75, same=False, fade=True)
    else:
        s = scope(1, samples=192000)
        f = cover(replay(s, multi=False))
        m = f["menu"]["v0"]
        m.update(pts=[9000+i*3000//fps for i in range(181)], proxy=[0])
    ref, body, k1, timeline = chain(s, f)
    permit = cut_render.RenderPermit("batch", s["snapshot"], fingerprint(s), sha(body),
                                     fingerprint(k1), "test-lane", 1)
    return (pack(s), pack(f), pack(ref), body), permit, timeline


def image(v, i):
    y = bytearray([78 if v == "v0" else 177]*576)
    y[(i*3)%570] += 1
    return bytes(y)+bytes([128]*288)


class TraceTests(unittest.TestCase):
    def setUp(self):
        self.setup()
        self.fault = ""
        self.live = True

    def setup(self, pair=False):
        self.inputs, self.permit, self.timeline = make(pair=pair)
        self.sink = io.BytesIO()
        self.current = lambda p: self.live and p == self.permit

    @contextmanager
    def source(self, v, digest, size, stop):
        menu = unpack(self.inputs[1])["menu"][v]
        c = DisplayClock(v, digest, 0, *size, 0, Fraction(1), Fraction(1, menu["ticks"]),
                         tuple(menu["pts"][:-1]), menu["pts"][-1])

        def decoded():
            for i in range(stop):
                k = i+int(self.fault == "neighbor" and i == 2)
                yield k, c.pts[k], image(v, k)

        yield c, digest if self.fault != "foreign" else "f"*64, decoded()

    def lane(self, **kw):
        return k2_trace.Feed(self.inputs, self.permit, self.current, SIZE, self.source, self.sink, **kw)

    def review(self, trace, occupied=()):
        return k2_trace.reviewed_claims(self.inputs, self.permit, self.current, SIZE, None, trace, occupied)

    def test_hold_is_measured_not_an_exemption(self):
        lane = self.lane()
        t = lane.render()
        seq = [i*25//30 for i in range(120)]
        self.assertEqual([row[0].index for row in t.frames], seq)
        self.assertEqual(self.sink.getvalue(), b"".join(image("v0", i) for i in seq))
        self.assertEqual([p[2] for p in self.review(t)], list(range(100)))
        self.assertEqual(t.evidence()["K2"], "pending")
        self.assertFalse(t.evidence()["production"])
        with self.assertRaisesRegex(InvalidCut, "coverage"):
            lane.finish()
        with self.assertRaisesRegex(InvalidCut, "occupied"):
            self.review(t, {(t.frames[-1][0].content, 99)})

    def test_actual_neighbor_during_pull(self):
        self.fault = "neighbor"
        with self.assertRaisesRegex(InvalidCut, "source_ordinal"):
            self.lane().render()
        self.assertEqual(len(self.sink.getvalue()), 3*864)

    def test_read_correct_then_change_encoder_input(self):
        lane = self.lane()
        def swap(n, actual):
            return lane.emit(n, image("v0", 2) if n == 2 else actual)
        with self.assertRaisesRegex(InvalidCut, "encoder_pixels"):
            cut_render.stream(*self.inputs, self.permit, self.current, lane.open_range, swap, SIZE)
        self.assertEqual(len(self.sink.getvalue()), 2*864)
        with self.assertRaises(InvalidCut):
            lane.finish()

    def test_wrong_version_before_output(self):
        self.fault = "foreign"
        with self.assertRaisesRegex(InvalidCut, "source_identity"):
            self.lane().render()
        self.assertEqual(self.sink.getvalue(), b"")

    def test_real_transition_and_borrowed_conflict(self):
        self.setup(pair=True)
        trace = self.lane().render()
        dual = [r for r in trace.frames if len(r) == 2]
        self.assertEqual([tuple(p.weight for p in r) for r in dual],
                         [(7-i, i) for i in range(1, 7)])
        self.assertEqual(len(self.review(trace)), 126)
        q = dual[0][-1]
        occupied = {(q.content, q.index)}
        with self.assertRaisesRegex(InvalidCut, "occupied"):
            self.lane(occupied=occupied)
        with self.assertRaisesRegex(InvalidCut, "occupied"):
            self.review(trace, occupied)
        with self.assertRaises(Rejected) as exc:
            check_contributions(unpack(self.inputs[0]), self.timeline, occupied)
        self.assertEqual(str(exc.exception), "conflict")

    def test_different_shot_or_noncontinuous_use(self):
        p = self.lane().render().frames[0][0]
        for seq in ((p, replace(p, shot=1)), (p, replace(p, index=p.index+1), p),
                    (p, replace(p, version="alias"))):
            with self.assertRaisesRegex(InvalidCut, "source_overlap"):
                k2_trace.claims([[q] for q in seq])

    def test_missing_proof_and_replay(self):
        trace = self.lane().render()
        for changed in (replace(trace, writes=trace.writes[:-1]),
                        replace(trace, raw=trace.raw[::-1]), replace(trace, frames=trace.frames[:-1])):
            with self.assertRaises(InvalidCut):
                self.review(changed)
        self.permit = replace(self.permit, execution=2)
        with self.assertRaisesRegex(InvalidCut, "execution"):
            self.review(trace)

    def test_short_write_and_revocation_stop(self):
        self.sink = type("Short", (), {"write": lambda self, b: len(b)-1})()
        with self.assertRaisesRegex(InvalidCut, "short_write"):
            self.lane().render()
        self.live = False
        with self.assertRaisesRegex(InvalidCut, "stale"):
            self.lane()

    def test_independent_layer_rebuild(self):
        def ink(n, yuv, size):
            return b"\xb0"*24+yuv[24:] if 7 <= n <= 12 else yuv
        lane = self.lane(overlay=sha(b"frozen"), rebuild=ink)
        with self.assertRaisesRegex(InvalidCut, "encoder_pixels"):
            lane.render()
        self.assertEqual(len(self.sink.getvalue()), 7*864)
