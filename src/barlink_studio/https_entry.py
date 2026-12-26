"""HTTPS request adapter for a bounded, local TLS terminator behind byte forwarding.

The caller owns handshake timeouts, socket lifetime, concurrency and shutdown.
There is no external listener, forwarded-header trust or alternate file transport.
"""
import re
import ssl

from .accounts import Rejected
from .delivery_api import DeliveryAPI
from .workbench import Workbench


class Entry:
    def __init__(self, workbench, films):
        if (not isinstance(workbench, Workbench) or not isinstance(films, DeliveryAPI)
                or workbench.routes["auth"].origin != films.auth.origin):
            raise ValueError("origin")
        self.web, self.films = workbench, films

    def request(self, h):
        conn, headers = h.connection, h.headers
        if (not isinstance(conn, ssl.SSLSocket) or conn.getpeername() != h.client_address
                or h.client_address[0] != "127.0.0.1" or conn.getsockname()[0] != "127.0.0.1"
                or conn.version() not in ("TLSv1.2", "TLSv1.3")
                or conn.selected_alpn_protocol() not in (None, "http/1.1")
                or h.request_version != "HTTP/1.1" or h.protocol_version != h.request_version
                or (h.command not in ("GET", "PUT", "POST")
                    and (h.command != "PATCH" or h.path != chr(47)+"v2/auth/profile"))):
            raise Rejected("forbidden")
        path = h.path
        if (getattr(headers, "defects", None) or len(headers) > 64 or len(path) > 256
                or not path.startswith(chr(47)) or any(c in path for c in "?#%")
                or chr(47)*2 in path or ".." in path):
            raise Rejected("forbidden")
        env = {"wsgi.url_scheme": "https", "wsgi.input": h.rfile, "REQUEST_METHOD": h.command,
               "PATH_INFO": path, "CONTENT_TYPE": headers.get("Content-Type", ""),
               "CONTENT_LENGTH": headers.get("Content-Length", "0")}
        for name, value in headers.items():
            k = name.lower()
            if (not re.fullmatch("[a-z0-9-]+", k) or len(headers.get_all(name)) != 1
                    or k.startswith(("x-forwarded-", "proxy-"))
                    or k in ("forwarded", "transfer-encoding", "upgrade", "expect",
                             "content-encoding", "te", "trailer", "x-real-ip")
                    or not value.isascii() or not value.isprintable()):
                raise Rejected("forbidden")
            if k not in ("content-type", "content-length"):
                env["HTTP_"+name.upper().replace("-", "_")] = value
        count = env["CONTENT_LENGTH"]
        origin = self.films.auth.origin
        if (not re.fullmatch("0|[1-9][0-9]{0,6}", count) or int(count) > 8*1024**2
                or (h.command == "GET" and count != "0")
                or headers.get("Origin", origin) != origin
                or headers.get("Connection", "keep-alive").lower() not in ("keep-alive", "close")):
            raise Rejected("forbidden")
        self.films.auth.check_transport(env)
        if h.command == "GET" and path == chr(47)+"video-editing":
            env["PATH_INFO"] = chr(47)
        return env

    def handle(self, h):
        """Use the original HTTP handler for films, including same-channel proof."""
        h.close_connection = True
        try:
            env = self.request(h)
        except (Rejected, OSError, ValueError):
            h.send_response(403)
            h.send_header("Content-Length", "0")
            h.send_header("Cache-Control", "no-store")
            h.send_header("Connection", "close")
            h.end_headers()
            return
        if h.path.startswith(chr(47)+"v2/films/"):
            self.films.handle(h)
            return

        def start(status, headers):
            h.send_response(int(status.split()[0]))
            for key, value in headers:
                h.send_header(key, value)
            h.send_header("Connection", "close")
            h.end_headers()

        for block in self.web(env, start):
            h.wfile.write(block)
