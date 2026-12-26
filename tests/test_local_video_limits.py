import unittest
from pathlib import Path

from barlink_studio.media_probe import Probe
from barlink_studio.volume import Refused


class LocalVideoLimits(unittest.TestCase):
    args = ["-noautorotate", "-format_whitelist", "mov", "-i", "local", "-f", "null", "-"]

    def test_default(self):
        probe = Probe.__new__(Probe)
        probe.video_threads = 4
        self.assertEqual(probe._deadline("ffmpeg", self.args), 10)

    def test_only_full_decode(self):
        probe = Probe.__new__(Probe)
        probe.video_threads = 4
        probe._mp4_seconds = lambda path: 25 if path == Path("local") else 10
        self.assertEqual(probe._deadline("ffmpeg", self.args), 25)
        self.assertEqual(probe._deadline("ffprobe", self.args), 10)
        self.assertEqual(probe._deadline("ffmpeg", self.args[:-3]), 10)
        probe.video_threads = 1
        self.assertEqual(probe._deadline("ffmpeg", self.args), 10)

    def test_reject_invalid_limit_before_launch(self):
        probe = Probe.__new__(Probe)
        probe.video_threads = 4
        for invalid in (0, 26, True, 5.5):
            probe._mp4_seconds = lambda _: invalid
            with self.assertRaises(Refused):
                probe._deadline("ffmpeg", self.args)
