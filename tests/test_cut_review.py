"""Planner/consumer agreement on replacement timing and rejected configurations."""
from unittest.mock import patch

from barlink_studio import finecut
from barlink_studio.cut_contract import InvalidCut, fingerprint, pack, reference, unpack
from barlink_studio.cut_review import consume
from cut_fixtures import chain, cover, related, replay, scope
import unittest


def setup_pair(focus=4, initial=1):
    s = scope()
    facts = cover(replay(s))
    facts["menu"]["v1"]["options"][0].update(usable=False, focus=initial)
    facts["menu"]["v4"]["options"][0]["focus"] = focus
    return s, facts


def readback(s, f, p):
    p["observation"] = fingerprint(f)
    body = pack(p)
    return consume(s, pack(f), reference(s, body), body)


class ReviewTests(unittest.TestCase):
    def test_changes_follow_selection(self):
        for initial, focus, expected in [(1, 0, 54), (1, 4, 50), (4, 4, 50),
                                         (4, 0, 54), (1, 90, 36)]:
            with self.subTest(initial=initial, focus=focus):
                s, f = setup_pair(focus, initial)
                ref, body, k, t = chain(s, f)
                p = unpack(body)
                a, b, c = p["shots"][:3]
                self.assertEqual(b["option"], "clip004")
                self.assertEqual([a["target"], b["target"], c["target"]],
                                 [[0, expected], [expected, 100], [100, 150]])
                self.assertEqual(a["frames"], [[8, 8+expected]])
                self.assertEqual(b["frames"], [[2, 108-expected]])
                self.assertEqual(t[expected-6][-1], ["v4", 2])
                self.assertEqual(p["effects"][0]["target"], [expected, expected+6])
                self.assertEqual(p["captions"][1]["target"], [54, 81])
                self.assertFalse(k["production"])
                self.assertEqual(ref["sha256"], k["plan"])

    def test_actual_rejection_reflows_prior(self):
        s, f = setup_pair()
        f["menu"]["v1"]["options"][0]["usable"] = True
        f["pairs"]["clip000|clip001"]["judgment"] = "MATCH"
        p = unpack(chain(s, f)[1])
        self.assertEqual(p["shots"][0]["target"], [0, 50])
        self.assertEqual(p["review"][1]["rejected"],
                         [["clip001", 6, "visual_match"], ["clip001", 0, "visual_match"]])
        p["review"][1]["rejected"][0][2] = "duration"
        with self.assertRaisesRegex(InvalidCut, "review"):
            readback(s, f, p)

    def test_shorter_lead_and_no_spare(self):
        s, f = setup_pair()
        f["menu"]["v4"]["options"][0]["through"] = 56
        self.assertEqual(unpack(chain(s, f)[1])["shots"][1]["target"], [52, 100])
        for m in f["menu"].values():
            m["options"][0]["usable"] = False
        ref, body = finecut.compile_cut(s, pack(f))
        self.assertEqual(unpack(body)["unresolved"][0], "quality")
        with self.assertRaises(InvalidCut):
            consume(s, pack(f), ref, body)

    def test_next_borrow_and_configuration(self):
        s, f = related(60, fade=True)
        p = unpack(chain(s, f)[1])
        self.assertEqual(p["review"][1]["rejected"], [["clip001", 6, "source_overlap"]])
        self.assertEqual(p["shots"][1]["transition"], 0)
        for fake in [[["clip001", 0, "source_overlap"]], [["clip001", 6, "duration"]],
                     p["review"][1]["rejected"]*2]:
            p["review"][1]["rejected"] = fake
            with self.assertRaises(InvalidCut):
                readback(s, f, p)

    def test_review_conflict_and_quality_lie(self):
        s, f = setup_pair()
        p = unpack(chain(s, f)[1])
        orig = p["review"][1]["rejected"]
        p["review"][1]["rejected"] = orig + [["clip004", 6, "duration"]]
        with self.assertRaisesRegex(InvalidCut, "review"):
            readback(s, f, p)
        p["review"][1]["rejected"] = orig
        f["menu"]["v1"]["options"][0]["usable"] = True
        with self.assertRaisesRegex(InvalidCut, "review"):
            readback(s, f, p)
        p["review"][1]["rejected"][0][2] = "scene_change"
        with self.assertRaisesRegex(InvalidCut, "review"):
            readback(s, f, p)
        f["menu"]["v1"]["options"][0]["scene"] = "scene0"
        self.assertFalse(readback(s, f, p)[0]["production"])

    def test_multiple_substitutions(self):
        s = scope(10)
        f = cover(replay(s))
        for k in range(1, 4):
            f["menu"][f"v{k}"]["options"][0]["usable"] = False
        p = unpack(chain(s, f)[1])
        self.assertEqual([x["option"] for x in p["shots"]],
                         ["clip000", "clip004", "clip007", "clip008"])
        self.assertEqual([x["target"][0] for x in p["shots"]], [0, 50, 102, 152])

    def test_retry_ceiling(self):
        s, f = setup_pair()
        with patch.object(finecut, "MAX_REVIEWS", 2):
            ref, body = finecut.compile_cut(s, pack(f))
        p = unpack(body)
        self.assertEqual(p["unresolved"][0], "review_budget")
        self.assertEqual(p["audio"]["narration"], s["voice"])
        with self.assertRaisesRegex(InvalidCut, "unresolved"):
            consume(s, pack(f), ref, body)
