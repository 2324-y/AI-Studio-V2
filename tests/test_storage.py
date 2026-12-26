"""Offline, no probes, no drive access."""

import hashlib
import io
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from barlink_studio.capacity import Capacity, Limits
from barlink_studio.volume import Refused, hash_stream, plain


class StorageTests(unittest.TestCase):
    def test_limits_require_configuration(self):
        with self.assertRaises(Refused):
            Capacity(None, None).reserve(None, None, None, None, None, None, None)
        for bad in (None, -1, True, 0):
            with self.assertRaises(Refused):
                Limits(bad, 100, 5, 16)
        with self.assertRaises(Refused):
            Limits(200, 100, 5, 16)

    def test_short_and_bounded(self):
        data = b"x" * 131075
        src, dst = io.BytesIO(data), io.BytesIO()
        sizes = []

        def read(n):
            sizes.append(n)
            return src.read(min(1031, n))
        self.assertEqual(hash_stream(read, len(data), dst), hashlib.sha256(data).hexdigest())
        self.assertEqual(dst.getvalue(), data)
        self.assertLessEqual(max(sizes), 65536)
        with self.assertRaises(Refused):
            hash_stream(read, 1)
        with self.assertRaises(Refused):
            hash_stream(lambda n: b"xx", 1)

    def test_redirect_or_denial_not_missing(self):
        candidate = Path("synthetic")
        with patch.object(Path, "lstat", return_value=SimpleNamespace(st_file_attributes=0x400)):
            with self.assertRaises(Refused):
                plain(candidate)
        with patch.object(Path, "lstat", side_effect=PermissionError()):
            with self.assertRaises(PermissionError):
                plain(candidate)
