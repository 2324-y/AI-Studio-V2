"""Disposable worker identities, no production credentials or published artifacts."""

import json
import os
import secrets
import socket
import subprocess
import sys
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from uuid import UUID, uuid4

from barlink_studio.admission import identifier
from barlink_studio.closure import Isolation, Registration, finalize, register_fact
from barlink_studio.execution import Execution, ExitProof, Limits
from barlink_studio.worker_api import WorkerAPI

SAFE = Isolation(True, True, True, True, True)
LIMITS = Limits(3, 15, 25, 90, 2, 1)


def stamp(grant, **kw):
    return dict({k: grant[k] for k in ("task", "attempt", "version", "lease")},
                request=str(uuid4()), **kw)


class Engine:
    def __init__(self, x):
        self.x = x
        self.proof = str(uuid4())
        self.keys = {uuid4(): (role, secrets.token_hex(32)) for role in
                     ("analysis", "music", "render", "render", "render", "render")}
        self.api = WorkerAPI(self.make(x.connect), self.keys)

    def make(self, factory):
        return Execution(self.x.core(factory), LIMITS,
                         lambda db, task, attempt, version, op, value, evidence: str(evidence) == self.proof)

    def who(self, role, i=0):
        return [key for key, pair in self.keys.items() if pair[0] == role][i]

    def action(self, role, op="claim", data=None, index=0, factory=None):
        return self.make(factory or self.x.connect).request(
            self.who(role, index), role, op, data or {"request": str(uuid4())})

    def free(self, grant, proven=True):
        proof = ExitProof(UUID(grant["attempt"]), grant["version"], proven, proven, proven)
        return self.make(self.x.connect).retire(UUID(grant["batch"]), proof)

    def complete(self, role, grant=None, index=0):
        grant = grant or self.action(role, index=index)
        response = self.action(role, "finish", stamp(grant, result="ok", evidence=self.proof), index)
        assert response["recorded"] == "DONE" and self.free(grant) == "released"
        return grant

    def close(self, receipt, safety=SAFE, factory=None):
        with self.x.core(factory).transaction() as (db, _):
            return finalize(db, identifier(receipt["batch"]), safety)

    def confirm(self, receipt, n, version=1):
        fact = Registration(uuid4(), version, datetime.now(timezone.utc)+timedelta(hours=72), True)
        with self.x.core().transaction() as (db, _):
            return register_fact(db, identifier(receipt["batch"]), n, fact)

    @contextmanager
    def server(self):
        engine = self
        seen = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", -1))
                if self.path != "/work" or not 0 < n <= 4096:
                    self.send_error(400)
                    return
                code, response = engine.api.handle(self.client_address[0], self.headers.get("Authorization"),
                                                   self.rfile.read(n))
                seen.append(code)
                body = json.dumps(response).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        class Server(HTTPServer):
            allow_reuse_address = False

            def process_request(self, *args):
                try:
                    super().process_request(*args)
                finally:
                    engine.x.close()

        with Server(("127.0.0.1", 0), Handler, bind_and_activate=False) as server:
            server.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            server.server_bind()
            server.server_activate()
            self.port = server.server_port
            thread = threading.Thread(target=server.serve_forever, args=(.05,))
            thread.start()
            try:
                yield
            finally:
                server.shutdown()
                thread.join(5)
        self.x.check("worker_listener", not thread.is_alive() and server.socket.fileno() == -1 and
                     seen and all(c == 200 for c in seen), "loopback", port=self.port, requests=len(seen))

    @contextmanager
    def writing_child(self, vol, record):
        # Only one child inherits this already-open file. No path or other handle is serialized.
        import msvcrt
        key = uuid4()
        with vol.target(key) as path:
            output = path.open("xb", buffering=0)
            try:
                raw = msvcrt.get_osfhandle(output.fileno())
                os.set_handle_inheritable(raw, True)
                with self.child("render", hold=True, raw=raw) as (process, data):
                    output.close()
                    assert path.read_bytes()==b"synthetic-v1"
                    yield process, data, key
            finally:
                output.close()
                record(path)

    @contextmanager
    def child(self, role, hold=False, raw=None):
        worker = self.who(role)
        data = dict(role=role, instance=str(worker), bearer=self.keys[worker][1], port=self.port,
                    evidence=self.proof, hold=hold)
        env = {k: v for k, v in os.environ.items() if k.upper() in
               ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "SYSTEMDRIVE", "COMSPEC")}
        info = None
        if hold:
            data["handle"] = raw
            info = subprocess.STARTUPINFO()
            info.lpAttributeList = {"handle_list": [raw]}
        p = subprocess.Popen([sys.executable, "-I", "-B", "-X", "utf8",
                              str(Path(__file__).with_name("queue_worker.py"))],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env=env, startupinfo=info, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            p.stdin.write((json.dumps(data)+"\n").encode())
            p.stdin.flush()
            if hold:
                import concurrent.futures
                with concurrent.futures.ThreadPoolExecutor(1) as reader:
                    pending = reader.submit(p.stdout.readline, 2048)
                    try:
                        result = json.loads(pending.result(timeout=10))
                    except Exception:
                        p.kill()
                        raise
                yield p, result
                p.stdin.write(b"exit\n")
                p.stdin.flush()
                out, err = p.communicate(timeout=8)
                assert not out and not err and p.returncode == 0
            else:
                out, err = p.communicate(timeout=14)
                assert not err and p.returncode == 0
                result = json.loads(out)
                assert result["no_driver"] and result["duplicate"]
                yield p, result
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=4)
