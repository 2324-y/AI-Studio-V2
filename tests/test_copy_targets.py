"""Same narration / scoped original-frame exclusions. No provider or media."""
import unittest

from barlink_studio.accounts import Rejected
from barlink_studio.cut_bridge import available_menu, check_contributions
from barlink_studio.cut_contract import InvalidCut, pack, unpack
from cut_fixtures import chain, cover, replay, scope


class CopyTargets(unittest.TestCase):
    def test_replay_competes_then_moves(self):
        s = scope(samples=96000)
        f = cover(replay(s, multi=False))
        for source in f["menu"].values():
            source["options"][0]["action"] = "show"
        raw = pack(f)
        _, plan, _, first = chain(s, f)
        self.assertEqual(chain(s, f)[1], plan)
        used = {(s["pool"][0]["sha256"], 8)}
        rest = unpack(available_menu(s, raw, used))
        second = chain(s, rest)[3]
        self.assertEqual((first[0][0][0], second[0][0][0]), ("v0", "v1"))
        check_contributions(s, second, used)
        self.assertEqual(raw, pack(f))

    def test_borrow_only_collision(self):
        s = scope()
        _, _, _, rows = chain(s, cover(replay(s)))
        pair = next(row for row in rows if len(row) == 2)
        version, frame = pair[1]
        source = next(p["sha256"] for p in s["pool"] if p["version"] == version)
        used = {(source, frame)}
        with self.assertRaises(Rejected):
            check_contributions(s, rows, used)
        self.assertEqual(sum(pair[1] in row for row in rows), 1)

    def test_known_alias(self):
        s = scope()
        s["pool"][1]["sha256"] = s["pool"][0]["sha256"]
        with self.assertRaises(Rejected):
            check_contributions(s, [[("v1", 7)]], {(s["pool"][0]["sha256"], 7)})

    def test_protected_and_adjacent(self):
        s = scope()
        f = cover(replay(s))
        f["menu"]["v2"]["options"][0]["usable"] = False
        m = unpack(available_menu(s, pack(f), {(s["pool"][0]["sha256"], 7)}))["menu"]
        self.assertTrue(m["v0"]["options"][0]["usable"])
        self.assertFalse(m["v2"]["options"][0]["usable"])
        check_contributions(s, [[("v0", 8)]], {(s["pool"][0]["sha256"], 7)})

    def test_exhaustion_fails_closed(self):
        s = scope(1, samples=96000)
        facts = replay(s, multi=False)
        used = {(s["pool"][0]["sha256"], 8)}
        with self.assertRaises(InvalidCut):
            chain(s, unpack(available_menu(s, pack(facts), used)))
        with self.assertRaises(Rejected):
            check_contributions(s, [[("foreign", 1)]], set())
