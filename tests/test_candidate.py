"""No local artifacts, database or media runtime required."""
from copy import deepcopy
import unittest

from barlink_studio.candidate_qc import frames, timing
from barlink_studio.candidate_review import compare


class CandidateReview(unittest.TestCase):
    def setUp(self):
        self.probe = dict(container="mov,mp4", major="isom", video=["h264",1080,1920,"30/1","1/90000"],
                          sar="1:1", geometry=dict(effective_sar="1", rotation=0, aspect="9/16"), rotate=[0], display=[[0,1080,1920,"I"], [3000,1080,1920,"B"]],
                          track=["aac",1,"48000","1/48000",0,1601], packets=[[-1024,1024],[0,1024],[1024,577]],
                          skip=1024, decoded=2048)
        self.ref = dict(samples=1601, sequence=[dict(links=[["v", i, 7]], layers=["a"]) for i in range(2)],
                        allowed={"v":2}, kind="numbered", events=[], mix="m", bed="b")
        self.obs = dict(probe=self.probe, images=[
            dict(frame=i, pts=i*3000, marks=[["v",i,235]], layers={"a":[50,1,80]}, mae=1) for i in range(2)],
            audio=dict(events=[], windows=[dict(start=0,end=1601,voice=None,total=None,music=None)]*3,
                       peak=0, silence=True, error=None, dbtp=None, reference_dbtp=None, mix="m", bed="b"))

    def test_limit(self):
        self.assertEqual(frames(2880000), 1800)
        for n in (True, 0, 2880001):
            self.assertRaises(ValueError, frames, n)

    def test_tail(self):
        z = timing(self.probe, 1601)
        self.assertEqual((z["tail"], z["pad"], z["skip"]), (1599,447,1024))

    def test_invalid_clock(self):
        for bad in (dict(rotate=[90]), dict(decoded=1600), dict(skip=0), dict(sar="2:1")):
            self.assertRaises(ValueError, timing, dict(self.probe, **bad), 1601)

    def test_pts(self):
        self.probe["display"][1][0] -= 1
        self.assertRaises(ValueError, timing, self.probe, 1601)

    def test_no_authority(self):
        v = compare(self.ref, self.obs)
        self.assertEqual(v["qc"], "PASS")
        self.assertEqual(v["K2"], "pending")
        self.assertFalse(v["production"] or v["download"] or v["publish"])

    def test_no_reading(self):
        self.obs["images"][0]["marks"] = []
        self.assertEqual(compare(self.ref, self.obs)["qc"], "UNKNOWN")

    def test_foreign_frames(self):
        for marks in ([["v",1,235]], [["u",0,235]], [["v",0,100]]):
            c = deepcopy(self.obs)
            c["images"][0]["marks"] = marks
            self.assertEqual(compare(self.ref, c)["qc"], "FAIL")

    def test_silent_static(self):
        self.obs["images"][1]["marks"][0][1] = 0
        self.ref["sequence"][1]["links"][0][1] = 0
        self.assertEqual(compare(self.ref,self.obs)["qc"], "PASS")

    def test_window_missing(self):
        self.obs["audio"]["windows"].pop()
        self.assertEqual(compare(self.ref,self.obs)["qc"], "UNKNOWN")

    def test_unmarked(self):
        self.ref["kind"] = "unmarked"
        self.assertEqual(compare(self.ref,self.obs)["qc"], "UNKNOWN")
