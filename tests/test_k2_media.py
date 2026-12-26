import unittest

from barlink_studio.k2_media import verify_ingress


class IngressTests(unittest.TestCase):
    def setUp(self):
        self.data = ("#format: frame checksums\n#version: 2\n#hash: SHA256\n#tb 0: 1/30\n"
                     "#media_type 0: video\n#codec_id 0: rawvideo\n#dimensions 0: 1080x1920\n"
                     "0, 0, 0, 1, 3110400, " + "a"*64 + "\n").encode()

    def test_ingress(self):
        self.assertEqual(len(verify_ingress(self.data, ["a"*64], 3110400)), 64)

    def test_changed_ingress(self):
        for key, other in ((b"SHA256", b"MD5"), (b"rawvideo", b"h264"), (b"1080", b"720"),
                           (b"1/30", b"1/25"), (b"3110400", b"2"), (b"0, 0,", b"0, 1,"),
                           (b"a"*64, b"b"*64), (b"video", b"audio")):
            with self.assertRaises(ValueError):
                verify_ingress(self.data.replace(key, other), ["a"*64], 3110400)

    def test_missing_frame(self):
        with self.assertRaises(ValueError):
            verify_ingress(self.data, ["a"*64]*2, 3110400)
