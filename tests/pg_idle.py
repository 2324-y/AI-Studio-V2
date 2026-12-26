"""PG16 synthetic identities. Private fixture clocks and memory bytes only."""

import hashlib
import io
import secrets
from datetime import timedelta
from uuid import uuid4

from auth_client import ORIGIN, request
from storage_fixture import intercept, outcome, race
from barlink_studio.accounts import (
    Accounts, IdleMaintenance, Protection, csrf_for, encode_password,
)
from barlink_studio.auth_api import AuthAPI
from barlink_studio.capacity import Limits
from barlink_studio.draft_api import DraftAPI
from barlink_studio.drafts import Drafts
from barlink_studio.infrastructure import Incompatible


_CLEAR = Protection(False, False, False, False)


class MemoryVolume:
    """Exercise real upload intent, session recheck and row locks without a physical drive."""

    def __init__(self, fixture):
        self.volume_id = uuid4()
        self.filesystem = str(uuid4())
        self.data = {}
        self.during = None
        fixture.execute("INSERT INTO studio.volumes VALUES (%s,%s,'synthetic','memory','test',true)",
                        (self.volume_id, self.filesystem))

    def free(self):
        return 1024**2

    def bound(self, db):
        assert db.execute("SELECT 1 FROM studio.volumes WHERE volume_id=%s AND enabled",
                          (self.volume_id,)).fetchone() == (1,)

    def create(self, key, read, length, checksum):
        body = read(length)
        assert key not in self.data and hashlib.sha256(body).hexdigest() == checksum
        self.data[key] = body
        if self.during:
            self.during()
        return key.hex

    def read(self, key, identity):
        assert identity == key.hex
        return io.BytesIO(self.data[key])


