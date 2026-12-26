"""Film transport regression. Storage and session concurrency live in isolated PG16 runs."""
import io
import json
import secrets
import unittest
from unittest.mock import Mock
from uuid import uuid4

from barlink_studio.accounts import Rejected, csrf_for
from barlink_studio.auth_api import COOKIE
from barlink_studio.delivery_api import DeliveryAPI, SocketBody


class StudioDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.api = DeliveryAPI(None, "https://studio.invalid", 10)
        self.api.transfers = Mock()
        self.user = secrets.token_urlsafe(32)
        self.batch = uuid4()
        self.env = dict(HTTP_HOST="studio.invalid", HTTP_ORIGIN="https://studio.invalid",
                        HTTP_COOKIE=COOKIE + "=" + self.user, HTTP_X_CSRF_TOKEN=csrf_for(self.user),
                        PATH_INFO="/v2/films/list", REQUEST_METHOD="POST", CONTENT_TYPE="application/json")
        self.env["wsgi.url_scheme"] = "https"

    def listing(self, data):
        payload = json.dumps(data).encode()
        self.env["wsgi.input"] = io.BytesIO(payload)
        self.env["CONTENT_LENGTH"] = str(len(payload))
        return self.api.route(self.env, None)

    def test_session_owns_lookup(self):
        self.listing(dict(batch=str(self.batch)))
        self.api.transfers.listing.assert_called_once_with(self.user, self.batch)

    def test_no_owner_path_or_grant(self):
        for extra in ("owner", "operation", "path", "download", "published", "production"):
            with self.assertRaises(Rejected):
                self.listing(dict(batch=str(self.batch), **{extra: str(uuid4())}))
        self.api.transfers.listing.assert_not_called()

    def test_no_ambient_lookup(self):
        for k in ("HTTP_COOKIE", "HTTP_X_CSRF_TOKEN", "HTTP_ORIGIN"):
            old = self.env.pop(k)
            with self.assertRaises(Rejected):
                self.listing(dict(batch=str(self.batch)))
            self.env[k] = old
        self.api.transfers.listing.assert_not_called()

    def test_explicit_whole_get(self):
        op, key = uuid4(), uuid4()
        env = dict(self.env, REQUEST_METHOD="GET", PATH_INFO="/v2/films/file",
                   HTTP_X_OPERATION=str(op), HTTP_X_FILM=str(key))
        for k in ("HTTP_RANGE", "HTTP_IF_RANGE", "HTTP_PURPOSE", "HTTP_SEC_PURPOSE", "HTTP_X_MOZ"):
            with self.assertRaises(Rejected):
                self.api.route({**env, k: "prefetch"}, None)
        self.api.transfers.stream.assert_not_called()
        self.api.route(env, None)
        self.api.transfers.stream.assert_called_once_with(self.user, key, op, None)

    def test_browser_without_origin_stays_closed(self):
        env = dict(self.env, REQUEST_METHOD="GET", PATH_INFO="/v2/films/file",
                   HTTP_X_OPERATION=str(uuid4()), HTTP_X_FILM=str(uuid4()),
                   HTTP_SEC_FETCH_SITE="same-origin", HTTP_REFERER=self.api.auth.origin + "/",
                   HTTP_SEC_FETCH_MODE="same-origin", HTTP_SEC_FETCH_DEST="empty")
        del env["HTTP_ORIGIN"]
        with self.assertRaises(Rejected):
            self.api.route(env, None)
        self.api.transfers.stream.assert_not_called()

    def test_incomplete_tls_stays_closed(self):
        handler = Mock()
        handler.connection.unwrap.side_effect = ConnectionResetError
        with self.assertRaises(ConnectionResetError):
            SocketBody(handler).finish()
        handler.wfile.flush.assert_called_once_with()
