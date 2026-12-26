import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from barlink_studio.closure import Isolation
from barlink_studio.execution import ExitProof
from barlink_studio.host_checks import Boot, Stopped, film, verify_files
from barlink_studio.manual import settle
from barlink_studio.process_tree import Exit, run
from barlink_studio.storage_db import HOST_LOCK


class Rows:
    def __init__(self, rows):
        self.rows = iter(rows)

    def execute(self, *_):
        return self

    def fetchall(self):
        return next(self.rows)


class ManualTests(unittest.TestCase):
    def setUp(self):
        self.at = datetime.now(timezone.utc)
        self.anchor = Boot("a"*64, 10, self.at, self.at + timedelta(microseconds=173), "b"*64)
        self.proof = Isolation(True, True, True, True, True)

    def test_host_must_not_hold_migration_or_registration_locks(self):
        self.assertNotIn(HOST_LOCK, {(164027, 1), (164027, 2)})

    def test_boot_pair_and_machine(self):
        a = self.anchor
        self.assertEqual(a.check(a), replace(a).check(a))
        for change in (dict(machine="e"*64), dict(wmi=a.kernel), dict(record=11), dict(digest="c"*64)):
            with self.assertRaises(Stopped):
                replace(a, **change).check(a)

    def test_film_deadline_or_owner_change(self):
        key, uid, goal = uuid4(), uuid4(), uuid4()
        end = self.at + timedelta(hours=72)
        fields = ({"id": "sample"}, self.at, end, 7, uid, goal)
        row = (key, "VALID", *fields, *fields, key, end, 7)
        self.assertEqual(film(row), (key, fields[0]))
        for n, new in ((10, end+timedelta(seconds=1)), (12, uuid4()), (15, self.at), (1, "WRITING")):
            with self.assertRaises(Stopped):
                film((*row[:n], new, *row[n+1:]))

    def test_recovery_requires_matching_exit(self):
        k, b = uuid4(), uuid4()
        evidence = ExitProof(k, 3, True, True, True)
        for proof in (None, replace(evidence, tree=False), replace(evidence, writer=False),
                      replace(evidence, version=2), replace(evidence, attempt=uuid4())):
            with self.assertRaises(Stopped):
                settle(Rows([[(b, "RUNNING")], [(k, 3, b, uuid4())]]),
                       self.proof, {k: proof} if proof else {}, True)

    def test_unreleased_never_closed(self):
        with self.assertRaises(Stopped):
            settle(None, replace(self.proof, resources=False), {}, True)
        with self.assertRaises(Stopped):
            settle(Rows([[(uuid4(), "RUNNING")], []]), self.proof, {}, False)

    def test_empty_repeated_stop(self):
        for _ in range(2):
            settle(Rows([[], []]), self.proof, {}, False)

    def test_unknown_file_holds(self):
        class Fake:
            purpose = "test"
            root = None

            def verify(self):
                self.root = self

            def iterdir(self):
                self.name = "unregistered"
                return [self]

        with self.assertRaises(Stopped):
            verify_files(Fake(), {})

    def test_exit_policy(self):
        exit_info = Exit(12, 0, False, 0, 1, 100)
        self.assertTrue(exit_info.clean())
        for key, value in (("forced", True), ("code", 14), ("active", 1), ("processes", 0)):
            self.assertFalse(replace(exit_info, **{key: value}).clean())
        with self.assertRaises(ValueError):
            run([], b"", {"PGUSER": "bad"}, cwd=".", seconds=120, memory_mib=1024)
