"""In-process WSGI adapter. The caller supplies a trusted, canonical HTTPS origin."""

import hmac
import json
import re
from dataclasses import asdict
from http import HTTPStatus
from urllib.parse import urlsplit

from .accounts import Rejected, csrf_for
from .infrastructure import Incompatible


COOKIE = "__Host-studio-v2"
_ROUTES = {
    ("POST", "register"): {"username", "password"},
    ("POST", "login"): {"username", "password"},
    ("GET", "me"): set(),
    ("GET", "accounts"): set(),
    ("POST", "reset-password"): {"user_id", "login", "revision"},
    ("POST", "logout"): set(),
    ("PATCH", "profile"): {"display"},
    ("POST", "password"): {"current", "replacement"},
}
_STATUS = {"invalid": 400, "unauthorized": 401, "forbidden": 403, "limited": 429,
           "conflict": 409, "busy": 409, "closed": 409, "stale": 409, "taken": 409, "full": 409, "unavailable": 503, "migration_required": 503}


def unique_fields(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise Rejected("invalid")
    return obj


def _cookie(value=""):
    age = 43200 if value else 0
    return ("Set-Cookie", f"{COOKIE}={value}; Path=/; Max-Age={age}; Secure; HttpOnly; SameSite=Strict")


def request_body(env, fields):
    size = env.get("CONTENT_LENGTH") or "0"
    if not re.fullmatch("[0-9]{1,5}", size) or int(size) > 16384:
        raise Rejected("invalid")
    if size == "0" and not fields:
        return {}
    if env.get("CONTENT_TYPE", "").split(";")[0].strip().lower() != "application/json":
        raise Rejected("invalid")
    raw = env["wsgi.input"].read(int(size))
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        raise Rejected("invalid") from None
    if (len(raw) != int(size) or type(data) is not dict or set(data) != fields
            or any(type(value) is not str for value in data.values())):
        raise Rejected("invalid")
    return data


class AuthAPI:
    def __init__(self, accounts, origin):
        url = urlsplit(origin)
        if (not url.hostname or url.username is not None or url.password is not None
                or origin != "https://" + url.netloc or not (url.port is None or url.port > 0)
                or not re.fullmatch(r"[A-Za-z0-9.-]+(:[0-9]+)?", url.netloc)):
            raise ValueError("invalid origin")
        self.accounts, self.origin, self.host = accounts, origin, url.netloc

    def check_transport(self, env):
        if (env.get("wsgi.url_scheme") != "https" or env.get("HTTP_HOST") != self.host
                or env.get("QUERY_STRING") or env.get("HTTP_TRANSFER_ENCODING")):
            raise Rejected("forbidden")
        method = env.get("REQUEST_METHOD")
        if method != "GET" and env.get("HTTP_ORIGIN") != self.origin:
            raise Rejected("forbidden")
        return method

    def session_token(self, env):
        tokens = [p.strip().partition("=")[2] for p in env.get("HTTP_COOKIE", "").split(";")
                  if p.strip().partition("=")[0] == COOKIE]
        if len(tokens) != 1 or not re.fullmatch("[A-Za-z0-9_-]{43}", tokens[0]):
            raise Rejected("unauthorized")
        token = tokens[0]
        if env.get("REQUEST_METHOD") != "GET":
            csrf = env.get("HTTP_X_CSRF_TOKEN", "")
            if not csrf.isascii() or not hmac.compare_digest(csrf_for(token), csrf):
                raise Rejected("forbidden")
        return token

    def _request(self, env):
        method = self.check_transport(env)
        path = env.get("PATH_INFO", "")
        prefix = chr(47) + "v2/auth/"
        action = path.removeprefix(prefix)
        fields = _ROUTES.get((method, action))
        if not path.startswith(prefix) or fields is None:
            raise Rejected("forbidden")
        data = request_body(env, fields)
        if action == "register":
            self.accounts.register(**data)
            return 201, {"ok": True}, []
        if action == "login":
            session = self.accounts.login(**data)
            return 200, {"actor": asdict(session.actor), "csrf": csrf_for(session.token)}, [
                _cookie(session.token)]
        token = self.session_token(env)
        if action == "accounts":
            return 200, {"accounts": self.accounts.directory(token)}, []
        if action == "reset-password":
            self.accounts.reset_password(token, **data)
            return 200, {"ok": True}, []
        if action == "me":
            return 200, {"actor": asdict(self.accounts.current(token)), "csrf": csrf_for(token)}, []
        if action == "profile":
            self.accounts.rename(token, **data)
            return 200, {"ok": True}, []
        if action == "password":
            self.accounts.change_password(token, **data)
        elif action == "logout":
            self.accounts.logout(token)
        else:
            raise Rejected("forbidden")
        return 200, {"ok": True}, [_cookie()]

    def __call__(self, environ, start_response):
        code = "unavailable"
        try:
            status, result, extra = self._request(environ)
        except Rejected as exc:
            if str(exc) in _STATUS:
                code = str(exc)
        except Incompatible as exc:
            if str(exc) == "migration_required":
                code = "migration_required"
        except Exception:
            # Never expose driver or runtime text in a response.
            pass
        else:
            return _send(start_response, status, result, extra)
        return _send(start_response, _STATUS[code], {"error": code}, [])


def _send(start_response, status, result, extra):
    body = json.dumps(result, default=str, ensure_ascii=False).encode()
    start_response(f"{status} {HTTPStatus(status).phrase}", extra + [
        ("Content-Type", "application/json; charset=utf-8"), ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff")])
    return [body]
