"""DEV-02 negative and positive checks. No driver required."""

import secrets
import subprocess
import sys
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import Mock
from uuid import uuid4

from auth_client import ORIGIN, request
from boundaries import source_errors
from barlink_studio.accounts import (
    Accounts, Identity, Rejected, Session, encode_password, login_name, matches,
)
from barlink_studio.auth_api import AuthAPI
from barlink_studio.infrastructure import DatabaseConfig


class AccountTests(unittest.TestCase):
    def test_normalization(self):
        self.assertEqual(login_name(" \t中StraßeE\u0301 "), login_name("中STRASSEÉ"))
        for name in (None, 5, "", "   ", "\0", "\ud800", "界" * 700):
            with self.assertRaises(Rejected):
                login_name(name)

    def test_hash_version_salt_raw_input(self):
        raw = " " + secrets.token_hex(6) + " " + "字" * 80
        a, b = encode_password(raw), encode_password(raw)
        self.assertNotEqual(a, b)
        self.assertTrue(matches(raw, a))
        self.assertFalse(matches(raw.strip(), a))
        self.assertFalse(matches(raw[:-1], a))
        for bad in (a.replace("v1", "v9"), a.replace("16384", "32768"), a[:-1], "bad"):
            self.assertFalse(matches(raw, bad))
        with self.assertRaises(Rejected):
            encode_password("")

    def test_closed_without_connection(self):
        marker = secrets.token_hex(16)
        config = DatabaseConfig("bl01_" + "a"*24, 45555, marker)
        app = AuthAPI(Accounts(config, Mock(side_effect=RuntimeError(marker))), ORIGIN)
        answer = request(app, "login", dict(username=marker, password=marker))
        self.assertEqual(answer[:2], (503, {"error": "unavailable"}))
        self.assertNotIn(marker, repr((answer, config, app)))
        session = Session(Identity(uuid4(), "x", "x", "user"), marker)
        self.assertNotIn(marker, repr(session))

    def test_request_rejections(self):
        service = Mock()
        for origin in ("http://studio.invalid", ORIGIN + "/", "https://u@studio.invalid"):
            with self.assertRaises(ValueError):
                AuthAPI(service, origin)
        app = AuthAPI(service, ORIGIN)
        for args in ({"HTTP_ORIGIN": ""}, {"HTTP_HOST": "other"}, {"wsgi.url_scheme": "http"},
                     {"QUERY_STRING": "name=1"}, {"REQUEST_METHOD": "PUT"}):
            self.assertEqual(request(app, "login", **args)[0], 403)
        for raw in (b"{", b'{"username":1,"username":2}', b"x"*16385, b"[]", b"\xff"):
            self.assertEqual(request(app, "login", raw=raw)[0], 400)
        for key in ("role", "user_id", "owner_user_id", "enabled", "permissions"):
            fields = dict(username="u", password=secrets.token_hex(3))
            fields[key] = "admin"
            self.assertEqual(request(app, "register", fields)[0], 400)
        self.assertFalse(service.mock_calls)

    def test_worker_password_and_auth_boundaries(self):
        for name in ("workers/a.py", "contracts.py"):
            for source in ("import psycopg", "from hashlib import scrypt",
                           "from barlink_studio.accounts import Accounts",
                           "from barlink_studio.auth_api import AuthAPI",
                           "from barlink_studio.schema import auth_transaction"):
                self.assertTrue(source_errors(PurePosixPath("barlink_studio", name), source))

    def test_fresh_worker_import(self):
        code = """
import sys
sys.path.insert(0,sys.argv[1])
import barlink_studio.workers.analysis, barlink_studio.workers.cleanup
import barlink_studio.workers.music, barlink_studio.workers.render
assert not {'barlink_studio.accounts','barlink_studio.auth_api','barlink_studio.schema',
            'hashlib','psycopg','barlink_studio.core'} & sys.modules.keys()
"""
        run = subprocess.run([sys.executable, "-I", "-B", "-c", code,
                              str(Path(__file__).resolve().parents[1] / "src")],
                             capture_output=True, timeout=8)
        self.assertEqual((run.returncode, run.stdout, run.stderr), (0, b"", b""))
