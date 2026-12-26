"""In-memory source fixtures are only parsed. They are never imported or executed."""

import unittest
from pathlib import PurePosixPath

from boundaries import CREDENTIAL, permitted_file, source_errors

CONTRACT = "contracts.py"
WORKER = "workers/render.py"
CORE = "core.py"


def inspect_fixture(relative, text):
    return source_errors(PurePosixPath("barlink_studio", relative), text)


class BoundaryTests(unittest.TestCase):
    def test_allowed_imports(self):
        for path, text in [
            (CONTRACT, "from enum import StrEnum"),
            (WORKER, "from ..contracts import WorkerRole"),
            (CORE, "from barlink_studio import business"),
        ]:
            self.assertEqual(inspect_fixture(path, text), [])

    def test_bad_sources_are_rejected_for_the_right_reason(self):
        fixtures = [
            (CONTRACT, "import torch as t", "contract"),
            (CONTRACT, "from cv2 import Mat", "contract"),
            (CONTRACT, "from .business import BatchScope", "contract"),
            (WORKER, "import psycopg as pg", "worker-db"),
            (WORKER, "from sqlalchemy.orm import Session", "worker-db"),
            (WORKER, "from ..infrastructure.db import connect", "worker-db"),
            (WORKER, "from .. import infrastructure", "public-api"),
            (WORKER, "from barlink_studio import core", "public-api"),
            (WORKER, "from . import cleanup", "public-api"),
            (WORKER, "url = env['DATABASE_URL']", "worker-db"),
            (CORE, "from .business._state import field", "public-api"),
            (CORE, "from .business import _state", "private-import"),
            (CORE, "from experiments.trial import run", "experiments"),
            (CORE, "import experiments as exp", "experiments"),
            (CORE, "lib = __import__('experiments')", "dynamic-import"),
            (CORE, "folder = '../experiments/trial'", "path"),
            (CORE, r"root = r'X:\fixture\legacy'", "path"),
            (CORE, "root = 'Z:/fixture/media-engine'", "path"),
            (CORE, "root = 'Y:/fixture/media'", "path"),
            (CORE, "root = '/mnt/media'", "path"),
        ]
        for path, text, rule in fixtures:
            with self.subTest(module=path, rule=rule, source=text):
                self.assertIn("1:" + rule, inspect_fixture(path, text))

    def test_force_added_filenames(self):
        self.assertTrue(permitted_file("src/barlink_studio/core.py"))
        for path in (".env", "docs/credentials.md", "src/secrets.py", "runtime/local.py",
                     "media/upload.mp4", ".venv/pyvenv.cfg", "tests/clip.wav", "tools/key.pem"):
            with self.subTest(path=path):
                self.assertFalse(permitted_file(path))

    def test_synthetic_credential_patterns(self):
        for value in ("api_key" + " = 'TEST_ONLY'", "-----BEGIN " + "PRIVATE KEY-----",
                      "postgresql" + "://example:TEST_ONLY@example.invalid/empty"):
            self.assertIsNotNone(CREDENTIAL.search(value))
