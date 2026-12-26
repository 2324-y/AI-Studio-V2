"""Real account/draft calls and small synthetic media. No system or production configuration."""

import json
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

from auth_client import ORIGIN, request
from barlink_studio.accounts import Accounts
from barlink_studio.admission import Admission, Core
from barlink_studio.batch_api import BatchAPI
from storage_client import initiate, login, ok, png, send, wav
from storage_fixture import intercept, race


def duel(connect, close, fixture, check, key, jobs, markers, expected):
    def wrap(job, marker):
        def run(observed):
            def tag(db, sql, args):
                if marker in sql:
                    sql = "/*duel*/ " + sql
                return db.execute(sql, *args)
            return job(intercept(observed, tag))
        return run
    return race(connect, close, fixture, key, [wrap(*x) for x in zip(jobs, markers)],
                "/*duel*/", check, expected)


def hold(db, connect, close, check, key, sql, op, marker, delay=0):
    # Fixture session owns the conflicting row while a distinct real backend waits.
    waiting = threading.Event()
    backend = []

    def trace(conn, stmt, args):
        if marker in stmt and not waiting.is_set():
            backend.append(conn.execute("SELECT pg_backend_pid()").fetchone()[0])
            waiting.set()
        return conn.execute(stmt, *args)

    def worker():
        try:
            return op(intercept(connect, trace))
        finally:
            close()
    with ThreadPoolExecutor(1) as pool:
        with db.transaction():
            db.execute(sql)
            pending = pool.submit(worker)
            assert waiting.wait(5)
            start = time.monotonic()
            while not db.execute("SELECT pg_backend_pid()=ANY(pg_blocking_pids(%s))",
                                 (backend[0],)).fetchone()[0]:
                assert time.monotonic()-start < 1.2
                time.sleep(.01)
            if delay:
                time.sleep(delay)
            check(key, not pending.done(), "concurrent-PG", blocked=True, sessions=2)
        return pending.result(timeout=10)


class Lab:
    def __init__(self, config, connect, db, vol, check, close, directory, block=8192, prime=True):
        self.config, self.connect, self.db, self.close = config, connect, db, close
        self.app, self.auth, self.users, self.calls = initiate(config, connect, db, vol, directory, check, block)
        self.check, self.service = check, self.app.service
        self.a, self.b, self.admin = [u[2] for u in self.users]
        self.epoch = uuid4()
        if prime:
            db.execute("UPDATE studio.queue_runtime SET epoch=%s, ready=true", (self.epoch,))
        self.endpoint = BatchAPI(self.admitter(connect), ORIGIN)

    def core(self, factory=None):
        return Core(self.config, factory or self.connect, self.epoch)

    def admitter(self, factory):
        return Admission(self.core(factory), self.service)

    def new(self):
        name, pw = secrets.token_hex(8), secrets.token_hex(12)
        Accounts(self.config, self.connect).register(name, pw)
        return login(self.auth, name, pw)

    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()[0]

    def post(self, who, action, data, **headers):
        return request(self.endpoint, action, data, token=who[0], csrf=who[1],
                       PATH_INFO="/v2/batches/"+action, **headers)[:2]

    def form(self, pair, count=1, narrations=1):
        draft = ok(self.app, pair, "create")["draft"]
        voices = [send(self.app, pair, draft, wav(1200+4*i), "NARRATION", "wav")["version"]
                  for i in range(narrations)]
        photos = [send(self.app, pair, draft, png(i), "VISUAL", "png")["version"]
                  for i in range(2)]
        rules = [dict(voice=voices[0], add=[], exclude=photos[1:])]
        plan = dict(count=count, groups=[dict(voices=voices, visuals=photos)], rules=rules)
        ok(self.app, pair, "plan", dict(draft=draft, plan=plan))
        code, data = self.post(pair, "review", dict(draft=draft))
        assert code == 200 and len(data["targets"]) == count
        return dict(draft=draft, request=str(uuid4()), review=data["review"])

    def submit(self, pair, form):
        code, data = self.post(pair, "submit", form)
        assert code == 200, data.get("error", "submit")
        return data

    def finish(self):
        self.check("tools", self.calls and all(c[1] == 0 for c in self.calls), "native-tool",
                   calls=len(self.calls), outputBytes=sum(c[2] for c in self.calls))
