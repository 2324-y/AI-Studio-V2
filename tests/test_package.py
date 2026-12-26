"""Positive checks use no files, sockets, services or worker processes."""

import sys
import unittest
from dataclasses import FrozenInstanceError
from importlib import import_module

from barlink_studio.business import BatchScope
from barlink_studio.contracts import MediaStatus, WorkerRole
from barlink_studio.core import preflight


class PackageTests(unittest.TestCase):
    def test_four_separate_worker_modules(self):
        names = ("analysis", "render", "music", "cleanup")
        self.assertEqual({role.value for role in preflight({}).declared_roles}, set(names))
        for name in names:
            with self.subTest(name=name):
                worker = import_module("barlink_studio.workers." + name)
                self.assertIs(worker.ROLE, WorkerRole(name))

    def test_logic_without_media(self):
        self.assertIs(preflight({}).media, MediaStatus.UNCONFIGURED)
        self.assertIs(preflight({"media_volume_id": " "}).media, MediaStatus.UNCONFIGURED)
        self.assertNotEqual(BatchScope("a", "1"), BatchScope("b", "1"))
        self.assertNotEqual(BatchScope("a", "1"), BatchScope("a", "2"))

    def test_label_alone_cannot_enable_media(self):
        result = preflight({"media_volume_id": "unverified-test-id"})
        self.assertIs(result.media, MediaStatus.UNVERIFIED)
        self.assertEqual(set(MediaStatus), {MediaStatus.UNCONFIGURED, MediaStatus.UNVERIFIED})

    def test_invalid_or_mutable_scope_rejected(self):
        for args in [("", "1"), ("a", " ")]:
            with self.assertRaises(ValueError):
                BatchScope(*args)
        with self.assertRaises(FrozenInstanceError):
            BatchScope("a", "1").batch_id = "2"

    def test_no_experiment_or_heavy_import(self):
        self.assertFalse({"torch", "cv2", "numpy", "experiments", "psycopg"} & sys.modules.keys())
