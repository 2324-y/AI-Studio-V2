"""Frozen voice / output binding. Stub storage only, keep submission rules real."""
import json
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace as Row
from unittest.mock import Mock, patch
from uuid import UUID

from barlink_studio import submission
from barlink_studio.accounts import Rejected
from barlink_studio.admission import frame_keys
from barlink_studio.cut_bridge import goal_for, check_contributions, prior_contributions
from barlink_studio.volume import Refused


def frozen(n, count, samples=2880000, visuals=2):
    voices = [f"n{i}" for i in range(n)]
    movies = [f"v{i}" for i in range(visuals)]
    plan = dict(count=count, groups=[dict(voices=voices[::-1], visuals=movies)], rules=[])
    roles = [("bg", "BGM"), ("ref", "REFERENCE"), ("fx", "SFX")]
    roles += [(v, "NARRATION") for v in voices] + [(v, "VISUAL") for v in movies]
    rows = [(v+"a", v, r, "VALID", f"{i:064x}", 8, samples, 48000, 1, i)
            for i, (v, r) in enumerate(roles)]
    facts = [(v, UUID(int=i+1), i, 8, rows[i][4]) for i, (v, _) in enumerate(roles)]
    db = Mock()
    db.execute.side_effect = [Mock(fetchall=lambda: rows), Mock(fetchone=lambda: None),
                              Mock(fetchall=lambda: facts), Mock(fetchone=lambda: [True])]
    vol = Row(bound=lambda _: None, root=Path("."), volume_id=1,
              read=lambda *_: nullcontext())
    svc = Row(volume=vol, limits=Row(seconds=60, visuals=100))
    with patch.multiple(submission, read_mode=lambda *_a, **_k: Row(mode="NORMAL", revision=1),
                        session_owner=lambda *_: "owner", plain=lambda _: Row(st_size=8, st_mtime_ns=1),
                        lock_draft=lambda *_: (1, None, plan, "OPEN", True)):
        return json.loads(submission._build(db, svc, "session", "draft").payload)


class MultiVoice(unittest.TestCase):
    def test_snapshot_count_and_auxiliary_tracks(self):
        for n, count in [(1, 1), (1, 2), (1, 20), (2, 2), (20, 20)]:
            with self.subTest(voices=n, outputs=count):
                doc = frozen(n, count)
                self.assertEqual(count, len(doc["targets"]))
                self.assertEqual(len(doc["assets"]), n+5)
                for i in range(count):
                    g = goal_for(doc, i+1, f"n{i % n}")
                    self.assertEqual((g["samples"], g["rate"]), (2880000, 48000))
                    self.assertEqual([a["version"] for a in g["allowed"]], ["v0", "v1"])

    def test_count_and_clock_rejections(self):
        for n, count in [(21, 21), (21, 20), (2, 1), (2, 3), (1, 21), (1, True)]:
            with self.assertRaises(Refused):
                frozen(n, count)
        for samples in (0, -1, 2880001):
            with self.assertRaises(Refused):
                frozen(2, 2, samples)
        self.assertEqual(len(frozen(1, 1, visuals=100)["targets"][0]["allowed"]), 100)
        with self.assertRaises(Refused):
            frozen(1, 1, visuals=101)

    def test_stable_identity_not_row_position(self):
        doc = frozen(2, 2)
        doc["targets"].reverse()
        self.assertEqual(goal_for(doc, 1, "n0")["number"], 1)
        with self.assertRaises(Rejected):
            goal_for(doc, 1, "n1")
        doc["targets"][1]["number"] = 2
        with self.assertRaises(Rejected):
            goal_for(doc, 2, "n1")

    def test_empty_failure_between_publications(self):
        doc = frozen(3, 3)
        ctx = dict(batch="b", account="a")
        event = dict(batch="b", owner="a", target="p", frames=[[0, "v0", 8]])
        rows = [("VERIFIED", "r", "r", event, 1, "p", False),
                ("WAITING", None, None, None, 2, "q", True)]
        self.assertEqual(prior_contributions(doc, ctx, rows), frame_keys(doc, 1, event["frames"]))

    def test_no_skip_without_unambiguous_empty_failure(self):
        doc = frozen(2, 2)
        for index, value in [(0, "REVIEW"), (0, "VERIFIED"), (1, "r"), (2, "p"),
                             (3, {}), (6, False), (6, None)]:
            row = ["WAITING", None, None, None, 1, "q", True]
            row[index] = value
            with self.subTest(index=index, value=value), self.assertRaises(Rejected):
                prior_contributions(doc, dict(batch="b", account="a"), [row])

    def test_alias_and_borrowed_overlap(self):
        doc = frozen(2, 2)
        a, b = doc["assets"][-2:]
        b["sha256"] = a["sha256"]
        one, two = doc["targets"]
        one["allowed"] = one["allowed"][:1]
        two["allowed"] = two["allowed"][1:]
        used = frame_keys(doc, 1, [[5, "v0", 8]])
        self.assertEqual(used, frame_keys(doc, 2, [[9, "v1", 8]]))
        with self.assertRaises(Rejected):
            frame_keys(doc, 1, [[0, "v1", 8]])
        with self.assertRaises(Rejected):
            frame_keys(doc, 1, [[0, "v0", 8], [1, "v0", 8]])
        scope = {"pool": [dict(version="other", sha256="other"), b]}
        check_contributions(scope, [[("v1", 9)]], used)
        with self.assertRaises(Rejected):
            check_contributions(scope, [[("other", 1), ("v1", 8)]], used)