def exercise(phase, cfg, connect, db, check):
    def one(sql, *params):
        return db.execute(sql, params).fetchone()[0]

    assert one("SELECT current_database()") == cfg.instance
    assert one("SELECT current_user") == "studio_migrate"
    svc = Accounts(cfg, connect)
    api = AuthAPI(svc, ORIGIN)
    admin_pw = secrets.token_hex(10)
    admin_id = db.execute("""INSERT INTO studio.accounts(login_name,display_name,password_hash,role)
             VALUES ('chief','chief',%s,'admin'),('peer','peer',%s,'admin') RETURNING user_id""",
                          (encode_password(admin_pw), encode_password(secrets.token_hex(16)))).fetchone()[0]
    chief = svc.login("chief", admin_pw).token

    def call(token, action, data=None, **kw):
        headers = dict(token=token, csrf=csrf_for(token))
        if action == "accounts":
            headers["REQUEST_METHOD"] = "GET"
        return request(api, action, data, **(headers | kw))

    def known(name):
        return one("SELECT user_id FROM studio.accounts WHERE login_name=%s", name)

    def active(uid):
        return one("SELECT last_active_at FROM studio.accounts WHERE user_id=%s", uid)

    def sessions(uid):
        return one("SELECT count(*) FROM studio.sessions WHERE user_id=%s", uid)

    def cancelled(uid):
        return one("SELECT cancelled_at IS NOT NULL FROM studio.accounts WHERE user_id=%s", uid)

    def age(uid, hours=961):
        db.execute("""UPDATE studio.accounts SET last_active_at=clock_timestamp()-%s*interval '1 hour'
                   WHERE user_id=%s""", (hours, uid))

    def new(name):
        pw = secrets.token_hex(14)
        svc.register(name, pw)
        actor = svc.login(name, pw)
        return actor.actor.user_id, actor.token, pw

    def target(uid):
        return next({k: x[k] for k in ("user_id", "login", "revision")}
                    for x in call(chief, "accounts")[1]["accounts"] if x["user_id"] == str(uid))

    def reset(fields):
        return call(chief, "reset-password", fields)

    def scan(connection=connect, signal=_CLEAR):
        return IdleMaintenance(cfg, connection, lambda *_: signal).run()

    def sync(key, first, second, selector, expected=("ok", "ok")):
        # Expose only the intended target SQL to the shared real-lock observer.
        def job(i, fn):
            def run(factory):
                # Prepend an inert tag immediately before the designated lock.
                from contextlib import contextmanager
                @contextmanager
                def gated(**kw):
                    with factory(**kw) as proxy:
                        class Tagged:
                            autocommit = False

                            def execute(self, sql, *params):
                                if selector[i](sql):
                                    sql = "/*target_lock*/ " + sql
                                return proxy.execute(sql, *params)
                        yield Tagged()
                return fn(gated)
            return run
        return race(connect, lambda: None, db, key, [job(0, first), job(1, second)],
                    "/*target_lock*/", check, list(expected))

    def row(sql):
        return "FOR UPDATE" in sql and "OF a" not in sql

    def capacity(sql):
        return "pg_advisory_xact_lock(164027, 2)" in sql

    def effective(sql):
        return "FOR UPDATE OF a" in sql

    vol = MemoryVolume(db)
    limits = Limits(1024, 4096, 64, 8)

    def drafts(factory=connect):
        return Drafts(cfg, factory, vol, limits, None)

    def reserve(token, draft, factory=connect):
        return drafts(factory).reserve(token, draft, uuid4(), "VISUAL", "png", 8,
                                       hashlib.sha256(b"abcdefgh").hexdigest())

    if phase == "conflict":
        uid, token, pw = new("recent")
        age(uid)
        _, n = sync("login_first", lambda c: Accounts(cfg, c).login("recent", pw), scan, (row, row))
        check("login_saved", n == 0 and not cancelled(uid) and sessions(uid) == 2)
        age(uid)
        n, _ = sync("cancel_first", scan, lambda c: Accounts(cfg, c).login("recent", pw),
                    (row, row), ("ok", "unauthorized"))
        check("late_login_denied", n == 1 and cancelled(uid) and sessions(uid) == 0)
        uid, token, pw = new("stale")
        fields = target(uid)
        change = lambda c: Accounts(cfg, c).reset_password(chief, **fields)
        sync("reset_vs_old_login", change, lambda c: Accounts(cfg, c).login("stale", pw),
             (row, row), ("ok", "unauthorized"))
        check("no_old_session", sessions(uid) == 0)
        age(uid)
        fields = target(uid)
        _, n = sync("reset_vs_cancel", change, scan, (row, row))
        check("stale_scan_retry", n == 0 and not cancelled(uid) and scan() == 1 and cancelled(uid))
        uid, token, pw = new("racing")
        fields = target(uid)
        age(uid)
        n, _ = sync("cancel_vs_reset", scan, change, (row, row), ("ok", "forbidden"))
        check("cancel_won", n == 1 and cancelled(uid) and sessions(uid) == 0)
        uid, token, pw = new("race-open")
        age(uid)
        draft, n = sync("new_draft_vs_cancel", lambda c: drafts(c).create(token), scan, (effective, row))
        check("draft_saved", n == 0 and not cancelled(uid))
        age(uid)
        upload, n = sync("new_upload_vs_cancel", lambda c: reserve(token, draft, c), scan, (effective, row))
        check("upload_saved", n == 0 and not cancelled(uid) and
              one("SELECT reserved FROM studio.uploads WHERE id=%s", upload) == 16)
        age(uid)
        check("active_real_refs", scan() == 0 and not cancelled(uid))
        age(uid, 1)
        uid, token, pw = new("last")
        count = lambda: one("SELECT count(*) FROM studio.accounts WHERE role='user' AND cancelled_at IS NULL")
        db.execute("""INSERT INTO studio.accounts(login_name,display_name,password_hash,enabled)
                   SELECT 'fill'||i,'fixture','!',i<>1 FROM generate_series(1,%s) i""", (99-count(),))
        check("full_includes_disabled", count() == 99 and
              outcome(lambda: svc.register("full", secrets.token_hex(8)))[0] == "full")
        age(uid)
        a, b = sync("two_scans", scan, scan, (capacity, capacity))
        check("one_release", [a, b] == [1, 0] and count() == 98 and
              one("SELECT count(*) FROM studio.audit WHERE user_id=%s AND event='idle_cancel'", uid) == 1)
        def register(name):
            return lambda c: Accounts(cfg, c).register(name, secrets.token_hex(10))
        sync("compete_last_slot", register("slot-one"), register("slot-two"),
             (capacity, capacity), ("ok", "full"))
        check("one_winner", count() == 99 and known("slot-one") != uid and
              one("SELECT count(*) FROM studio.accounts WHERE login_name='slot-two'") == 0)
        return

    def web(case, passed):
        check(case, passed, "WSGI-PG")

    def login(name, pw):
        return request(api, "login", dict(username=name, password=pw))

    svc.register("unseen", secrets.token_hex(16))
    check("creation_clock", one("""SELECT created_at=last_active_at AND created_at IS NOT NULL
          FROM studio.accounts WHERE login_name='unseen'"""))
    uid, token, pw = new("bro1")
    original = svc.current(token)
    reset_value = "123456"
    check("created", one("SELECT created_at=last_active_at OR last_active_at>created_at "
                          "FROM studio.accounts WHERE user_id=%s", uid))
    web("not_default", pw != reset_value and login("bro1", reset_value)[0] == 401)
    age(uid, 1)
    before = active(uid)
    web("rename", call(token, "profile", {"display": "小林"})[0] == 200 and active(uid) > before)
    after = svc.current(token)
    web("fixed_identity", original.display == "bro1" and after.display == "小林" and
        (after.login, after.user_id, after.role) == ("bro1", uid, "user"))
    web("no_alias", login("小林", pw)[0] == 401)
    code, me, hdr = login("bro1", pw)
    web("fixed_login", code == 200 and me["actor"]["user_id"] == str(uid))
    sid, stoken, spw = new("小林")
    web("display_collision", sid != uid and login("小林", pw)[0] == 401 and
        login("小林", spw)[1]["actor"]["user_id"] == str(sid))
    for key in ("username", "role", "user_id", "login", "owner_id"):
        web("reject_profile_"+key, call(token, "profile", {"display": "x", key: "admin"})[0] == 400)
    web("ordinary_directory", call(token, "accounts")[0] == 403)
    code, directory, _ = call(chief, "accounts")
    web("minimal_projection", code == 200 and len(directory["accounts"]) == 3 and {x["login"] for x in directory["accounts"]} == {"unseen", "bro1", "小林"} and all(
        set(user) == {"user_id", "login", "display", "created_at", "last_active_at", "status",
                      "cancelled_at", "revision"} for user in directory["accounts"]))
    fields = target(uid)
    web("ordinary_reset", call(token, "reset-password", fields)[0] == 403)
    web("no_session", request(api, "reset-password", fields)[0] == 401)
    web("wrong_origin", call(chief, "reset-password", fields, HTTP_ORIGIN="https://other.invalid")[0] == 403)
    web("csrf", call(chief, "reset-password", fields, csrf="invalid")[0] == 403)
    web("old_route", call(chief, "reset_other", fields)[0] == 403)
    web("no_custom_reset", reset(dict(fields, password=secrets.token_hex(6)))[0] == 400)
    web("wrong_account", reset(dict(fields, login="小林"))[0] == 403)
    for name in ("chief", "peer"):
        web("no_reset_"+name, reset(dict(fields, login=name, user_id=str(known(name))))[0] == 403)
    did, dt, _ = new("disabled")
    db.execute("UPDATE studio.accounts SET enabled=false WHERE user_id=%s", (did,))
    web("disabled", reset(target(did))[0] == 403 and call(dt, "me")[0] == 401)
    for op in ("cancel-account", "expire", "impersonate", "disable", "enable", "sql", "role", "restore"):
        web("no_"+op, call(chief, op, fields)[0] == 403)
    web("old_session_count", sessions(uid) >= 2)
    other = sessions(sid)
    before = active(uid)
    result = reset(fields)
    web("admin_ack_only", result[:2] == (200, {"ok": True}) and "Set-Cookie" not in result[2] and
        sessions(uid) == 0 and svc.current(chief).user_id == admin_id)
    check("activity_unchanged", active(uid) == before and sessions(sid) == other and
          svc.current(stoken).user_id == sid)
    web("revoked", call(token, "me")[0] == 401 and login("bro1", pw)[0] == 401)
    web("reset_replay", reset(fields)[0] == 409)
    fresh = svc.login("bro1", reset_value)
    web("identity_retained", fresh.actor == after)
    new_pw = secrets.token_hex(16)
    age(uid, 2)
    older = active(uid)
    web("wrong_current", call(fresh.token, "password", dict(current=pw, replacement=new_pw))[0] == 401
        and active(uid) == older)
    web("self_change", call(fresh.token, "password", dict(current=reset_value, replacement=new_pw))[0] == 200
        and active(uid) > older and sessions(uid) == 0)
    web("stale_after_self", reset(fields)[0] == 409 and login("bro1", reset_value)[0] == 401
        and login("bro1", new_pw)[0] == 200)
    check("actor_audit", one("SELECT count(*) FROM studio.audit WHERE user_id=%s AND actor_id=%s "
          "AND event='admin_reset'", uid, admin_id) == 1)
    web("fresh_salts", reset(target(sid))[0] == 200 and reset(target(uid))[0] == 200 and
        one("SELECT count(DISTINCT password_hash) FROM studio.accounts WHERE user_id IN (%s,%s)",
            uid, sid) == 2)
    check("no_secret_audit", one("SELECT string_agg(column_name,',' ORDER BY column_name) "
          "FROM information_schema.columns WHERE table_schema='studio' AND table_name='audit'")
          == "actor_id,at_time,event,user_id")
    fields = target(uid)
    def abort(conn, sql, args):
        result = conn.execute(sql, *args)
        if "INSERT INTO studio.audit" in sql:
            raise RuntimeError("injected")
        return result
    fault_api = AuthAPI(Accounts(cfg, intercept(connect, abort)), ORIGIN)
    live = svc.login("bro1", reset_value)
    code, body, hdr = request(fault_api, "reset-password", fields, token=chief, csrf=csrf_for(chief))
    check("audit_rollback", code == 503 and body == {"error": "unavailable"} and "Set-Cookie" not in hdr
          and target(uid) == fields and svc.current(live.token).user_id == uid, "injected-PG")

    now = one("SELECT clock_timestamp()")
    def clock(conn, sql, args):
        # Only the idle predicates and cancellation timestamp are frozen in this fixture.
        return conn.execute(sql.replace("clock_timestamp()", f"TIMESTAMPTZ '{now.isoformat()}'"), *args)
    frozen = intercept(connect, clock)
    def boundary(delta):
        db.execute("UPDATE studio.accounts SET last_active_at=%s WHERE user_id=%s",
                   (now - timedelta(hours=960) + timedelta(seconds=delta), uid))
    boundary(1)
    check("one_second_left", scan(frozen) == 0 and not cancelled(uid), "clock-PG")
    boundary(0)
    check("exact_960", scan(frozen) == 1 and cancelled(uid) and sessions(uid) == 0, "clock-PG")
    check("tombstone", one("SELECT password_hash='' AND cancelled_at=%s AND "
          "cancellation_reason='inactive_40_days' FROM studio.accounts WHERE user_id=%s", now, uid))
    web("irreversible", reset(target(uid))[0] == 403 and login("bro1", reset_value)[0] == 401
        and outcome(lambda: svc.register("BRO1", new_pw))[0] == "taken" and known("bro1") == uid)
    gone = next(x for x in call(chief, "accounts")[1]["accounts"] if x["user_id"] == str(uid))
    web("cancelled_projection", gone["status"] == "cancelled" and gone["cancelled_at"] is not None)
    age(admin_id)
    age(did)
    check("exempt", scan() == 0 and not cancelled(admin_id) and not cancelled(did))

    uid, token, pw = new("pending")
    age(uid)
    before = active(uid)
    web("no_false_activity", call(token, "me")[0] == 200 and
        call(token, "profile", dict(display="pending"))[0] == 200 and login("pending", new_pw)[0] == 401
        and active(uid) == before)
    check("absent_provider", IdleMaintenance(cfg, connect).run() == 0 and not cancelled(uid))
    for case, signal in (("unknown", None), ("partial", Protection(None, False, False, False)),
                         ("batch", Protection(True, False, False, False)),
                         ("delivery", Protection(False, True, False, False)),
                         ("reconcile", Protection(False, False, True, False)),
                         ("cleanup", Protection(False, False, False, True))):
        check("held_"+case, scan(signal=signal) == 0 and not cancelled(uid), "protection-fixture")
    for mode in ("STOP", "MAINTENANCE", "DRAINING"):
        db.execute("UPDATE studio.runtime SET mode=%s,revision=revision+1", (mode,))
        try:
            scan()
        except Incompatible as exc:
            check("refuse_"+mode, str(exc) == "closed" and not cancelled(uid))
        else:
            check("refuse_"+mode, False)
    db.execute("UPDATE studio.runtime SET mode='NORMAL',revision=revision+1")
    def unknown(conn, sql, args):
        if sql == "SELECT * FROM studio.lock_mode()":
            return conn.execute("SELECT 'UNKNOWN'::text,1::bigint")
        return conn.execute(sql, *args)

    try:
        scan(intercept(connect, unknown))
    except Incompatible as exc:
        check("unknown_mode", str(exc) == "unknown_mode" and not cancelled(uid), "injected-PG")
    else:
        check("unknown_mode", False)
    previous = sessions(uid)
    try:
        scan(intercept(connect, abort))
    except RuntimeError as exc:
        check("cancel_audit_atomic", str(exc) == "injected" and previous == sessions(uid) == 1 and
              not cancelled(uid) and svc.current(token).user_id == uid, "injected-PG")
    else:
        check("cancel_audit_atomic", False)
    check("catch_up", scan() == 1 and scan() == 0 and cancelled(uid))
    uid, token, pw = new("changed")
    age(uid)
    svc.rename(token, "仍在使用")
    check("rename_renews", scan() == 0 and not cancelled(uid))
    age(uid)
    svc.login("changed", pw)
    check("login_renews", scan() == 0 and not cancelled(uid))
    age(uid)
    svc.change_password(token, pw, new_pw)
    check("password_renews", scan() == 0 and not cancelled(uid))
    for reason in ("self", "administrator"):
        uid, token, pw = new("upload-"+reason)
        age(uid, 2)
        before = active(uid)
        service = drafts()
        draft = service.create(token)
        check(reason+"_created", active(uid) > before)
        age(uid, 1)
        before = active(uid)
        up = reserve(token, draft)
        check(reason+"_reserved", active(uid) > before)
        before = active(uid)
        service.progress(token, draft, up)
        service.view(token, draft)
        check(reason+"_poll", active(uid) == before)
        def revoke():
            if reason == "self":
                svc.change_password(token, pw, new_pw)
            else:
                assert reset(target(uid))[0] == 200
        vol.during = revoke
        block = b"abcdefgh"
        status, _ = outcome(lambda: service.append(token, draft, up, 0, hashlib.sha256(block).hexdigest(),
                                                   len(block), io.BytesIO(block).read))
        check(reason+"_old_confirm_denied", status == "unauthorized" and sessions(uid) == 0 and
              db.execute("""SELECT u.confirmed,u.reserved,o.state,u.owner_id FROM studio.uploads u
                  JOIN studio.objects o ON u.id=o.upload_id WHERE u.id=%s""",
                         (up,)).fetchone() == (0, 16, "WRITING", uid), "upload-PG-memory")
        age(uid)
        check(reason+"_no_idle", scan() == 0 and not cancelled(uid))
        if reason == "administrator":
            asset_app = DraftAPI(service, ORIGIN)
            web("admin_content", request(asset_app, "view", {"draft": str(draft)},
                PATH_INFO="/v2/drafts/view", token=chief, csrf=csrf_for(chief))[0] == 403)
            restored = svc.login("upload-"+reason, reset_value)
            check("owner_retained", restored.actor.user_id == uid
                  and service.progress(restored.token, draft, up)["offset"] == 0)
    # Inconsistent recovery states are isolated fixture rows, never produced by a client.
    uid, token, pw = new("guard-orphans")
    draft = drafts().create(token)
    age(uid)
    check("draft_only", scan() == 0 and not cancelled(uid))
    up = reserve(token, draft)
    age(uid)
    db.execute("UPDATE studio.drafts SET state='DELETED' WHERE id=%s", (draft,))
    check("upload_only", scan() == 0 and not cancelled(uid), "injected-PG")
    db.execute("UPDATE studio.uploads SET state='CANCELLED',reserved=0 WHERE id=%s", (up,))
    db.execute("""INSERT INTO studio.snapshots(draft_id,owner_id,revision,payload,checksum)
                  VALUES (%s,%s,1,%s,%s)""", (draft, uid, b"{}", hashlib.sha256(b"{}").hexdigest()))
    db.execute("""INSERT INTO studio.input_refs SELECT draft_id,asset_id,id
                  FROM studio.uploads WHERE id=%s""", (up,))
    check("snapshot_only", scan() == 0 and not cancelled(uid), "injected-PG")
    check("no_unrelated_change", known("bro1") != known("小林") and not cancelled(sid))
