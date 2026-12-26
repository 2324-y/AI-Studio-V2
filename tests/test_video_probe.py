"""In-memory video-only box fixtures. No codec, real source or client assertion."""
from dataclasses import replace
from fractions import Fraction
import hashlib
import io
import struct
import unittest

from barlink_studio.frame_clock import DisplayClock, MappingUnknown
from barlink_studio.video_probe import (
    DisplayUnknown, bind_display, geometry, inspect_video, parse_headers,
)


U = 65536
IDENTITY = [U, 0, 0, 0, U, 0, 0, 0, 1 << 30]


def u(n):
    return struct.pack(">I", n)


def box(name, body):
    return u(8+len(body))+name.encode()+body


def sample(*, multiple=False, entry="avc1", replacement=False):
    # Two test samples. A repeated parameter set in the second must be byte-identical.
    sps, pps = b"\x67\x4d\x10", b"\x68\x12"
    config = b"\x01\x4d\0\x1f\xff\xe1\0\x03"+sps+b"\x01\0\x02"+pps
    frame = u(2)+b"\x65\x01"
    frame2 = u(3)+(sps if not replacement else b"\x67\x4d\x11")+frame
    data = box("mdat", frame+frame2)
    raster = (144, 256)
    image = bytes(7)+b"\1"+bytes(16)+struct.pack(">HH", *raster)+bytes(50)
    desc = box("stsd", u(0)+u(1)+box(entry, image+box("avcC", config)))
    table = desc+box("stts", u(0)+u(1)+u(2)+u(1))
    table += box("stsz", u(0)+u(0)+u(2)+u(len(frame))+u(len(frame2)))
    table += box("stsc", u(0)+u(1)+u(1)+u(2)+u(1))
    matrix = struct.pack(">9i", *IDENTITY)
    clock = bytes(12)+u(30)+u(2)
    head = box("mvhd", clock+bytes(16)+matrix)
    tk = box("tkhd", bytes(12)+u(1)+u(0)+u(2)+bytes(16)+matrix+u(144*U)+u(256*U))
    media = box("mdhd", clock)+box("hdlr", bytes(8)+b"vide")+box("minf", box("stbl", table))
    tr = box("trak", tk+box("mdia", media))
    data += box("moov", head+tr*(2 if multiple else 1))
    stream = dict(index=0, id="0x1", codec_name="h264", codec_tag_string=entry,
                  width=144, height=256, coded_width=144, coded_height=256,
                  disposition={"attached_pic": 0}, time_base="1/30", start_pts=0, duration_ts=2)
    packets = [dict(pos=p, size=len(f), pts=i, stream_index=0, flags="K__")
               for i, (p, f) in enumerate([(8, frame), (8+len(frame), frame2)])]
    fields = dict(frame_mbs_only_flag=[1], pic_width_in_mbs_minus1=[8],
                  pic_height_in_map_units_minus1=[15], frame_cropping_flag=[0],
                  vui_parameters_present_flag=[1], aspect_ratio_info_present_flag=[0])
    return data, dict(streams=[stream], packets=packets, fields=fields)


def clock(data):
    return DisplayClock("v", hashlib.sha256(data).hexdigest(), 0, 144, 256, 0, None,
                        Fraction(1, 30), (0, 1), 2)


def record():
    data, probe = sample()
    return inspect_video(io.BytesIO(data), probe)


