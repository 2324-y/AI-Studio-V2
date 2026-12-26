"""Single-film delivery invariants. No runtime, credentials or media required."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from uuid import uuid4

from barlink_studio.accounts import Rejected
from barlink_studio.delivery import Delivery, frame_usage
from barlink_studio.janitor import Issuer
from barlink_studio.lifecycle import auxiliary
from barlink_studio.reclaim import protection
from barlink_studio.transfer import Transfers, complete


class DeliveryTests(TestCase):
    def test_only_whole_transfer(self):
        self.assertTrue(complete("GET", 200, False, 42, 42, True))
        for key, wrong in enumerate((("HEAD", "POST"), (206, 304), (True, None),
                                     (-1, 0, 41, 43, True), (41, 43), (False, 1))):
            for value in wrong:
                args = ["GET", 200, False, 42, 42, True]
                args[key] = value
                with self.subTest(field=key, value=value):
                    self.assertFalse(complete(*args))

    def test_one_frame_collision(self):
        row = {"links": [["a", 0, 2], ["b", 2, 5]]}
        self.assertEqual(frame_usage({"sequence": [row]}), [[0, "a", 0], [0, "b", 2]])
        with self.assertRaises(Rejected):
            frame_usage({"sequence": [row, {"links": [["a", 0, 7]]}]})

    def test_role_scope(self):
        issuer = Issuer(None, uuid4(), "a"*32, 1)
        for peer, auth, msg in (("127.0.0.1", "", b"{}"), ("::1", "a"*32, b"{}"),
                                ("127.0.0.1", "a"*32, b"x"*4097),
                                ("127.0.0.1", "a"*32, b'{"op":"path"}')):
            self.assertEqual(issuer.handle(peer, auth, msg)[0], 403)

    def test_no_ambient_trust(self):
        with self.assertRaises(Rejected):
            Delivery(SimpleNamespace(gate=lambda *a, **kw: None),
                     SimpleNamespace(purpose="media"), uuid4()).gate(None, None)
        self.assertFalse(auxiliary(None, None, None, "fixed", 1, {}, None))

    def test_unverified_exit(self):
        with self.assertRaises(Rejected):
            Transfers(None, 3).reconcile_exit(uuid4(), uuid4(), exited=False, known_failed=True)

    def test_protection_does_not_restart_deadline(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        now = start + timedelta(minutes=62)
        for busy in [True, False]:
            allowed, end = protection(now, start, occupied=busy)
            self.assertEqual(allowed, not busy)
            self.assertEqual((now-end).total_seconds(), 120)

    def test_bound_lease(self):
        for n in (True, -1, 0, 301):
            with self.assertRaises(Rejected):
                Transfers(None, n)
            with self.assertRaises(Rejected):
                Issuer(None, uuid4(), "x"*32, n)
