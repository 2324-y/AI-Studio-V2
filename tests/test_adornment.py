"""Offline regression. No media, production, or device dependencies."""
import unittest
from types import SimpleNamespace

from barlink_studio.adornment import (DESIGNS, MEASURE, boxes_at, gesture, hits,
                                       icon_for, obstacles, project, sound_id)
from barlink_studio.accent_render import effects
from barlink_studio.accent_select import arrange
from barlink_studio.cut_contract import InvalidCut, fingerprint, pack, total, unpack
from barlink_studio.cut_render import RenderPermit


class Accents(unittest.TestCase):
    def test_geometry(self):
        self.assertEqual(project([1, 2, 4, 6], [10, 20, 90, [0, 0, 20, 10], True]),
                         [756, 1152, 972, 1728])
        self.assertIsNone(project([0, 0, 10, 10], [20, 20, 0, [10, 10, 20, 20], False]))
        self.assertFalse(hits([1, 1, 9, 9], [9, 0, 20, 40]))
        self.assertRaises(InvalidCut, project, [1, 1, 9, 9], [9, 9, 45, [], False])

    def test_second_source(self):
        tr = dict(ranges=[[0, 20, []]], map=[10, 10, 0, [0, 0, 10, 10], False])
        obs = dict(tracks=dict(a=tr, b=dict(tr, ranges=[[0, 3, [[0, 0, 1, 1]]]])))
        self.assertEqual(obstacles(obs, [('a', 8), ('b', 1)]), [[0, 0, 108, 192]])
        self.assertRaises(InvalidCut, obstacles, obs, [('a', 8), ('b', 3)])

    def test_whole_phrase(self):
        self.assertEqual(MEASURE.findall('2.35 cm €12,99 450 g 75kgX'), ['2.35 cm', '€12,99', '450 g'])
        self.assertEqual(len(set(DESIGNS)), 32)
        self.assertNotEqual(icon_for('reminder', 0), icon_for('alert', 0))
        self.assertNotEqual(icon_for('clock', 1), icon_for('countdown', 1))

    def test_checkout(self):
        hint = dict(object='a', owner='a', spoken=[2, 19], gesture=[10, 25],
                    state='confirmed', polarity='buy', pointing='point',
                    zone=[100, 100, 500, 500], target=[190, 230, 310, 322])
        p = dict(kind='promote', claim=True, intent=hint)
        self.assertTrue(gesture(p, 0, 30))
        for change in (dict(gesture=[19, 25]), dict(state='preview'), dict(polarity='no'),
                       dict(owner='b'), dict(pointing='hold'), dict(zone=None)):
            self.assertFalse(gesture(dict(p, intent=dict(hint, **change)), 0, 30))
        self.assertEqual(sound_id('cart'), 'P046')

    def test_side_track(self):
        slot = dict(sample=1, stop=2, id='abc', sound='P051')
        painter = SimpleNamespace(effects={'P051': bytes((6, 1))})
        plan = dict(events=[slot], bound=dict(samples=3))
        self.assertEqual(effects(plan, painter), bytes((0, 0, 6, 1, 0, 0)))
        self.assertRaises(InvalidCut, effects, dict(plan, events=[slot, slot]), painter)

    def test_last_sample(self):
        self.assertEqual((total(1124160, 48000), total(2880000, 48000)), (703, 1800))
        self.assertRaises(InvalidCut, total, 2880001, 48000)

    def test_real_short_fallback_and_busy(self):
        p = dict(origin="fixed-observations.1", context={}, shots=[dict(version="v",
                 source="s", mapping="m")], frames=18, audio=dict(language="en",
                 transcript=[dict(text="Go!", start=0, end=28800)]))
        d = fingerprint(p)
        sheet = SimpleNamespace(narration=("v", 48000, 28800),
                                permit=RenderPermit("a", "b", "c", d, "k", "i", 1),
                                frames=[(("v", n),) for n in range(18)])
        page = dict(text="Go!", span=[0, 18], kind="emotion", claim=False, busy=False,
                    keyword=[0, 2, "Go"], focus=None, measure=None, intent=None)
        tr = dict(ranges=[[0, 18, []]], map=[10, 10, 0, [0, 0, 10, 10], False],
                  mapping="m", digest="s")
        facts = dict(pages=[page], language="en", mode="auto", origin="synthetic.1",
                     tracks=dict(v=tr), layout="display.1", cut=d, revision="r", variant="v")
        ink = SimpleNamespace(assets=SimpleNamespace(digest="1"*64),
                              caption=lambda *a: (SimpleNamespace(width=100, height=70), {}),
                              badge=lambda *a: SimpleNamespace(size=(64, 64)),
                              effects=dict(P059=bytes(20)))
        def choose():
            return unpack(arrange(sheet, pack(p), facts, ink))["rows"][0]

        row = choose()
        self.assertEqual(row["style"], "S02")
        self.assertEqual(boxes_at(row, 0)[1][1]-boxes_at(row, 6)[1][1], 24)
        page["keyword"] = None
        self.assertEqual(choose()["style"], "S01")
        page["busy"] = True
        self.assertEqual(choose()["style"], "S03")
        tr["ranges"][0][2].append([0, 0, 10, 10])
        self.assertRaisesRegex(InvalidCut, "caption_pending", choose)
