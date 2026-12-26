"""Isolated Core and audio invariants. No media tools or external resources."""
import unittest
from dataclasses import dataclass
from types import SimpleNamespace
from uuid import uuid4

from barlink_studio.cut_contract import InvalidCut, fingerprint, pack, sha, unpack
from barlink_studio.mix_contract import binding, fold, plan, reference
from barlink_studio.mix_render import blocks, mix
from barlink_studio.mix_review import reconcile
from barlink_studio.music_library import Library


def scope(samples=24000):
    return dict(context=dict(account="owner", batch="batch", output="one"),
                voice=dict(sha256="f"*64, rate=48000, samples=samples, version="v1", asset="a"))


def library(*ids, approved=True, role="opening_music", length=192000):
    entries, tracks = {}, []
    for name in ids:
        item = SimpleNamespace(version="r1", sha256=sha(name.encode()), role=role,
                               readable=True, production=False)
        entries[name] = item
        tracks.append(dict(id=name, version="r1", sha256=item.sha256, style="light",
                           energy="mid", start=0, end=length, scope="local",
                           purpose="opening_music", approved=approved, qc="pass"))
    catalog = SimpleNamespace(entries=entries, digest="d"*64)
    body = pack(dict(revision=1, library=catalog.digest, tracks=tracks))
    return Library(catalog, body, sha(body))


class SelectionTests(unittest.TestCase):
    def test_replay_and_isolation(self):
        lib = library("two", "one")
        s = scope()
        first = lib.select(s, "light")
        self.assertEqual(unpack(first)["track"]["id"], "one")
        s["context"]["output"] = "two"
        self.assertEqual(lib.select(s, "light"), first)
        self.assertEqual(lib.decisions, 1)
        s["context"]["batch"] = "other"
        self.assertNotEqual(lib.select(s, "light"), first)
        s["context"]["account"] = "other"
        lib.select(s, "light")
        s["voice"]["version"] = "v2"
        lib.select(s, "light")
        self.assertEqual(lib.decisions, 4)

    def test_no_substitution(self):
        lib = library("one")
        for old in ("showcase", "mystery"):
            with self.assertRaisesRegex(InvalidCut, "generation_deferred"):
                lib.select(scope(), old)
        ref = uuid4()
        self.assertEqual(lib.select(scope(), "existing", approved=ref),
                         dict(generate=False, reference=str(ref)))
        self.assertEqual(unpack(lib.select(scope(), "none"))["reason"], "not_requested")
        self.assertEqual(unpack(lib.select(scope(100), "light"))["reason"], "too_short")

    def test_closed_scope(self):
        for lib in (library(), library("one", approved=False), library("one", length=19200)):
            self.assertIsNone(unpack(lib.select(scope(), "light"))["track"])
            with self.assertRaises(InvalidCut):
                lib.select(scope(), "light", required=True)
            with self.assertRaises(InvalidCut):
                lib.select(scope(), "light", access="production")
        with self.assertRaises(InvalidCut):
            library("one", role="sound_effect")

    def test_approval_and_scope(self):
        @dataclass
        class Permit:
            batch: str
            input_digest: str
            k1_digest: str
        lib = library("one")
        s = scope()
        p = Permit("batch", fingerprint(s), "a"*64)
        payload = pack(dict(events=[], bound=dict(context=s["context"], permit=vars(p),
                                                samples=24000, production=False)))
        choice = lib.select(s, "light")
        binding(s, p, payload, choice, lib.digest)
        with self.assertRaises(InvalidCut):
            binding(s, p, payload, choice, library("one", approved=False).digest)
        s["voice"]["sha256"] = "b"*64
        with self.assertRaises(InvalidCut):
            binding(s, p, payload, choice, lib.digest)

    def test_clock_limit(self):
        with self.assertRaises(InvalidCut):
            library("one").select(scope(2880001), "light")


class MixTests(unittest.TestCase):
    def setUp(self):
        self.bound = dict(samples=24001, events=[])
        self.v = b"\x08\x02"*24001
        self.m = b"\x00\x10"*24001
        self.fx = bytes(len(self.v))
        self.body = plan(self.bound, self.v, self.fx, self.m)

    def test_exact(self):
        z, y = next(blocks(self.body, self.v, self.fx, self.m))
        r = reconcile(reference(self.body), self.body, self.bound, self.v, self.fx, self.m, y, z)
        self.assertEqual((r["samples"], r["frames"]), (24001, 16))
        for bad in (z[2:], y, z[:-2]+bytes(2)):
            with self.assertRaises(InvalidCut):
                reconcile(reference(self.body), self.body, self.bound, self.v, self.fx, self.m, y, bad)

    def test_lost_authority(self):
        ref = reference(self.body)
        for cmd in (ref, bytes(4097), b"", ref+b"x"):
            with self.assertRaisesRegex(InvalidCut, "reference"):
                mix(cmd, ref, self.body, (), None, lambda p: False, *([None]*9))

    def test_stem_switch(self):
        with self.assertRaises(InvalidCut):
            next(blocks(self.body, self.fx, self.v, self.m))

    def test_phase(self):
        pos = (300000).to_bytes(3, "little")
        neg = (-300000).to_bytes(3, "little", signed=True)
        self.assertEqual(len(fold(pos+pos)), 2)
        with self.assertRaisesRegex(InvalidCut, "phase"):
            fold(pos+neg)

    def test_overload(self):
        x = b"\xff\x7f"*24001
        with self.assertRaisesRegex(InvalidCut, "clip"):
            next(blocks(plan(self.bound, x, self.fx, self.m), x, self.fx, self.m))
