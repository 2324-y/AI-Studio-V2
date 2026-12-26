"""Purpose selection remains upstream of the unchanged planner and independent K1."""
from dataclasses import replace
from unittest import TestCase

from barlink_studio.workers import analysis as an
from barlink_studio import cut_contract as cc, cut_review, finecut
from cut_fixtures import scope


def source(n=210):
    return an.WindowSource("v0", cc.fingerprint(0), "scope", cc.fingerprint(2),
                           tuple(range(n+1)), 30, True, True)


def sample(pin):
    for i in range(len(pin.pts)-1):
        grid = bytearray([45 if i < 90 else 170]*576)
        if 12 <= i < 56:
            for y in range(7, 25):
                for x in range(4, 14):
                    grid[y*18+x] += 10 if (x+i)%4 < 2 else 1
        yield i, bytes(grid), bytes([50, 130, 175, 140])*9216


def build(pin, frames=(90,), fact=None):
    return an.purpose_windows(pin, sample(pin), frames, topic="unit", cut_delta=32,
                              limit=300, fact=fact)


def select(pool, purpose, occupied=(), require_action=None):
    s = scope(1, samples=144000)
    pin = pool.quality.source
    menu, request, reason = pool.menu(pin, scene="one", purpose=purpose, frames=90,
                                      occupied=occupied, require_action=require_action)
    cue = dict(start=0, end=144000, topic="unit", action=request, stage="setup", text="See")
    def compile_one():
        raw, _ = cc.assemble_menu(s, "en", [cue], {"v0": menu}, schema="display-observations.1")
        ref, body = finecut.compile_cut(s, raw)
        k1, timeline = cut_review.consume(s, raw, ref, body)
        return raw, body, k1, tuple(r[0][1] for r in timeline)
    result = compile_one()
    menu["options"].reverse()
    if result != compile_one():
        raise AssertionError("permutation")
    return result, request, reason


class PurposeTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pin = source()
        cls.pool = build(cls.pin)

    def test_purpose_only(self):
        p, mode, status = select(self.pool, "operate")
        q, _, other = select(self.pool, "display")
        self.assertEqual((mode, status, other), ("local_hold", "observed", "observed"))
        self.assertEqual(cc.unpack(p[0])["menu"], cc.unpack(q[0])["menu"])
        self.assertFalse(set(p[3]) & set(q[3]))
        self.assertFalse(p[2]["production"])
        self.assertEqual(q[2]["k2"], "pending")
        self.assertEqual(select(self.pool, "neutral")[0][3], q[3])

    def test_claim_and_alternate(self):
        used = select(self.pool, "operate")[0][3]
        alt, _, info = select(self.pool, "operate", used)
        self.assertEqual(info, "technical_fallback")
        self.assertTrue(set(used).isdisjoint(alt[3]))
        self.assertEqual(alt[2]["status"], "isolated_pass")
        with self.assertRaisesRegex(ValueError, "pool_exhausted"):
            select(self.pool, "display", range(210))

    def test_legacy_unchanged(self):
        q = an.quality_windows(self.pin, sample(self.pin), [90], cut_delta=32, limit=300)
        self.assertEqual(self.pool.quality, q)
        self.assertEqual(self.pool, build(self.pin))
        pool = build(self.pin, (90, 42, 48, 42))
        self.assertEqual(pool, build(self.pin, (48, 90, 42)))
        self.assertLessEqual(len(pool.retained), 20)
        self.assertEqual({x.frames for x in pool.selection().ranked}, {42, 48, 90})

    def test_required_fact(self):
        fact = an.ActionFact(self.pin, "unit", "press", "scoped_observation", 12, 56, 75)
        with self.assertRaisesRegex(ValueError, "action_unknown"):
            select(self.pool, "operate", require_action="press")
        pool = build(self.pin, fact=fact)
        chosen, _, _ = select(pool, "operate", require_action="press")
        self.assertTrue(fact.covers(chosen[3]))
        for bad in (replace(fact, origin="truth"), replace(fact, origin="test"),
                    replace(fact, topic="other"), replace(fact, stop=211),
                    replace(fact, source=replace(self.pin, version="stale"))):
            with self.assertRaisesRegex(ValueError, "fact"):
                build(self.pin, fact=bad)
        with self.assertRaisesRegex(ValueError, "action_unknown"):
            select(build(self.pin, fact=replace(fact, stop=99)), "operate", require_action="press")

    def test_clock_and_authorization(self):
        for pin in (replace(self.pin, authorized=False), replace(self.pin, usable=False)):
            self.assertFalse(build(pin).retained)
        for n in (42, 48, 90):
            self.assertFalse(build(source(n-1), (n,)).retained)
            self.assertEqual(len(build(source(n), (n,)).retained), 1)
        a = replace(source(5), pts=(9, 10, 12, 13, 15, 17))
        q = build(a, (8,)).selection()
        self.assertEqual(q.indices(q.ranked[0]), (0, 1, 1, 2, 3, 3, 4, 4))
        self.assertEqual(build(a, (8,)).motions[0].repeated, 3)
        with self.assertRaises(ValueError):
            q.check(q.ranked[0], a, tuple(range(8)), speed=(1, 1), borrow=6, cut_delta=32)
        with self.assertRaises(ValueError):
            self.pool.menu(replace(self.pin, grant="old"), purpose="operate", scene="one", frames=90)

    def test_missing_or_partial(self):
        for budget, state in ((210, "missing_frame"), (209, "budget")):
            p = an.purpose_windows(self.pin, (), [90], topic="unit", cut_delta=32, limit=budget)
            self.assertEqual(p.quality.status, state)
            self.assertFalse(p.retained)


