"""DEV-07A isolated clock and consumer counterexamples. No media service or model."""
from dataclasses import replace
from fractions import Fraction
import unittest

from barlink_studio.cut_contract import InvalidCut, fingerprint, pack, reference, sha, total
from barlink_studio.cut_render import (
    RenderPermit, draw, inspect_contributions, prepare, verify_narration,
)
from barlink_studio.frame_clock import DisplayClock, MappingUnknown, decode_clock
from cut_fixtures import chain, cover, replay, scope


def document():
    stream = dict(codec_type="video", index=2, width=16, height=12, start_pts=17,
                  time_base="1/1000", duration_ts=120, sample_aspect_ratio="4:3",
                  disposition=dict(attached_pic=0), nb_frames="3")
    frames = [dict(stream_index=2, width=16, height=12, pts=t, duration=d)
              for t, d in [(17, 20), (37, 80), (117, 20)]]
    return dict(streams=[stream], frames=frames)


def parse(doc):
    return decode_clock("v0", "0"*64, pack(doc), clean_exit=True)


class ClockTests(unittest.TestCase):
    def test_half_open_proxy_and_nonzero_offset(self):
        c = parse(document())
        self.assertEqual(c.clock_fields(), dict(ticks=1000, pts=[17, 37, 117, 137]))
        full, anchors, positions = c.proxy([Fraction(n, 1000) for n in (0, 19, 20, 99, 100)])
        self.assertEqual(full, [0, 0, 1, 1, 2])
        self.assertEqual([anchors[i] for i in positions], full)
        self.assertEqual(c.aspect, Fraction(16, 9))
        for t in (Fraction(-1, 1000), Fraction(12, 100), 0.02):
            with self.assertRaises(MappingUnknown):
                c.index(t)

    def test_clock_cannot_invent_end_or_sort_pts(self):
        for k, v in [("duration", 0), ("pts", 37), ("stream_index", 1), ("width", 24)]:
            doc = document()
            doc["frames"][-1][k] = v
            with self.assertRaises(MappingUnknown):
                parse(doc)
        doc = document()
        doc["frames"][1].pop("pts")
        with self.assertRaises(MappingUnknown):
            parse(doc)
        with self.assertRaises(MappingUnknown):
            decode_clock("v0", "0"*64, pack(document()), clean_exit=False)

    def test_absent_sar_and_inconsistent_matrix(self):
        doc = document()
        st = doc["streams"][0]
        st.pop("sample_aspect_ratio")
        self.assertEqual(parse(doc).tail, 137)
        with self.assertRaises(MappingUnknown):
            parse(doc).display(360, 640)
        st["side_data_list"] = [dict(rotation=-90, displaymatrix=(
            "0: 0 65536 0\n1: -65536 0 0\n2: 786432 0 1073741824"))]
        self.assertEqual(parse(doc).rotation, 270)
        st["side_data_list"][0]["rotation"] = 90
        with self.assertRaises(MappingUnknown):
            parse(doc)


def packet():
    s = scope()
    f = cover(replay(s))
    r, b, verdict, _ = chain(s, f)
    auth = RenderPermit("batch", s["snapshot"], fingerprint(s), sha(b),
                        fingerprint(verdict), "isolated", 2)
    return pack(s), pack(f), pack(r), b, auth


class ConsumerTests(unittest.TestCase):
    def test_narration_edges(self):
        for rate in (8000, 16000, 22050, 44100, 48000):
            for n in (0, 60*rate+1):
                with self.assertRaises(InvalidCut):
                    total(n, rate)
            for n, count in ((rate*60, 1800), (2341*rate//100, 703), (2342*rate//100, 703)):
                self.assertEqual(total(n, rate), count)
        p = prepare(*packet(), lambda _: True)
        verify_narration(p, p.narration[0], True, 48000, 288000)
        for ok, rate, n in ((False, 48000, 288000), (True, 16000, 96000),
                            (True, 48000, 287999)):
            with self.assertRaises(InvalidCut):
                verify_narration(p, p.narration[0], ok, rate, n)

    def test_revoked_wrong_execution_or_payload(self):
        inp, raw, ref, body, auth = packet()
        for change in [dict(execution=1), dict(snapshot="other"), dict(attempt="old"),
                       dict(batch="other"), dict(plan_digest="0"*64)]:
            with self.assertRaises(InvalidCut):
                prepare(inp, raw, ref, body, replace(auth, **change), lambda a: a == auth)
        with self.assertRaisesRegex(InvalidCut, "authorization"):
            prepare(inp, raw, ref, body[:-1], auth, lambda _: True)
        with self.assertRaisesRegex(InvalidCut, "k1"):
            prepare(inp, raw, ref, body, replace(auth, k1_digest="0"*64), lambda _: True)
        active = iter([True, False])
        with self.assertRaisesRegex(InvalidCut, "stale"):
            prepare(inp, raw, ref, body, auth, lambda _: next(active))

    def test_wrong_account_and_unknown_visual(self):
        s = scope()
        f = cover(replay(s))
        r, body, verdict, _ = chain(s, f)
        auth = packet()[-1]
        r["context"] = dict(r["context"], account="other")
        with self.assertRaises(InvalidCut):
            prepare(pack(s), pack(f), pack(r), body, auth, lambda _: True)
        f["pairs"].clear()
        from barlink_studio.cut_contract import unpack
        revised = pack(dict(unpack(body), observation=fingerprint(f)))
        with self.assertRaises(InvalidCut):
            prepare(pack(s), pack(f), pack(reference(s, revised)), revised,
                    replace(auth, plan_digest=sha(revised)), lambda _: True)

    def test_source_pinning_and_blend(self):
        def fetch(key, digest, size):
            c = DisplayClock(key, digest, 0, 18, 32, 0, Fraction(1), Fraction(1, 3000),
                             tuple(range(9000, 27000, 100)), 27000)
            return c, digest, bytes([int(key[-1])*50])*(18*32*3//2*180)
        args = (*packet(), lambda _: True)
        sheet, raster = draw(*args, fetch, (18, 32))
        fade = [i for i, row in enumerate(sheet.frames) if len(row) == 2]
        self.assertGreaterEqual(len(fade), 6)
        self.assertEqual(len(raster), 180*864)
        self.assertEqual(len({raster[i*864] for i in fade[:6]}), 6)
        with self.assertRaises(InvalidCut):
            draw(*args, lambda *a: (None, "missing", b""), (18, 32))
        def shifted(*a):
            clock, checksum, pixels = fetch(*a)
            return replace(clock, tail=27001), checksum, pixels
        with self.assertRaisesRegex(InvalidCut, "mapping_unknown"):
            draw(*args, shifted, (18, 32))

    def test_actual_unknown_is_not_success(self):
        sheet = prepare(*packet(), lambda _: True)
        actual = list(sheet.frames)
        actual[3] = None
        self.assertEqual(inspect_contributions(sheet, actual)["status"], "UNKNOWN")
        actual[3] = actual[5]
        self.assertEqual(inspect_contributions(sheet, actual)["mismatched"], [3])
        with self.assertRaises(InvalidCut):
            inspect_contributions(sheet, actual[:-1])
