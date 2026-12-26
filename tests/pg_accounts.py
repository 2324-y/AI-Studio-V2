"""Real PostgreSQL account scenarios. The isolated fixture alone owns administration."""

import io
import json
import secrets
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from uuid import UUID, uuid4

if __name__ == "__main__":
    sys.path[:0] = [str(Path(__file__).resolve().parent),
                    str(Path(__file__).resolve().parents[1] / "src")]

from auth_client import ORIGIN, request
from barlink_studio.accounts import Accounts, Rejected, Resource, digest, login_name
from barlink_studio.auth_api import AuthAPI, COOKIE
from barlink_studio.infrastructure import DatabaseConfig


def intercept(connect, hook):
    """Keep real transactions. Gate only the timing of selected SQL statements."""
    class Wrapper:
        def __init__(self, conn):
            self.conn = conn
            self.autocommit = conn.autocommit

        def execute(self, sql, *args):
            return hook(self.conn, sql, args)

    @contextmanager
    def gated(**kw):
        with connect(**kw) as db:
            yield Wrapper(db)
    return gated


def restart(config, token, uid, pids):
    child = subprocess.Popen([sys.executable, "-I", "-B", "-X", "utf8", __file__],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             creationflags=subprocess.CREATE_NO_WINDOW)
    pids.append(child)
    data = json.dumps([[config.instance, config.port, config.password], token, str(uid)]).encode()
    try:
        out, err = child.communicate(data, timeout=10)
    except subprocess.TimeoutExpired:
        child.kill()
        child.communicate()
        return False
    return not out and not err and child.returncode == 0


def register_race(config, connect, admin, test, log, key, names, expected):
    barrier = threading.Barrier(2, timeout=6)
    backend, entered, acquired, results = {}, [], [], {}
    blocked = []

    def run(label, name):
        def gate(conn, sql, args):
            if "pg_advisory_xact_lock(164027, 2)" not in sql:
                return conn.execute(sql, *args)
            backend[label] = conn.execute("SELECT pg_backend_pid()").fetchone()[0]
            entered.append(label)
            barrier.wait()
            result = conn.execute(sql, *args)
            acquired.append(label)
            if len(acquired) == 1:
                other = "B" if label == "A" else "A"
                until = time.monotonic() + 1.35
                while time.monotonic() < until:
                    if admin(f"SELECT {backend[label]}=ANY(pg_blocking_pids({backend[other]}))") == "t":
                        blocked.append(other)
                        break
            return result

        service = Accounts(config, intercept(connect, gate))
        try:
            service.register(name, secrets.token_hex(5))
        except Rejected as exc:
            results[label] = str(exc)
        else:
            results[label] = "committed"

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(run, label, name) for label, name in zip(("A", "B"), names)]
        for job in jobs:
            job.result(timeout=14)
    count, distinct = map(int, admin("SELECT count(*),count(DISTINCT login_name) FROM "
                                     "studio.accounts WHERE role='user'").split("|"))
    log("race", case=key, sessions=len(set(backend.values())), arrived=entered,
        lockOrder=acquired, observedWait=blocked, outcomes=results, ordinary=count, distinct=distinct)
    test(key, len(set(backend.values())) == 2 and blocked == acquired[1:] and len(blocked) == 1
         and results[acquired[0]] == "committed" and results[acquired[1]] == expected
         and count == distinct == (3 if expected == "taken" else 99))


