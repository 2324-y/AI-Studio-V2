"""Synchronized independent PostgreSQL sessions. No client credentials are logged."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from barlink_studio.accounts import Rejected
from barlink_studio.volume import Refused


def outcome(call):
    try:
        return "ok", call()
    except (Rejected, Refused) as exc:
        return str(exc), None


def intercept(connect, gate):
    @contextmanager
    def wrapper(**kw):
        with connect(**kw) as db:
            class Proxy:
                autocommit = False

                def execute(self, sql, *args):
                    return gate(db, sql, args)
            yield Proxy()
    return wrapper


def race(connect, close, fixture, key, jobs, lock_sql, check, expected):
    """job 0 holds an observed lock until job 1 has actually blocked."""
    backend, order, done = {}, [], []
    ready = threading.Event()
    barrier = threading.Barrier(2, timeout=6)
    blocked = []

    def run(i):
        def sync(db, sql, args):
            if i in backend or lock_sql not in sql:
                return db.execute(sql, *args)
            backend[i] = db.execute("SELECT pg_backend_pid()").fetchone()[0]
            barrier.wait()
            if i == 1:
                assert ready.wait(4)
            cursor = db.execute(sql, *args)
            order.append(i)
            if i == 0:
                ready.set()
                until = time.monotonic() + 1.35
                while time.monotonic() < until:
                    if fixture.execute("SELECT %s=ANY(pg_blocking_pids(%s))",
                                       (backend[0], backend[1])).fetchone()[0]:
                        blocked.append(1)
                        break
                    time.sleep(.015)
            return cursor
        try:
            result = outcome(lambda: jobs[i](intercept(connect, sync)))
            done.append(i)
            return result
        finally:
            close()

    with ThreadPoolExecutor(max_workers=2) as workers:
        work = [workers.submit(run, i) for i in (0, 1)]
        result = [job.result(timeout=15) for job in work]
    actual = [r[0] for r in result]
    check(key, len(set(backend.values())) == 2 and blocked == [1] and order == [0, 1]
          and actual == expected, "concurrent-PG", sessions=len(set(backend.values())),
          blocked=blocked, locks=order, responses=done, results=actual)
    return [r[1] for r in result]
