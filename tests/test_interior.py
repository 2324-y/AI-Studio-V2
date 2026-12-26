"""Box fixtures exercise the adapter, including reordered B pictures and high offsets."""
from dataclasses import replace
from fractions import Fraction
import hashlib
import io
import json
import struct
import unittest

from barlink_studio.frame_clock import DisplayClock, MappingUnknown, decode_clock, probe_interior
from barlink_studio.video_probe import INTERIOR_TOOLS, DisplayUnknown, bind_display, bind_interior
from test_video_probe import box, u, IDENTITY, U


def fixture(*, duration=79, rate=65536, edits=1, offset=2**32-20, version=0):
    config = b"\1"+bytes(20)+b"\3\3"
    for x in (32, 33, 34):
        config += bytes([x, 0, 1, 0, 2, 2*x, 1])
    picture = u(2)+b"\2\1"
    data = box("mdat", picture*4)
    image = bytes(7)+b"\1"+bytes(16)+struct.pack(">HH", 144, 256)+bytes(50)
    table = box("stsd", u(0)+u(1)+box("hvc1", image+box("hvcC", config)))
    table += box("stts", u(0)+u(1)+u(4)+u(20))
    table += box("ctts", u(version << 24)+u(4)+b"".join(u(1)+u(x) for x in (0, 20, offset, 0)))
    table += box("stsz", u(0)+u(6)+u(4))+box("stsc", u(0)+u(1)+u(1)+u(4)+u(1))
    matrix = struct.pack(">9i", *IDENTITY)
    head = box("mvhd", bytes(12)+u(600)+u(duration)+bytes(16)+matrix)
    track = box("tkhd", bytes(12)+u(1)+u(0)+u(duration)+bytes(16)+matrix+u(144*U)+u(256*U))
    track += box("edts", box("elst", u(0)+u(edits)+(u(duration)+u(0)+u(rate))*edits))
    media = box("mdhd", bytes(12)+u(600)+u(80))+box("hdlr", bytes(8)+b"vide")
    media += box("minf", box("stbl", table))
    data += box("moov", head+box("trak", track+box("mdia", media)))
    stream = dict(index=0, id="0x1", codec_name="hevc", codec_tag_string="hvc1",
                  width=144, height=256, coded_width=144, coded_height=256, nb_frames="4",
                  disposition={"attached_pic": 0}, time_base="1/600", start_pts=0, duration_ts=duration)
    packets = [dict(pos=str(8+i*6), size="6", pts=t, dts=i*20-40, duration=20,
                    stream_index=0, flags="___") for i, t in enumerate([0, 40, 20, 60])]
    fields = dict(chroma_format_idc=[1], pic_width_in_luma_samples=[144],
                  pic_height_in_luma_samples=[256], conformance_window_flag=[0],
                  vui_parameters_present_flag=[1], aspect_ratio_info_present_flag=[0],
                  default_display_window_flag=[0])
    frames = [dict(pts=p["pts"], pkt_pos=p["pos"], pkt_size=p["size"], stream_index=0,
                   width=144, height=256, duration=20) for p in sorted(packets, key=lambda p: p["pts"])]
    return data, dict(streams=[stream], packets=packets, fields=fields), dict(
        streams=[dict(stream, codec_type="video")], frames=frames)


def bind(data, capture, full, clean=True, tools=INTERIOR_TOOLS):
    return bind_interior(DisplayClock, "src", hashlib.sha256(data).hexdigest(), io.BytesIO(data),
                         lambda *_: capture, json.dumps(full).encode(), clean_exit=clean, tools=tools)[0]


class InteriorTests(unittest.TestCase):
    def test_strict_unchanged(self):
        data, capture, full = fixture()
        c = bind(data, capture, full)
        with self.assertRaises(MappingUnknown):
            decode_clock("src", c.sha256, json.dumps(full).encode(), clean_exit=True)
        with self.assertRaises(DisplayUnknown):
            bind_display(c, io.BytesIO(data), lambda *_: capture)
        self.assertEqual(c.clock_fields()["pts"], [0, 20, 40, 60])
        self.assertEqual(c.proxy([Fraction(59, 600)])[0], [2])
        with self.assertRaises(MappingUnknown):
            c.proxy([Fraction(60, 600)])
        with self.assertRaises(MappingUnknown):
            c.range_args("local", (144, 256), 0, 4)
        self.assertIn("end_frame=3,", " ".join(c.video_args("local", (144, 256))))
        self.assertIn("pkt_pos", " ".join(probe_interior("local")))

    def test_not_tolerance(self):
        for change in (dict(duration=81), dict(duration=80), dict(duration=78), dict(rate=65535),
                       dict(edits=2), dict(offset=20), dict(version=1)):
            with self.subTest(change=change), self.assertRaises(DisplayUnknown):
                bind(*fixture(**change))

    def test_bad_display_and_packet_evidence(self):
        for group, field, bad in (("frames", "pts", 0), ("frames", "height", 300),
                                  ("frames", "pkt_pos", "8"), ("frames", "decode_error_flags", 1),
                                  ("frames", "duration", 21), ("frames", "stream_index", 2),
                                  ("packets", "flags", "_D_"), ("packets", "dts", -19),
                                  ("packets", "pts", 20), ("packets", "duration", 19)):
            data, capture, full = fixture()
            (capture if group == "packets" else full)[group][1][field] = bad
            with self.subTest(group=group, field=field), self.assertRaises(DisplayUnknown):
                bind(data, capture, full)
        data, capture, full = fixture()
        capture["packets"].pop()
        with self.assertRaises(DisplayUnknown):
            bind(data, capture, full)

    def test_stale_binding(self):
        c = bind(*fixture())
        for changed in (replace(c, tail=61), replace(c, stream=1), replace(c, sha256="0"*64),
                        replace(c, proof=replace(c.proof, revision="old"))):
            with self.assertRaises(DisplayUnknown):
                changed.matches(c.clock_fields())
        with self.assertRaises(DisplayUnknown):
            bind(*fixture(), clean=False)
        with self.assertRaises(DisplayUnknown):
            bind(*fixture(), tools=INTERIOR_TOOLS[::-1])
