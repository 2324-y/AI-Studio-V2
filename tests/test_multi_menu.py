"""Canonical multi-source admission and bounded fixture evidence."""
from copy import deepcopy
import unittest

from barlink_studio.cut_contract import (
    InvalidCut, assemble_menu, attach_fixture_pairs, fingerprint, observations, pack, sha, unpack,
)
from barlink_studio.cut_review import consume
from barlink_studio.finecut import compile_cut, visual_workset
from cut_fixtures import replay, scope


def pool(n=2):
    s = scope(n, 144000)
    f = replay(s)
    f["cues"] = f["cues"][:2]
    f["cues"][1].update(start=76800, end=110000, topic="second")
    for i, item in enumerate(f["menu"].values()):
        opt = item["options"][0]
        opt.update(id="window00", focus=0)
        if i:
            opt["topic"] = "second"
    return s, f


def assemble(s, f):
    return assemble_menu(s, f["language"], f["cues"], f["menu"], schema=f["schema"])


def proof():
    return dict(origin="truth", status="success", judgment="DISTINCT",
                ranges=[[0, 180], [0, 180]], match=None)


class AssemblyTests(unittest.TestCase):
    def test_collision_and_order(self):
        s, f = pool()
        with self.assertRaises(InvalidCut):
            observations(s, pack(f))
        raw, trace = assemble(s, f)
        self.assertEqual(set(trace.values()), {("v0", "window00"), ("v1", "window00")})
        other = deepcopy(s)
        other["pool"].reverse()
        other["context"]["allowlist"] = fingerprint(other["pool"])
        f["menu"] = dict(reversed(f["menu"].items()))
        self.assertEqual(trace, assemble(other, f)[1])
        with self.assertRaises(InvalidCut):
            observations(other, raw)
        del f["menu"]["v1"]
        with self.assertRaises(InvalidCut):
            assemble(s, f)

    def test_local_order_and_nonmutation(self):
        s, f = pool()
        item = f["menu"]["v1"]
        item["options"].append(dict(item["options"][0], id="window01", through=179))
        before = pack(f)
        a = assemble(s, f)
        self.assertEqual(before, pack(f))
        item["options"].reverse()
        self.assertEqual(a, assemble(s, f))
        item["options"][0]["id"] = "window00"
        with self.assertRaises(InvalidCut):
            assemble(s, f)

    def test_alias_is_not_a_new_source(self):
        s, f = pool()
        s["pool"][1]["sha256"] = f["menu"]["v1"]["sha256"] = s["pool"][0]["sha256"]
        s["context"]["allowlist"] = fingerprint(s["pool"])
        raw, trace = assemble(s, f)
        self.assertEqual(len(trace), 2)
        self.assertEqual(visual_workset(s, raw, limit=2), ([], False))
        plan = unpack(compile_cut(s, raw)[1])
        self.assertIn("source_overlap", plan["unresolved"])

    def test_real_view_cannot_import_fixture(self):
        s, f = pool()
        f["schema"] = "display-observations.1"
        for k, m in f["menu"].items():
            m["display"] = fingerprint(k)
        raw, _ = assemble(s, f)
        with self.assertRaisesRegex(InvalidCut, "fixture_only"):
            attach_fixture_pairs(s, raw, sha(raw), {})
        f["menu"]["v0"]["proxy"] = [180]
        with self.assertRaises(InvalidCut):
            assemble(s, f)

    def test_bounded_direct_evidence(self):
        s, f = pool(4)
        raw, trace = assemble(s, f)
        keys, capped = visual_workset(s, raw, limit=1)
        self.assertTrue(capped)
        self.assertEqual(len(keys), 1)
        k, = keys
        self.assertEqual({trace[x][0] for x in k.split("|")}, {"v0", "v1"})
        with self.assertRaises(InvalidCut):
            attach_fixture_pairs(s, raw, sha(raw), {"|".join(k.split("|")[::-1]): proof()})
        with self.assertRaises(InvalidCut):
            attach_fixture_pairs(s, raw, "0"*64, {k: proof()})
        bound = attach_fixture_pairs(s, raw, sha(raw), {k: proof()})
        with self.assertRaises(InvalidCut):
            attach_fixture_pairs(s, bound, sha(bound), {k: proof()})
        ref, body = compile_cut(s, bound)
        receipt, _ = consume(s, bound, ref, body)
        self.assertFalse(receipt["production"])
        self.assertEqual(receipt["k2"], "pending")
        self.assertEqual(unpack(body)["shots"][1]["transition"], 6)

    def test_loan_outside_proof_requires_direct_or_gap(self):
        s, f = pool()
        raw, trace = assemble(s, f)
        k = visual_workset(s, raw, limit=1)[0][0]
        row = proof()
        side = next(i for i, x in enumerate(k.split("|")) if trace[x][0] == "v1")
        for lo in (8, 9):
            row["ranges"][side][0] = lo
            bound = attach_fixture_pairs(s, raw, sha(raw), {k: row})
            ref, body = compile_cut(s, bound)
            plan = unpack(body)
            if lo == 8:
                self.assertEqual(plan["shots"][1]["transition"], 0)
                consume(s, bound, ref, body)
            else:
                self.assertEqual(plan["gap"], [48, 90])
                with self.assertRaises(InvalidCut):
                    consume(s, bound, ref, body)