class DisplayTests(unittest.TestCase):
    def test_bind_keeps_missing_sar_and_native_clock(self):
        data, probe = sample()
        c = clock(data)
        with self.assertRaises(MappingUnknown):
            c.stream_args("file", (1080, 1920), 0, 2)
        out, rec, basis = bind_display(c, io.BytesIO(data), lambda *_: probe)
        self.assertEqual(rec["scan"]["repeated"], 1)
        self.assertEqual(basis["basis"], "track_only")
        self.assertEqual(out.effective_sar, 1)
        self.assertIsNone(out.source_sar)
        self.assertEqual(out.proxy([0, Fraction(1, 30)]), ([0, 1], [0, 1], [0, 1]))
        self.assertEqual(out.clock_fields()["pts"], c.clock_fields()["pts"])
        self.assertFalse(c.matches(out.clock_fields()))
        self.assertFalse(out.matches(c.clock_fields()))
        self.assertNotIn("transpose", " ".join(out.stream_args("file", (1080, 1920), 0, 2)))

    def test_no_reuse_after_drift(self):
        data, probe = sample()
        c = clock(data)
        bound, _, _ = bind_display(c, io.BytesIO(data), lambda *_: probe)
        for delta in [dict(sha256="0"*64), dict(stream=1), dict(version="b"),
                      dict(rotation=90), dict(pts=(0, 2)), dict(tail=3),
                      dict(proof=replace(bound.proof, policy="superseded"))]:
            with self.subTest(delta=delta), self.assertRaises(DisplayUnknown):
                replace(bound, **delta).clock_fields()
        with self.assertRaisesRegex(DisplayUnknown, "source_digest"):
            bind_display(c, io.BytesIO(data+b"x"), lambda *_: probe)
        probe["packets"][1]["pts"] += 1
        with self.assertRaisesRegex(DisplayUnknown, "time_drift"):
            bind_display(c, io.BytesIO(data), lambda *_: probe)

    def test_multi_track_wrong_id_and_broken_entry(self):
        for args, why in [({"multiple": True}, "multiple_video_tracks"),
                          ({"entry": "jpeg"}, "unsupported_codec"),
                          ({"replacement": True}, "parameter_change")]:
            data, probe = sample(**args)
            with self.assertRaisesRegex(DisplayUnknown, why):
                inspect_video(io.BytesIO(data), probe)
        data, probe = sample()
        with self.assertRaises(DisplayUnknown):
            inspect_video(io.BytesIO(data[:-1]), probe)
        probe["streams"][0]["id"] = "0x2"
        with self.assertRaisesRegex(DisplayUnknown, "track_id"):
            inspect_video(io.BytesIO(data), probe)
        probe["streams"] *= 2
        with self.assertRaises(DisplayUnknown):
            inspect_video(io.BytesIO(data), probe)

    def test_aperture_and_fixed_point(self):
        a = record()
        m = a["meta"]
        m["aperture16"] = {n: list(m["track16"]) for n in ("clef", "prof", "enof")}
        m["clap"] = [144, 1, 256, 1, 0, 1, 0, 1]
        self.assertEqual(geometry(a)["basis"], "track_aperture")
        for seq, at in [(m["track16"], 0), (m["clap"], 4), (m["clap"], 6),
                        (m["aperture16"]["prof"], 1), (m["matrix"], 4)]:
            seq[at] += 1
            with self.assertRaises(DisplayUnknown):
                geometry(a)
            seq[at] -= 1

    def test_coded_padding_must_be_explained(self):
        a = record()
        a["headers"].update(pic_width_in_mbs_minus1=[9], frame_cropping_flag=[1],
                             frame_crop_left_offset=[0], frame_crop_right_offset=[8],
                             frame_crop_top_offset=[0], frame_crop_bottom_offset=[0])
        a["stream"]["coded_width"] = 160
        self.assertEqual(geometry(a)["coded"], [160, 256])
        for n in (7, 9):
            a["headers"]["frame_crop_right_offset"] = [n]
            with self.assertRaises(DisplayUnknown):
                geometry(a)

    def test_distinct_declaration_failures(self):
        for changes, reason in [({"aspect_ratio_info_present_flag": [1], "aspect_ratio_idc": [0]},
                                  "vui_unspecified"),
                                 ({"aspect_ratio_info_present_flag": [0, 1]}, "changed"),
                                 ({"vui_parameters_present_flag": [0]}, "vui_absent")]:
            a = record()
            a["headers"].update(changes)
            with self.assertRaisesRegex(DisplayUnknown, reason):
                geometry(a)
        for data in (b"", b"unrecognized", b"[trace_headers @ a] Failed"):
            with self.assertRaises(DisplayUnknown):
                parse_headers(data, clean_exit=True)
        a = record()
        del a["meta"]["clap"]
        with self.assertRaises(DisplayUnknown):
            geometry(a)

    def test_conflicting_explicit_paths(self):
        a = record()
        s = a["stream"]
        s.update(sample_aspect_ratio="1:1", display_aspect_ratio="9:16")
        a["headers"].update(aspect_ratio_info_present_flag=[1], aspect_ratio_idc=[1])
        a["meta"]["pasp"] = [1, 1]
        self.assertEqual(geometry(a)["source_sar"], "1")
        for owner, field, value in [(s, "sample_aspect_ratio", "0:1"),
                                    (s, "display_aspect_ratio", "4:3"),
                                    (a["meta"], "pasp", [5, 4]), (a["meta"], "pasp", [1, 0]),
                                    (a["headers"], "aspect_ratio_idc", [14])]:
            old, owner[field] = owner[field], value
            with self.assertRaises(DisplayUnknown):
                geometry(a)
            owner[field] = old

    def test_reflection_scale_and_auxiliary_are_not_fallback(self):
        for k, v in [(0, -U), (0, U*2), (2, 1), (6, 1), (8, 0)]:
            a = record()
            a["meta"]["matrix"][k] = v
            with self.assertRaises(DisplayUnknown):
                geometry(a)
        a = record()
        a["scan"]["auxiliary"] = 1
        with self.assertRaisesRegex(DisplayUnknown, "auxiliary_unverified"):
            geometry(a)
