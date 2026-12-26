"""B protocol and historical transport must stay separate. Real file/PG cases in evidence."""
import io
import json
import secrets
import unittest
from unittest.mock import Mock
from uuid import uuid4

from barlink_studio.accounts import Rejected, csrf_for
from barlink_studio.auth_api import COOKIE
from barlink_studio.delivery_api import DeliveryAPI, SocketBody
from barlink_studio.transfer import Transfers, response_complete


class SavedFilmTests(unittest.TestCase):
    def setUp(self):
        self.api = DeliveryAPI(None, "https://work.invalid", 10)
        self.svc = self.api.transfers = Mock()
        self.token = secrets.token_urlsafe(32)
        self.key = uuid4()
        self.op = uuid4()
        self.env = {"HTTP_HOST": "work.invalid", "HTTP_ORIGIN": self.api.auth.origin,
                    "HTTP_COOKIE": COOKIE+"="+self.token, "HTTP_X_CSRF_TOKEN": csrf_for(self.token),
                    "wsgi.url_scheme": "https", "REQUEST_METHOD": "POST",
                    "HTTP_X_FILM": str(self.key), "HTTP_X_OPERATION": str(self.op),
                    "CONTENT_TYPE": "application/json"}

    def request(self, name, payload=None, **extra):
        b = b"" if payload is None else json.dumps(payload).encode()
        env = dict(self.env, PATH_INFO="/v2/films/"+name, CONTENT_LENGTH=str(len(b)))
        env["wsgi.input"] = io.BytesIO(b)
        self.api.route({**env, **extra}, None)

    def test_post_only(self):
        self.request("file")
        self.svc.stream.assert_called_once_with(self.token, self.key, self.op, None, post=True)
        with self.assertRaises(Rejected):
            Transfers(None, 30).stream(self.token, self.key, self.op, None)

    def test_legacy_confirmation_rejected(self):
        with self.assertRaises(Rejected):
            self.request("intent", dict(film=str(self.key), operation=str(self.op), confirm="remove_after_complete"))
        self.svc.owner.assert_not_called()

    def test_explicit_scope(self):
        for k in ("HTTP_ORIGIN", "HTTP_COOKIE", "HTTP_X_CSRF_TOKEN", "HTTP_HOST"):
            old = self.env.pop(k)
            with self.assertRaises(Rejected):
                self.request("file")
            self.env[k] = old
        for origin in ("null", "https://work.invalid:42", "http://work.invalid"):
            with self.assertRaises(Rejected):
                self.request("file", HTTP_ORIGIN=origin)
        for k in ("HTTP_RANGE", "HTTP_IF_RANGE", "HTTP_PURPOSE", "HTTP_SEC_PURPOSE", "HTTP_TRANSFER_ENCODING"):
            with self.assertRaises(Rejected):
                self.request("file", **{k: "1"})
        for method in ("HEAD", "OPTIONS", "PUT"):
            with self.assertRaises(Rejected):
                self.request("file", REQUEST_METHOD=method)
        self.svc.stream.assert_not_called()

    def test_no_client_grants(self):
        p = dict(film=str(self.key), operation=str(self.op), closed="reopened", proof="a"*64,
                 version="1", length="8")
        for field in ("path", "owner", "success", "remove", "policy", "sha"):
            with self.assertRaises(Rejected):
                self.request("receipt", dict(p, **{field: "yes"}))
        for k in p:
            with self.assertRaises(Rejected):
                self.request("receipt", {x: y for x, y in p.items() if x != k})
        self.svc.receipt.assert_not_called()

    def test_http_boundaries(self):
        obj = SocketBody(Mock())
        obj.started = True
        for prefix in (b"", b"G", b"POST /v2/films/receipt HTTP/1.1\r\n", b"HEAD /"):
            obj.http.rfile.peek.return_value = prefix
            self.assertFalse(obj.finish())
        obj.http.rfile.peek.side_effect = ConnectionResetError
        with self.assertRaises(ConnectionResetError):
            obj.finish()

    def test_no_short_response(self):
        self.assertTrue(response_complete(200, 91, 91, True))
        for st, n, boundary in ((206, 91, True), (200, 91, 1), (200, 91, False),
                                (200, 90, True), (200, 92, True), (302, 91, True)):
            self.assertFalse(response_complete(st, n, 91, boundary))
