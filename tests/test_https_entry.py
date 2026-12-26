"""No listener, certificate, DB or browser. Verify dispatch and transport contracts."""
import io
from email.message import Message
import secrets
import ssl
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from uuid import uuid4

from barlink_studio.accounts import Rejected, csrf_for
from barlink_studio.auth_api import COOKIE
from barlink_studio.delivery_api import DeliveryAPI
from barlink_studio.https_entry import Entry
from barlink_studio.workbench import Workbench


class StudioEntryTests(unittest.TestCase):
    origin = "https://studio.invalid:18443"

    def setUp(self):
        self.web = Workbench(None, SimpleNamespace(drafts=None), self.origin)
        self.films = DeliveryAPI(None, self.origin, 12)
        self.films.transfers = Mock()
        self.app = Entry(self.web, self.films)

    def handler(self, path="/video-editing", method="GET", proof=b""):
        h = Mock()
        h.headers = Message()
        h.headers["Host"] = "studio.invalid:18443"
        h.command, h.path = method, path
        h.request_version = h.protocol_version = "HTTP/1.1"
        h.client_address = ("127.0.0.1", 54321)
        h.connection = Mock(spec=ssl.SSLSocket)
        h.connection.getpeername.return_value = h.client_address
        h.connection.getsockname.return_value = ("127.0.0.1", 15884)
        h.connection.version.return_value = "TLSv1.3"
        h.connection.selected_alpn_protocol.return_value = "http/1.1"
        h.rfile, h.wfile = io.BufferedReader(io.BytesIO(proof)), io.BytesIO()
        return h

    def profile(self):
        body = b'{"display":"studio"}'
        h = self.handler("/v2/auth/profile", "PATCH", body)
        token = secrets.token_urlsafe(32)
        for k, v in (("Content-Length", str(len(body))), ("Content-Type", "application/json"),
                     ("Origin", self.origin), ("Cookie", COOKIE+"="+token),
                     ("X-CSRF-Token", csrf_for(token))):
            h.headers[k] = v
        self.web.routes["auth"].accounts = Mock()
        return h, token

    def test_profile_patch(self):
        h, token = self.profile()
        self.app.handle(h)
        self.web.routes["auth"].accounts.rename.assert_called_once_with(token, display="studio")
        self.assertEqual(h.send_response.call_args.args[0], 200)

    def test_patch_restricted(self):
        for path in ("/v2/auth/password", "/v2/batches/submit", "/v2/films/file", "/v2/auth/profile?"):
            h, _ = self.profile()
            h.path = path
            self.app.handle(h)
            self.assertEqual(h.send_response.call_args.args[0], 403)
            self.web.routes["auth"].accounts.rename.assert_not_called()

    def test_patch_requires_session_origin_and_csrf(self):
        for header in ("Cookie", "Origin", "X-CSRF-Token"):
            h, _ = self.profile()
            del h.headers[header]
            self.app.handle(h)
            self.assertIn(h.send_response.call_args.args[0], (401, 403))
            self.web.routes["auth"].accounts.rename.assert_not_called()

    def film(self, proof=b""):
        h = self.handler("/v2/films/file", "POST", proof)
        token = secrets.token_urlsafe(32)
        for k, v in (("Content-Length", "0"), ("Origin", self.origin),
                     ("X-Film", str(uuid4())), ("X-Operation", str(uuid4())),
                     ("Cookie", COOKIE+"="+token), ("X-CSRF-Token", csrf_for(token))):
            h.headers[k] = v
        return h

    def test_public_alias(self):
        h = self.handler()
        self.app.handle(h)
        h.send_response.assert_called_once_with(200)
        self.assertIn(b"studio.js", h.wfile.getvalue())
        self.assertTrue(h.close_connection)

    def test_origin_mismatch(self):
        with self.assertRaises(ValueError):
            Entry(self.web, DeliveryAPI(None, "https://other.invalid", 12))

    def test_raw_file_and_next_request_keep_one_channel(self):
        head = b"POST /v2/films/proof HTTP/1.1\r\n"
        h = self.film(head)
        def transfer(token, key, op, sink, *, post):
            self.assertTrue(post)
            self.assertIs(sink.http, h)
            self.assertEqual(sink.headers(3), 200)
            self.assertEqual(sink.write(b"abc"), 3)
            self.assertTrue(sink.finish())
        self.films.transfers.stream.side_effect = transfer
        self.app.handle(h)
        self.films.transfers.stream.assert_called_once()
        h.connection.sendall.assert_called_once_with(b"abc")
        self.assertEqual(h.rfile.readline(), head)
        self.assertFalse(h.close_connection)

    def test_different_connection_is_not_a_boundary(self):
        h = self.film()
        other = self.film(b"POST /v2/films/proof HTTP/1.1\r\n")
        def transfer(token, key, op, sink, *, post):
            sink.headers(3)
            sink.write(b"abc")
            self.assertFalse(sink.finish())
            raise Rejected("forbidden")
        self.films.transfers.stream.side_effect = transfer
        self.app.handle(h)
        h.connection.sendall.assert_called_once_with(b"abc")
        self.assertTrue(h.close_connection)
        self.assertTrue(other.rfile.peek(1))

    def test_reject_transport_changes(self):
        for key, value in (("X-Forwarded-For", "127.0.0.1"), ("Transfer-Encoding", "chunked"),
                           ("Content-Length", "0"), ("Host", "studio.invalid:18443"),
                           ("Origin", self.origin), ("X_Sha256", "1"), ("Range", "bytes=2-")):
            h = self.film()
            h.headers[key] = value
            self.app.handle(h)
            h.connection.sendall.assert_not_called()
            self.assertTrue(h.close_connection)
        self.films.transfers.stream.assert_not_called()

    def test_reject_unverified_endpoint(self):
        for field, value in (("getpeername", ("127.0.0.1", 54322)),
                             ("getsockname", ("0.0.0.0", 15884)), ("version", None),
                             ("selected_alpn_protocol", "h2")):
            h = self.film()
            getattr(h.connection, field).return_value = value
            self.app.handle(h)
            h.send_response.assert_called_once_with(403)
        h = self.film()
        h.client_address = h.connection.getpeername.return_value = ("192.0.2.1", 1234)
        self.app.handle(h)
        h.send_response.assert_called_once_with(403)
        self.films.transfers.stream.assert_not_called()

    def test_missing_or_wrong_identity(self):
        for k in ("Host", "Origin", "Cookie", "X-CSRF-Token"):
            for change in (False, True):
                h = self.film()
                del h.headers[k]
                if change:
                    h.headers[k] = "other.invalid"
                self.app.handle(h)
                self.assertTrue(h.close_connection)
                h.connection.sendall.assert_not_called()
        self.films.transfers.stream.assert_not_called()

    def test_upload_body_not_consumed(self):
        h = self.handler("/v2/drafts/chunk", "PUT", b"abc")
        h.headers["Content-Length"] = "3"
        h.headers["Origin"] = self.origin
        h.headers["X-Offset"] = "0"
        env = self.app.request(h)
        self.assertEqual(env["HTTP_X_OFFSET"], "0")
        self.assertEqual(env["wsgi.input"].read(), b"abc")
        h.headers.replace_header("Content-Length", "8388609")
        with self.assertRaises(Rejected):
            self.app.request(h)
