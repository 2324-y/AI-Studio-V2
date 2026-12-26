"""Explicit owner action over HTTPS. No WSGI iteration or background buffering for file success."""
import hmac
import json
import ssl

from .accounts import Rejected, csrf_for
from .admission import ensure, identifier
from .auth_api import AuthAPI, request_body
from .transfer import Transfers


class SocketBody:
    def __init__(self, handler):
        self.http = handler

    def headers(self, length):
        h = self.http
        self.started = True
        h.connection.settimeout(10)
        ensure(h.request_version == "HTTP/1.1" and h.protocol_version == "HTTP/1.1" and
               h.headers.get("Connection", "").lower() != "close", "forbidden")
        h.close_connection = False
        h.send_response(200)
        h.send_header("Content-Type", "video/mp4")
        h.send_header("Content-Disposition", 'attachment; filename="studio.mp4"')
        h.send_header("Content-Length", str(length))
        h.send_header("Cache-Control", "private, no-store")
        h.send_header("X-Content-Type-Options", "nosniff")
        h.send_header("Connection", "keep-alive")
        h.end_headers()
        h.wfile.flush()
        return 200

    def write(self, block):
        self.http.connection.sendall(block)
        return len(block)

    def finish(self):
        self.http.wfile.flush()
        if getattr(self, "started", False):
            # A bounded response, no shutdown. Require a subsequent encrypted HTTP request
            # on this same channel after the last byte. No EOF, timeout or flush fallback.
            return self.http.rfile.peek(1).startswith(b"POST /v2/films/proof HTTP/1.1\r\n")
        # Complete the TLS close exchange. A timeout, reset or missing peer alert is a failure.
        self.http.connection.unwrap()
        return True


class DeliveryAPI:
    def __init__(self, service, origin, seconds):
        self.auth = AuthAPI(None, origin)
        self.transfers = Transfers(service, seconds)

    def route(self, env, sink):
        method = self.auth.check_transport(env)
        ensure(env.get("HTTP_ORIGIN") == self.auth.origin and
               not any(k in env for k in ("HTTP_RANGE", "HTTP_IF_RANGE", "HTTP_PURPOSE",
                                           "HTTP_SEC_PURPOSE", "HTTP_X_MOZ")), "forbidden")
        token = self.auth.session_token(env)
        csrf = env.get("HTTP_X_CSRF_TOKEN", "")
        ensure(csrf.isascii() and hmac.compare_digest(csrf, csrf_for(token)), "forbidden")
        path = env["PATH_INFO"]
        prefix = chr(47)+"v2/films/"
        ensure(path.startswith(prefix), "forbidden")
        action = path[len(prefix):]
        def identify(film, operation):
            if isinstance(sink, SocketBody):
                sink.http.delivery_ids = dict(film=str(identifier(film)), operation=str(identifier(operation)))
        if action=="file":
            identify(env.get("HTTP_X_FILM"),env.get("HTTP_X_OPERATION"))
        if method == "GET" and action == "file":
            ensure(env.get("CONTENT_LENGTH", "0") == "0", "invalid")
            return self.transfers.stream(token, identifier(env.get("HTTP_X_FILM")),
                                         identifier(env.get("HTTP_X_OPERATION")), sink)
        if method == "POST" and action == "file":
            ensure(not env.get("HTTP_TRANSFER_ENCODING") and env.get("CONTENT_LENGTH") == "0", "invalid")
            return self.transfers.stream(token, identifier(env.get("HTTP_X_FILM")),
                                         identifier(env.get("HTTP_X_OPERATION")), sink, post=True)
        if method == "POST" and action in ("proof", "receipt"):
            fields = {"operation", "film"}
            if action == "receipt":
                fields.update(("closed", "version", "length", "proof"))
            data = request_body(env, fields)
            identify(data["film"],data["operation"])
            return self.transfers.receipt(token, identifier(data["film"]), identifier(data["operation"]),
                                          data if action == "receipt" else None)
        if method == "POST" and action == "list":
            data = request_body(env, {"batch"})
            return self.transfers.listing(token, identifier(data["batch"]))
        ensure(method == "POST" and action in ("view", "intent", "cancel", "status"), "forbidden")
        fields = {"film"}
        if action != "view":
            fields.add("operation")
        if action == "intent":
            fields.add("confirm")
        data = request_body(env, fields)
        if action != "view":
            identify(data["film"],data["operation"])
        if action == "intent":
            ensure(data["confirm"] == "after_verified_save", "forbidden")
        return self.transfers.owner(token, identifier(data["film"]),
                                    identifier(data["operation"]) if action != "view" else None, action)

    def handle(self, handler):
        # Requires a bounded, already TLS-wrapped HTTP listener supplied by the host.
        h = handler
        sink = SocketBody(h)
        try:
            ensure(isinstance(h.connection, ssl.SSLSocket) and h.client_address[0] == "127.0.0.1",
                   "forbidden")
            raw = h.headers
            ensure(all(len(raw.get_all(k)) == 1 for k in raw.keys()), "forbidden")
            env = {"wsgi.url_scheme": "https", "PATH_INFO": h.path, "REQUEST_METHOD": h.command,
                   "wsgi.input": h.rfile, "CONTENT_LENGTH": raw.get("Content-Length", "0"),
                   "CONTENT_TYPE": raw.get("Content-Type", "")}
            for k in ("Host", "Origin", "Cookie", "X-CSRF-Token", "X-Film", "X-Operation",
                      "Range", "If-Range", "Purpose", "Sec-Purpose", "X-Moz", "Transfer-Encoding"):
                if k in raw:
                    env["HTTP_"+k.upper().replace("-", "_")] = raw[k]
            status, response = 200, self.route(env, sink)
            if getattr(sink, "started", False) or h.command == "GET":
                return
        except Rejected:
            status, response = 403, {"error": "not_available"}
        except Exception:
            status, response = 503, {"error": "check_status"}
        if getattr(sink, "started", False):
            h.close_connection = True
            return
        h.close_connection = True
        data = json.dumps(response).encode()
        h.send_response(status)
        h.send_header("Connection", "close")
        h.send_header("Cache-Control", "no-store")
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        if h.command != "HEAD":
            h.wfile.write(data)