def exercise(config, connect, admin, launch, test, log, pids):
    service = Accounts(config, connect)
    app = AuthAPI(service, ORIGIN)
    user, other = "  中文Édit ", "隔离B"
    canonical = login_name(user)
    raw = str(secrets.randbelow(10))
    alt = " " + secrets.token_hex(5) + " "
    replacement = secrets.token_hex(12)

    def fields(name=user, value=raw):
        return dict(username=name, password=value)

    def issue(name=user, value=raw):
        code, data, hdr = request(app, "login", fields(name, value))
        if code != 200:
            raise AssertionError("issue")
        return hdr["Set-Cookie"].split(";")[0].split("=")[1], data["csrf"], data["actor"], hdr

    def count():
        return int(admin("SELECT count(*) FROM studio.accounts WHERE role='user'"))

    def session_count():
        return int(admin("SELECT count(*) FROM studio.sessions"))

    def failures():
        return int(admin("SELECT coalesce(sum(failures),0) FROM studio.login_limits "
                         f"WHERE bucket='{digest(canonical)}'"))

    def invalid(case, fn):
        try:
            fn()
        except Rejected as exc:
            test(case, str(exc) in ("forbidden", "unauthorized"))
        else:
            test(case, False)

    for key, values in (("empty_name", fields("")), ("space_name", fields("   ")),
                        ("empty_password", fields(value=""))):
        test(key, request(app, "register", values)[0] == 400 and count() == 0)
    for action in ("login", "register"):
        for prefix, origin in (("cross", ORIGIN + ".invalid"), ("missing", "")):
            test(prefix + "_" + action, request(app, action, fields(), HTTP_ORIGIN=origin)[0] == 403)
    test("self_role_rejected", request(app, "register", dict(fields(), role="admin"))[0] == 400)
    test("chinese_simple", request(app, "register", fields())[0] == 201 and count() == 1)
    test("first_user", admin("SELECT role FROM studio.accounts") == "user")
    normalized = "中文E\u0301DIT"
    test("canonical_duplicate", request(app, "register", fields(normalized))[0] == 409)
    test("second_user", request(app, "register", fields(other, alt))[0] == 201)
    test("password_spaces", request(app, "login", fields(other, alt.strip()))[0] == 401)
    bt, bc, who_b, _ = issue(other, alt)
    wrong = secrets.token_hex(12)
    unknown = request(app, "login", fields("unknown", wrong))
    failure = request(app, "login", fields(value=wrong))
    test("unknown_equal", failure == unknown and failure[0] == 401 and failures() == 1)
    test("window_commits", all(request(app, "login", fields(normalized, wrong))[0] == 401
                               for _ in range(7)) and failures() == 8)
    test("ninth_blocked", request(app, "login", fields())[0] == 429 and failures() == 8)
    test("distinct_limit", request(app, "login", fields(other, alt))[0] == 200)
    admin("UPDATE studio.login_limits SET started_at=clock_timestamp()-interval '10 minutes'"
          f" WHERE bucket='{digest(canonical)}'")
    test("window_elapsed", request(app, "login", fields(value=wrong))[0] == 401 and failures() == 1)
    token, csrf, who, hdr = issue(normalized)
    uid, bid = UUID(who["user_id"]), UUID(who_b["user_id"])
    test("success_reset", failures() == 0 and who["login"] == canonical and uid != bid)
    test("host_only_cookie", hdr["Set-Cookie"].split("; ") == [
        COOKIE + "=" + token, "Path=/", "Max-Age=43200", "Secure", "HttpOnly", "SameSite=Strict"])
    test("only_digest_absolute_expiry", admin("SELECT count(*) FROM studio.sessions WHERE "
         f"token_hash='{digest(token)}' AND expires_at-issued_at=interval '12 hours'") == "1" and
         admin("SELECT string_agg(column_name,',' ORDER BY column_name) FROM information_schema.columns "
               "WHERE table_schema='studio' AND table_name='sessions'") ==
         "expires_at,issued_at,token_hash,user_id")
    t2, c2, _, _ = issue()
    test("fresh_tokens", t2 != token and csrf != c2 and len(token) == 43)
    test("me", request(app, "me", token=token)[1] == {"actor": who, "csrf": csrf})
    test("unauthenticated", request(app, "me")[0] == 401 and request(app, "logout")[0] == 401)
    test("duplicate_cookie", request(app, "me", HTTP_COOKIE=f"{COOKIE}={token}; {COOKIE}={bt}")[0] == 401)
    test("csrf_required", all(request(app, "profile", {"display": "中文"}, token=token,
         csrf=bad)[0] == 403 for bad in (None, "x", c2, bc)))
    test("unsafe_origin", request(app, "logout", token=token, csrf=csrf, HTTP_ORIGIN="null")[0] == 403)
    for key in ("role", "owner_user_id", "user_id", "enabled", "permissions"):
        test("reject_" + key, request(app, "profile", {"display": "中文", key: str(bid)},
                                    token=token, csrf=csrf)[0] == 400)
    test("blank_display", request(app, "profile", dict(display=" "), token=token, csrf=csrf)[0] == 400)
    test("rename_owner", request(app, "profile", dict(display=" 新名字 "), token=token, csrf=csrf)[0]
         == 200 and request(app, "me", token=token)[1]["actor"] == dict(who, display="新名字")
         and request(app, "me", token=bt)[1]["actor"] == who_b)
    test("missing_logout_csrf", request(app, "logout", token=t2)[0] == 403)
    reply = request(app, "logout", token=t2, csrf=c2)
    test("logout_replay", reply[0] == 200 and "Max-Age=0" in reply[2]["Set-Cookie"]
         and request(app, "me", token=t2)[0] == 401 and request(app, "logout", token=t2, csrf=c2)[0] == 401)
    expiry = f"SELECT expires_at FROM studio.sessions WHERE token_hash='{digest(token)}'"
    before = admin(expiry)
    test("restart_same_expiry", restart(config, token, uid, pids) and before == admin(expiry))
    admin("UPDATE studio.sessions SET issued_at=statement_timestamp()-interval '12 hours', "
          f"expires_at=statement_timestamp() WHERE token_hash='{digest(token)}'")
    test("expired_rejected", request(app, "me", token=token)[0] == 401)
    token, csrf, _, _ = issue()
    t2, c2, _, _ = issue()
    admin(f"UPDATE studio.accounts SET enabled=false WHERE user_id='{uid}'")
    test("disabled", request(app, "login", fields()) == failure and request(app, "me", token=t2)[0] == 401)
    admin(f"UPDATE studio.accounts SET enabled=true WHERE user_id='{uid}'")
    test("bad_old_password", request(app, "password", dict(current=wrong, replacement=replacement),
         token=token, csrf=csrf)[0] == 401 and request(app, "me", token=t2)[0] == 200
         and request(app, "me", token=bt)[0] == 200)
    change = dict(current=raw, replacement=replacement)
    test("csrf_password", request(app, "password", change, token=token, csrf=c2)[0] == 403)
    # Hold a real login after its old KDF has succeeded, before the final lock.
    paused, resume = threading.Event(), threading.Event()

    def hold(conn, sql, args):
        if "hashtextextended" in sql:
            paused.set()
            if not resume.wait(6):
                raise AssertionError("resume")
        return conn.execute(sql, *args)

    old = AuthAPI(Accounts(config, intercept(connect, hold)), ORIGIN)
    with ThreadPoolExecutor(max_workers=1) as pool:
        login = pool.submit(request, old, "login", fields())
        try:
            test("old_login_paused", paused.wait(6))
            changed = request(app, "password", change, token=token, csrf=csrf)
            test("password_commit", changed[0] == 200 and "Max-Age=0" in changed[2]["Set-Cookie"])
        finally:
            resume.set()
        denied = login.result(timeout=7)[0] == 401
    remaining = int(admin(f"SELECT count(*) FROM studio.sessions WHERE user_id='{uid}'"))
    log("race", case="change_login", events=["old_kdf", "change_commit", "old_login_recheck"],
        oldDenied=denied, sessionsAfter=remaining)
    test("stale_password_race", denied and not remaining)
    test("all_revoked", all(request(app, "me", token=t)[0] == 401 for t in (token, t2))
         and request(app, "me", token=bt)[0] == 200 and request(app, "login", fields())[0] == 401)
    token, csrf, new, _ = issue(value=replacement)
    test("new_password", new["user_id"] == str(uid) and new["display"] == "新名字")

    # A second race with two authenticated changes of the very same version.
    t2, c2, _, _ = issue(value=replacement)
    barrier = threading.Barrier(2, timeout=6)
    seen = set()
    next_values = [secrets.token_hex(10), secrets.token_hex(10)]

    def parallel_change(index, t, c):
        def synchronize(conn, sql, args):
            if "FOR UPDATE OF a" in sql:
                if index in seen:
                    barrier.wait()
                seen.add(index)
            return conn.execute(sql, *args)
        target = AuthAPI(Accounts(config, intercept(connect, synchronize)), ORIGIN)
        return request(target, "password", dict(current=replacement, replacement=next_values[index]),
                       token=t, csrf=c)[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(parallel_change, i, t, c) for i, (t, c) in enumerate(((token, csrf), (t2, c2)))]
        statuses = [job.result(timeout=12) for job in jobs]
    log("race", case="two_changes", statuses=statuses)
    test("two_changes", sorted(statuses) == [200, 401] and admin(
        f"SELECT revision FROM studio.accounts WHERE user_id='{uid}'") == "3")
    token, csrf, _, _ = issue(value=next_values[statuses.index(200)])

    # Only a fixture may assign admin. Use a synthetic credential known only to this run.
    admin_name = "fixture-" + secrets.token_hex(6)
    admin(f"""INSERT INTO studio.accounts(login_name,display_name,password_hash,role)
        SELECT '{admin_name}','fixture',password_hash,'admin' FROM studio.accounts WHERE user_id='{bid}'""")
    at, ac, root, _ = issue(admin_name, alt)
    test("admin_fixture", root["role"] == "admin" and count() == 2)
    test("admin_self", request(app, "profile", dict(display="维护"), token=at, csrf=ac)[0] == 200)
    first, second, foreign = uuid4(), uuid4(), uuid4()

    def selector(kind, state):
        def select(db, owner, ids):
            # Parameterized fixture only. No permanent tables for later business stages.
            rows = db.execute("""SELECT resource_id,owner_user_id FROM
                (VALUES (%s::uuid,%s::uuid),(%s::uuid,%s::uuid),(%s::uuid,%s::uuid))
                AS fixture(resource_id,owner_user_id)
                WHERE owner_user_id=%s AND resource_id=ANY(%s::uuid[])""",
                (first, uid, second, uid, foreign, bid, owner, list(ids))).fetchall()
            return [Resource(key, owner_id, kind, state) for key, owner_id in rows]
        return select

    for action, state in (("draft.read", "open"), ("draft.edit", "open"), ("draft.upload", "open"),
                          ("batch.read", "queued"), ("batch.cancel", "running"), ("audio.read", "ready"),
                          ("asset.read", "ready"), ("asset.edit", "ready"), ("asset.preview", "ready"),
                          ("film.read", "published"), ("film.preview", "published"),
                          ("film.download", "published")):
        func = selector(action.split(".")[0], state)
        test("owner_" + action, len(service.owned(token, action, [first, second], func)) == 2)
        invalid("other_" + action, lambda: service.owned(token, action, [foreign], func))
        invalid("admin_" + action, lambda: service.owned(at, action, [first], func))
    invalid("mixed", lambda: service.owned(token, "film.download", [first, foreign], func))
    invalid("unknown_id", lambda: service.owned(token, "film.download", [uuid4()], func))
    invalid("opposite_owner", lambda: service.owned(bt, "film.download", [first], func))
    invalid("wrong_state", lambda: service.owned(token, "batch.cancel", [first], selector("batch", "finished")))
    invalid("wrong_kind", lambda: service.owned(token, "film.download", [first], selector("asset", "published")))
    invalid("faulty_repository", lambda: service.owned(token, "film.download", [foreign],
            lambda *_: [Resource(foreign, bid, "film", "published")]))
    for action in ("maintenance", "approve", "force_state", "reset_other", "operator", "worker",
                   "download_ticket", "path", "sql", "unknown"):
        invalid("privilege_" + action, lambda: service.owned(at, action, [first], func))
        test("route_" + action, request(app, action, token=at, csrf=ac)[0] == 403)
    invalid("unknown_action_user", lambda: service.owned(token, "arbitrary", [first], func))
    invalid("operator_identity", lambda: service.current("operator"))
    invalid("worker_identity", lambda: service.current("worker"))
    marker = secrets.token_hex(12)
    row = dict(task_id=first, stage="render", state="running", progress=70, cpu_percent=14,
               memory_mib=32, waiting="none", debug={"session": marker, "path": marker},
               filename=marker, source=marker, lyrics=marker, url=marker, subtitles=marker, trace=marker)
    invalid("global_user", lambda: service.overview(token, lambda _: [row]))
    view = service.overview(at, lambda _: [row])
    test("global_allowlist", len(view) == 1 and marker not in repr(view) and str(first) not in repr(view)
         and set(view[0]) == {"task", "stage", "state", "progress", "cpu_percent", "memory_mib", "waiting"})
    for field, value in (("progress", True), ("cpu_percent", 101), ("memory_mib", {"raw": marker}),
                         ("state", [marker]), ("stage", marker), ("task_id", marker), ("waiting", marker)):
        invalid("nested_" + field, lambda: service.overview(at, lambda _: [row | {field: value}]))
    admin_new = secrets.token_hex(12)
    test("admin_change_self", request(app, "password", dict(current=alt, replacement=admin_new),
                                    token=at, csrf=ac)[0] == 200 and request(app, "me", token=at)[0] == 401)
    at, ac, _, _ = issue(admin_name, admin_new)
    test("admin_logout", request(app, "logout", token=at, csrf=ac)[0] == 200)

    # Inject an actual SQL error after the account insert, then observe rollback.
    def abort(conn, sql, args):
        if "INSERT INTO studio.audit" in sql:
            return conn.execute("SELECT 1/0")
        return conn.execute(sql, *args)

    capture = io.StringIO()
    bad = AuthAPI(Accounts(config, intercept(connect, abort)), ORIGIN)
    with redirect_stdout(capture), redirect_stderr(capture):
        reply = request(bad, "register", fields("并发X", marker))
    test("after_insert_failure", reply[:2] == (503, {"error": "unavailable"})
         and not capture.getvalue() and marker not in repr(reply) and count() == 2)
    register_race(config, connect, admin, test, log, "same_name", ("并发X", " 并发x "), "taken")
    admin(f"""INSERT INTO studio.accounts(login_name,display_name,password_hash,enabled)
         SELECT 'fill-'||n,'fixture',password_hash,n<>1 FROM studio.accounts,generate_series(1,95) n
         WHERE user_id='{bid}'""")
    test("capacity_setup", count() == 98 and admin(
        "SELECT count(*) FROM studio.accounts WHERE role='user' AND NOT enabled") == "1")
    register_race(config, connect, admin, test, log, "last_slot", ("new-a", "new-b"), "full")
    total = session_count()
    cli = launch("start", "ok")
    again = launch("migrate", "ok")
    test("restart_preserves", count() == 99 and total == session_count() and cli["mode"] == again["mode"]
         == "NORMAL" and restart(config, token, uid, pids))
    test("hundredth", request(app, "register", fields("第100个"))[:2] == (409, {"error": "full"})
         and count() == 99 and admin("SELECT count(*) FROM studio.accounts WHERE role='admin'") == "1")
    test("audit_minimal", admin("SELECT string_agg(column_name,',' ORDER BY column_name) "
         "FROM information_schema.columns WHERE table_schema='studio' AND table_name='audit'") ==
         "at_time,event,user_id" and admin("SELECT count(DISTINCT event) FROM studio.audit") == "6"
         and admin("SELECT count(*) FROM studio.audit WHERE event='register'") == "4")


if __name__ == "__main__":
    try:
        import psycopg
        config, token, uid = json.load(sys.stdin)
        actor = Accounts(DatabaseConfig(*config), psycopg.connect).current(token)
        success = str(actor.user_id) == uid
    except Exception:
        success = False
    raise SystemExit(0 if success else 1)
