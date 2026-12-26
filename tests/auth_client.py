"""Synthetic in-process WSGI requests. No socket, browser or TLS negotiation."""

import io
import json

from barlink_studio.auth_api import COOKIE

ORIGIN = "https://studio.invalid"


def request(app, action, data=None, *, token=None, csrf=None, raw=None, **override):
    method = {"me": "GET", "profile": "PATCH"}.get(action, "POST")
    body = json.dumps(data or {}).encode() if raw is None else raw
    env = {"wsgi.url_scheme": "https", "REQUEST_METHOD": method,
           "HTTP_HOST": "studio.invalid", "HTTP_ORIGIN": ORIGIN, "QUERY_STRING": "",
           "PATH_INFO": "/v2/auth/" + action, "CONTENT_TYPE": "application/json",
           "CONTENT_LENGTH": str(len(body)), "wsgi.input": io.BytesIO(body)}
    if token is not None:
        env["HTTP_COOKIE"] = COOKIE + "=" + token
    if csrf is not None:
        env["HTTP_X_CSRF_TOKEN"] = csrf
    env.update(override)
    headers = {}

    def receive(status, pairs):
        headers.update(pairs)
        headers["status"] = int(status.split()[0])

    result = json.loads(b"".join(app(env, receive)))
    assert headers["Cache-Control"] == "no-store"
    if headers["status"] >= 400:
        assert set(result) == {"error"} and "Set-Cookie" not in headers
    return headers["status"], result, headers
