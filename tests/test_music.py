"""DEV-07F invariants, no model, system volume or database needed."""
import io
import sys
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from barlink_studio.accounts import Rejected
from barlink_studio.fixed import safe_key
from barlink_studio.music_bridge import capability, intention, plan
from barlink_studio.music_qc import inspect_bed
from barlink_studio.volume import Refused
from barlink_studio.workers.music import generate


def spec(samples=1124160, rate=48000, style="showcase"):
    return plan(uuid4(), uuid4(), uuid4(), uuid4(), samples, rate, style, "f"*64, "1"*40)


class Music(unittest.TestCase):
    def test_no_runtime(self):
        self.assertFalse(capability()["ready"])
        self.assertEqual(capability(locked=True, environment=True)["missing"], ["gpu"])
        self.assertFalse(capability(gpu=True, locked=True, environment=True)["production"])
        self.assertNotIn("torch", sys.modules)

    def test_intent(self):
        self.assertFalse(intention("none")["generate"])
        self.assertFalse(intention("existing", approved=uuid4())["generate"])
        self.assertTrue(intention("mystery")["generate"])
        for key in ("existing", "guess", "silence"):
            self.assertRaises(Rejected, intention, key)

    def test_sample_clock(self):
        for n, hz, raw, usable in [(192000, 48000, 4, 192000), (1124160, 48000, 24, 1124160),
                                    (2880000, 48000, 60, 2880000), (44101, 44100, 4, 48002)]:
            s = spec(n, hz)
            self.assertEqual((s["requested"], s["usable"]), (raw, usable))
        for n in (0, -1, True, 2880001):
            self.assertRaises(Rejected, spec, n)

    def test_worker_rejects_before_loading(self):
        for value in (dict(samples=2880001), dict(style="fallback"), dict(usable=99), dict(steps=1)):
            self.assertRaises(ValueError, generate, {**spec(), **value}, None, None, None, None)

    def test_stable_parameters_distinct_request(self):
        a, b = spec(), spec()
        self.assertNotEqual(a["revision"], b["revision"])
        self.assertEqual(a["seed"], b["seed"])
        self.assertNotEqual(a["seed"], spec(style="mystery")["seed"])

    def test_keys(self):
        self.assertEqual(safe_key("a/v-1.dat"), "a/v-1.dat")
        for bad in ("../x", "/top", "x//y", "x:stream", "com1.dat", "f.", "x\\y"):
            self.assertRaises(Refused, safe_key, bad)

    def test_bad_audio(self):
        s = spec(192000)
        for n in (0, 44+4*191999, 44+4*192001):
            p = SimpleNamespace(stat=lambda: SimpleNamespace(st_size=n))
            self.assertRaises(ValueError, inspect_bed, p, s)
        for frame in (bytes(4), b"\xff\x7f"*2, b"\x00\x30"*2):
            buf = io.BytesIO()
            with wave.open(buf, "wb") as w:
                w.setparams((2, 2, 48000, 0, "NONE", ""))
                w.writeframes(frame*192000)
            blob = buf.getvalue()
            p = SimpleNamespace(stat=lambda: SimpleNamespace(st_size=len(blob)),
                                open=lambda mode: io.BytesIO(blob))
            with patch("builtins.open", side_effect=lambda *args: io.BytesIO(blob)):
                self.assertFalse(inspect_bed(p, s)["passed"])

    def test_legacy_binding_cannot_release(self):
        from barlink_studio.music_bridge import MusicExecution
        holder = SimpleNamespace(output=None)
        for generation in (1, 0, True, -1):
            with self.assertRaises(Rejected):
                MusicExecution.settle_invalid(holder, uuid4(), generation)

    def test_unbound_sample_rejected(self):
        from barlink_studio.workers.music import checkpoint
        with self.assertRaises(ValueError):
            checkpoint(SimpleNamespace(observe=self.reading), "call", enter=True)

    def test_stale_even_when_budget_sufficient(self):
        from barlink_studio.workers.music import StageObserver, checkpoint
        records = []

        def old(request):
            return dict(self.reading("call"), request=request, qpc=request["requested"] - .01,
                        sampleEnd=request["requested"])

        observer = StageObserver("test", old, records.append)
        with self.assertRaises(ValueError):
            checkpoint(SimpleNamespace(observe=observer), "call", enter=True)
        self.assertEqual(records[-1]["reason"], "freshness")

    @staticmethod
    def channel(factory):
        # Adapt the original budget fixtures to a deterministic request/measurement clock.
        from barlink_studio.workers import music
        clock = music.time.perf_counter
        clock.return_value = 998.5

        def exchange(request):
            offset = (request["sequence"] - 1) * 2
            clock.return_value = 1000 + offset
            row = dict(factory(request["phase"]))
            if "qpc" in row:
                row["qpc"] += offset
            if "hostQpc" in row:
                row["hostQpc"] += offset
            return dict(row, request=request, sampleEnd=999.25 + offset,
                        systemEnd=999.125 + offset, sampleID=request["sequence"])

        def record(log):
            clock.return_value = 998.5 + log["request"]["sequence"] * 2
        return music.StageObserver("fixture", exchange, record)

    @staticmethod
    def reading(event):
        return dict(event=event, monitor=True, volume=True, authorized=True, lanes=1, qpc=999, hostQpc=990,
                    tempC=81, cpu=70, fraction=.52, encoder=0, peakCommit=50, private=45, peakWS=40, ws=39,
                    job=48, jobPeak=51, commitLimit=30000*2**20, commitTotal=20000*2**20, freeF=11*2**30,
                    availMiB=12000, gpuFreeMiB=6000, forecast=event, bounded=True,
                    ramRise=6000, commitRise=5000, gpuRise=3000, ramError=200, commitError=200, gpuError=300)

    @patch("barlink_studio.workers.music.time.perf_counter", return_value=1000)
    def test_guard_rejects_before_read(self, _):
        from barlink_studio.workers.music import load
        from unittest.mock import Mock
        rt = Mock()
        rt.observe = self.channel(lambda _: dict(self.reading("dit_read"), bounded=False))
        paths = {29: SimpleNamespace(read_bytes=lambda: b"{}")}
        with self.assertRaises(ValueError):
            load(rt, paths, 29, 35, Mock(), Mock())
        rt.load_file.assert_not_called()

    @patch("barlink_studio.workers.music.time.perf_counter", return_value=1000)
    def test_fresh_segment_budget(self, _):
        from barlink_studio.workers.music import checkpoint
        for stage in ("start", "dit_read", "call"):
            row = self.reading(stage)
            checkpoint(SimpleNamespace(observe=self.channel(lambda _: row)), stage, enter=True)
            for key in row:
                with self.subTest(key=key, stage=stage), self.assertRaises(ValueError):
                    checkpoint(SimpleNamespace(observe=self.channel(lambda _: {k: v for k, v in row.items() if k != key})),
                               stage, enter=True)
            for key, value in dict(ramRise=7705, commitRise=5705, gpuRise=4165, commitError=0,
                                   qpc=996.999, hostQpc=984.9, monitor=False, lanes=2, authorized=False,
                                   tempC=82, fraction=.521, cpu=70.01 if stage == "start" else 90.01,
                                   freeF=10*2**30-1, gpuFreeMiB=float("nan"), volume=False,
                                   forecast="other", bounded=False).items():
                with self.subTest(key=key, stage=stage), self.assertRaises(ValueError):
                    checkpoint(SimpleNamespace(observe=self.channel(lambda _: {**row, key: value})), stage, enter=True)

    @patch("barlink_studio.workers.music.time.perf_counter", return_value=1000)
    def test_sampler_failure_stops(self, _):
        from barlink_studio.workers.music import checkpoint
        def failed(_):
            raise TimeoutError()
        with self.assertRaises(TimeoutError):
            checkpoint(SimpleNamespace(observe=self.channel(failed)), "step_1")

    @patch("barlink_studio.workers.music.time.perf_counter", return_value=1000)
    def test_bad_state_never_retried(self, _):
        from barlink_studio.workers.music import load
        from unittest.mock import Mock
        rt = Mock()
        rt.observe = self.channel(self.reading)
        model = Mock()
        paths = {29: SimpleNamespace(read_bytes=lambda: b"{}"), 35: "fixture"}
        for key in ("missing_keys", "unexpected_keys", "mismatched_keys", "error_msgs"):
            model.from_pretrained.return_value = (Mock(), {key: ["fault"]})
            with self.assertRaises(ValueError):
                load(rt, paths, 29, 35, Mock(), model)
        self.assertEqual(rt.load_file.call_count, 4)
        rt.load_file.assert_called_with("fixture", backend="pread")
