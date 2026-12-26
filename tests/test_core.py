"""Offline tests use only the standard library and synthetic configuration."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

from barlink_studio.contracts import DatabaseStatus, Health, MediaStatus, RunMode, RuntimeState
from barlink_studio.core import probe
from barlink_studio.infrastructure import DatabaseConfig


ROOT = Path(__file__).resolve().parents[1]
SENSITIVE = "value-must-never-appear-" + "x" * 12
INSTANCE = "bl01_" + "a" * 24


class LocalCoreTests(unittest.TestCase):
    def setUp(self):
        self.sample = dict(instance=INSTANCE, port=54444, password=SENSITIVE)

    def test_invalid_configuration_never_connects(self):
        factory = Mock()
        for invalid in (None, [], True, {"host": "other"}, dict(self.sample, host="other"),
                        dict(self.sample, instance="prod"), dict(self.sample, port=0),
                        dict(self.sample, port=True), dict(self.sample, port=65536),
                        dict(self.sample, password="")):
            report, code = probe({"database": invalid}, factory)
            self.assertEqual((report.database, code), (DatabaseStatus.INVALID, "invalid_config"))
        factory.assert_not_called()

    def test_missing_database_and_volume_do_not_guess(self):
        factory = Mock()
        for settings, status in (({}, MediaStatus.UNCONFIGURED),
                                 ({"media_volume_id": "label"}, MediaStatus.UNVERIFIED)):
            health, code = probe(settings, factory)
            self.assertEqual((health.media, code), (status, "missing_database"))
            self.assertIsNone(health.state)
        factory.assert_not_called()

    def test_driver_exception_and_repr_redaction(self):
        self.assertNotIn(SENSITIVE, repr(DatabaseConfig(**self.sample)))
        for exc, code in ((ImportError(SENSITIVE), "driver_unavailable"),
                          (RuntimeError(SENSITIVE), "database_unavailable")):
            answer = probe({"database": self.sample}, Mock(side_effect=exc))
            self.assertNotIn(SENSITIVE, repr(answer))
            self.assertEqual(answer[1], code)

    def test_four_modes_and_versions(self):
        self.assertEqual(set(RunMode), {"NORMAL", "DRAINING", "STOP", "MAINTENANCE"})
        for mode in RunMode:
            self.assertEqual(RuntimeState(mode, 3).revision, 3)
        for args in (("BAD", 1), (RunMode.STOP, True), (RunMode.STOP, -1), (RunMode.NORMAL, 0)):
            with self.assertRaises(ValueError):
                RuntimeState(*args)
        with self.assertRaises(ValueError):
            Health(DatabaseStatus.VERIFIED)

    def invoke(self, command, data, **extra):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(ROOT / "tools/run_core.py"), command],
            input=data.encode(), env=env | extra, capture_output=True, timeout=8,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stderr, b"")
        self.assertNotIn(SENSITIVE.encode(), proc.stdout)
        return json.loads(proc.stdout)

    def test_real_cli_closed_by_default(self):
        for command in ("check", "start", "migrate"):
            row = self.invoke(command, "{}")
            self.assertEqual(row["error_code"], "missing_database")
            self.assertTrue(row["alive"])
            self.assertTrue(all(row[k] is False for k in
                                ("accepting", "dispatch", "media_enabled", "listening", "base_ok")))
            self.assertEqual(row["business"], "disabled")
            self.assertEqual(row["resources"], "unassessed")

    def test_bad_json_duplicate_key_and_secrets_never_echo(self):
        for data in (SENSITIVE, '{"database":null,"database":null}', "x" * 8193,
                     json.dumps({"secret": SENSITIVE}), json.dumps({"media_volume_id": "../file"})):
            self.assertEqual(self.invoke("check", data)["error_code"], "invalid_config")
        self.assertEqual(self.invoke("check", "{}", PGSERVICE=SENSITIVE)["error_code"], "invalid_config")
        self.assertEqual(self.invoke(SENSITIVE, "{}")["error_code"], "invalid_command")

    def test_fresh_worker_and_contract_imports(self):
        script = """
import sys
sys.path.insert(0, sys.argv[1])
import barlink_studio.workers.analysis, barlink_studio.workers.render
import barlink_studio.workers.music, barlink_studio.workers.cleanup
assert 'barlink_studio.contracts' in sys.modules
assert not {'barlink_studio.core','barlink_studio.infrastructure','psycopg','numpy','torch'} & sys.modules.keys()
"""
        result = subprocess.run([sys.executable, "-I", "-B", "-c", script, str(ROOT / "src")],
                                capture_output=True, timeout=8)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