class BackupTests(TestCase):
    def seats(self, *, protected=False):
        # Both tail windows cover [251,262). Dropping either is safe, both is not.
        starts = [12*i for i in range(16)] + [239, 262, 250, 251, 300, 320]
        rows = tuple(an.Rated(b, b+12, 12, 1, 90, 90, 90, False, 99-i//2)
                     for i, b in enumerate(starts))
        kinds = ("local_hold", "steady") + ("unresolved",)*18 + ("local_hold", "steady")
        original = {i: "spread" if protected or i < 18 else "reserve" for i in range(20)}
        return rows, kinds, original

    def test_joint_redundancy(self):
        r, labels, keep = self.seats()
        pin = source(350)
        result = an._with_backups(r, labels, pin, keep)
        self.assertEqual(set(result), set(range(19)) | {20})
        self.assertEqual(result[20], "backup")
        self.assertEqual(len(keep), 20)
        def coverage(ids):
            return set().union(*(set(an._display_indices(pin, r[i])) for i in ids))
        self.assertTrue(coverage(keep) <= coverage(result))
        self.assertFalse(coverage(keep) <= coverage(set(range(18)) | {20, 21}))

    def test_protected_and_already_covered(self):
        rows, labels, keep = self.seats(protected=True)
        self.assertEqual(keep, an._with_backups(rows, labels, source(350), keep))
        rows, labels, keep = self.seats()
        labels = labels[:2] + labels[:2] + labels[4:]
        self.assertEqual(keep, an._with_backups(rows, labels, source(350), keep))

    def test_duplicate_class_and_filters(self):
        r, labels, _ = self.seats()
        keep = {0: "quality", 1: "steady"}
        tail = (replace(r[20], begin=11, stop=23), replace(r[20], dropout=True),
                replace(r[20], quality=83), replace(r[20], frames=11))
        picked = an._with_backups(r[:2]+tail, labels[:2]+("local_hold",)*4, source(350), keep)
        self.assertEqual(picked, keep)

    def test_same_score_demands_and_order(self):
        def flat():
            for i in range(300):
                yield i, bytes([100])*576, bytes([100])*36864
        def gen(d):
            return an.purpose_windows(source(300), flat(), d, topic="unit",
                                      cut_delta=32, limit=300)
        a = gen([48, 42, 90])
        self.assertEqual(a, gen([90, 48, 42, 48]))
        self.assertEqual(len(a.retained), 20)
        self.assertEqual(len({r.quality for r in a.selection().ranked}), 1)
        self.assertEqual({r.frames for r in a.selection().ranked}, {42, 48, 90})

    def test_occupied_residence_and_borrow(self):
        pin = replace(source(6), pts=(0, 2, 3, 5, 6, 7, 9))
        pool = build(pin, (9,))
        q = pool.selection()
        ix = q.indices(q.ranked[0])
        self.assertEqual(ix, (0, 0, 1, 2, 2, 3, 4, 5, 5))
        # Occupancy ledger flattened from a transition with two contributing sources.
        timeline = ((("other", 88), ("v0", 5)),)
        occupied = {j for frame in timeline for k, j in frame if k == pin.version}
        with self.assertRaisesRegex(ValueError, "pool_exhausted"):
            pool.menu(pin, scene="one", purpose="display", frames=9, occupied=occupied)
        for speed, borrow in [((1, 1), 1), ((2, 1), 0)]:
            with self.assertRaisesRegex(ValueError, "coverage"):
                q.check(q.ranked[0], pin, ix, speed=speed, borrow=borrow, cut_delta=32)
        with self.assertRaises(ValueError):
            pool.menu(replace(pin, authorized=False), scene="one", purpose="display", frames=9)
