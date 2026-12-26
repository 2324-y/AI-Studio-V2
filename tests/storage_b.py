"""Real draft and session boundaries, injected stops and physical write verification."""

import hashlib
import io
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from auth_client import request
from barlink_studio.accounts import digest
from barlink_studio.reclaim import claim, complete, expire, protection, reconcile_exit
from barlink_studio.volume import file_id, plain
from storage_client import call, descriptor, initiate, login, ok, png, restart, send, sha, snapshot, wav
from storage_fixture import outcome


def exercise(config, connect, db, vol, check, close, directory, evidence, record):
    app, auth, users, calls = initiate(config, connect, db, vol, directory, check, 1024)
    service = app.service
    name, secret, a, owner = users[0]
    b, admin = users[1][2], users[2][2]
    draft = ok(app, a, "create")["draft"]
    d = UUID(draft)
    view = dict(draft=draft)

    def scalar(sql, *args):
        return db.execute(sql, args).fetchone()[0]

    def activity():
        return scalar("SELECT activity FROM studio.drafts WHERE id=%s", d)

    def expire_token(token):
        db.execute("""UPDATE studio.sessions SET issued_at=statement_timestamp()-interval '12 hours',
            expires_at=statement_timestamp() WHERE token_hash=%s""", (digest(token),))

    def pending(uid):
        return scalar("SELECT key FROM studio.objects WHERE upload_id=%s AND state='WRITING'", uid)

    def reconcile(uid, key, proof=True, dr=d):
        with service.transaction() as tx:
            return reconcile_exit(tx, vol, owner, dr, UUID(str(uid)), key, stopped=proof)

    def remove_key(key):
        with service.transaction() as tx:
            ticket = claim(tx, vol, owner, d, key)
        with service.transaction() as tx:
            check("delete_mutex", outcome(lambda: claim(tx, vol, owner, d, key))[0] == "busy", "PG")
        with service.transaction() as tx:
            check("no_false_delete", outcome(lambda: complete(tx, vol, ticket))[0] == "busy", "PG")
        vol.discard(ticket.key, ticket.identity)
        with service.transaction() as tx:
            complete(tx, vol, ticket)

    old = activity()
    ok(app, a, "edit", dict(view, title="synthetic"))
    updated = activity()
    ok(app, a, "edit", dict(view, title="synthetic"))
    check("effective_edit", old < updated == activity(), "WSGI")
    data = wav()
    desc = descriptor(draft, data, "NARRATION", "wav")
    uid = ok(app, a, "open", desc)["upload"]
    obj = dict(view, upload=uid)
    first = dict(obj, offset=0)
    block = data[:1024]
    check("open_replay", ok(app, a, "open", desc)["upload"] == uid and activity() == updated, "WSGI")
    check("jump", call(app, a, "chunk", dict(obj, offset=1024), block)[0] == 409, "WSGI")
    check("overflow", call(app, a, "chunk", first, block+b"x")[0] == 409, "WSGI")
    check("early_finish", call(app, a, "finish", obj)[0] == 409 and activity() == updated, "WSGI")
    # A real committed intent, interrupted before creation.
    with service.locked(a[0], d) as (tx, actor, _):
        service._upload(tx, actor, d, UUID(uid))
        key = service._intent(tx, UUID(uid), 0, len(block), sha(block))
    check("prewrite_interrupt", restart(directory, config, a[0], vol, draft, uid) == ["RECEIVING", 0],
          "fresh-process")
    check("proved_absent", reconcile(uid, key) == "DELETED" and activity() == updated, "PG")
    answer = call(app, a, "chunk", first, block, reader=io.BytesIO(block[:51]))
    key = pending(uid)
    check("truncated", answer[0] == 409 and activity() == updated and key, "injected")
    db.execute("UPDATE studio.objects SET lease_until=clock_timestamp() WHERE key=%s", (key,))
    check("unconfirmed_exit", outcome(lambda: reconcile(uid, key, False))[0] == "busy"
          and call(app, a, "cancel", obj)[0] == 409 and call(app, a, "chunk", first, block)[0] == 409,
          "injected")
    with vol.target(key) as path:
        identity = file_id(plain(path))
    check("expired_writer", outcome(lambda: service._confirm(a[0], d, UUID(uid), key, identity))[0] == "expired"
          and scalar("SELECT reserved FROM studio.uploads WHERE id=%s", uid) == len(data)*2, "injected")
    check("isolate_tail", reconcile(uid, key) == "INVALID", "real-files")
    remove_key(key)
    # Stop after fsync and before publishing the offset. No database lock spans body I/O.
    original = service._confirm
    service._confirm = lambda *args: (_ for _ in ()).throw(ConnectionError())
    try:
        code, _ = call(app, a, "chunk", first, block)
    finally:
        service._confirm = original
    key = pending(uid)
    check("after_fsync", code == 503 and key and activity() == updated
          and restart(directory, config, a[0], vol, d, uid) == ["RECEIVING", 0], "fresh-process")
    check("no_tail_promotion", reconcile(uid, key) == "INVALID", "injected")
    code, saved = call(app, a, "chunk", first, block)
    at = activity()
    check("confirmed", code == 200 and saved["offset"] == 1024 and at > updated and
          scalar("SELECT reserved FROM studio.uploads WHERE id=%s", uid) == len(data)*2-1024,
          "real-files", offset=saved.get("offset"), reserved=len(data)*2-1024, sha256=sha(block))
    check("lost_chunk_receipt", ok(app, a, "chunk", first, block) == saved and
          ok(app, a, "progress", obj)["offset"] == 1024 and activity() == at, "WSGI")
    check("conflicting_replay", call(app, a, "chunk", first, bytes(1024))[0] == 409
          and activity() == at, "WSGI")
    ok(app, a, "view", view)
    expire_token(a[0])
    check("expired_session", call(app, a, "progress", obj)[0] == 401 and activity() == at, "WSGI")
    a = login(auth, name, secret)
    check("independent_clocks", restart(directory, config, a[0], vol, d, uid) == ["RECEIVING", 1024]
          and activity() == at, "fresh-process")
    # A pause inside the WSGI input stream allows real cancellation and password change.
    waiting, resume = threading.Event(), threading.Event()

    class Pause:
        def read(self, n):
            waiting.set()
            assert resume.wait(8)
            return data[1024:2048]

    def writer():
        try:
            return call(app, a, "chunk", dict(obj, offset=1024), data[1024:2048], reader=Pause())[0]
        finally:
            close()

    with ThreadPoolExecutor(1) as workers:
        task = workers.submit(writer)
        assert waiting.wait(6)
        try:
            check("cancel_writer", call(app, a, "cancel", obj)[0] == 409 and
                  scalar("SELECT count(*) FROM pg_stat_activity WHERE usename='studio_auth' "
                         "AND state='idle in transaction'") == 0, "concurrent-PG")
            new = secrets.token_hex(11)
            assert request(auth, "password", dict(current=secret, replacement=new), token=a[0], csrf=a[1])[0] == 200
        finally:
            resume.set()
        check("change_mid_write", task.result(timeout=7) == 401 and activity() == at, "concurrent-PG")
    revoked = a
    secret, a = new, login(auth, name, new)
    reconcile(uid, pending(uid))
    for j in range(1024, len(data), 1024):
        ok(app, a, "chunk", dict(obj, offset=j), data[j:j+1024])
    check("resumed", activity() > at and ok(app, a, "progress", obj)["offset"] == len(data), "WSGI")
    service.prepare(a[0], d, UUID(uid))
    check("prepared", restart(directory, config, a[0], vol, d, uid) == ["PREPARED", len(data)], "fresh-process")
    check("rebuild_finish", restart(directory, config, a[0], vol, d, uid, "finish") ==
          ["VALID", len(data)], "fresh-process")
    at = activity()
    check("lost_finish_receipt", ok(app, a, "finish", obj)["state"] == "VALID"
          and len(ok(app, a, "view", view)["assets"]) == 1 and activity() == at, "WSGI")
    pic = send(app, a, draft, png(3), "VISUAL", "png")
    wrong = send(app, a, draft, b"broken", "VISUAL", "png", pic["version"], finish=False)
    check("bad_replacement", call(app, a, "finish", wrong)[0] == 409 and pic["version"] in
          [asset["version"] for asset in ok(app, a, "view", view)["assets"]], "real-media")
    check("invalid_closed", ok(app, a, "progress", wrong)["state"] == "INVALID" and
          not scalar("SELECT count(*) FROM studio.objects WHERE upload_id=%s AND NOT exited",
                     wrong["upload"]), "real-files")
    ok(app, a, "cancel", wrong)
    new_pic = send(app, a, draft, png(4), "VISUAL", "png", pic["version"])
    check("replace_one", pic["asset"] == new_pic["asset"] and pic["version"] != new_pic["version"]
          and len(ok(app, a, "view", view)["assets"]) == 2, "real-media")
    foreign_draft = ok(app, b, "create")["draft"]
    foreign = send(app, b, foreign_draft, png(4), "VISUAL", "png")
    other_draft = ok(app, a, "create")["draft"]
    other = send(app, a, other_draft, png(4), "VISUAL", "png")
    check("no_shared_versions", len({foreign["version"], other["version"], new_pic["version"]}) == 3,
          "real-objects")
    before = snapshot(db, vol)
    for label, bad in (("foreign", foreign), ("other_draft", other), ("retired", pic)):
        result = call(app, a, "remove", dict(view, versions=[new_pic["version"], bad["version"]]))
        check("mixed_"+label, result[0] == 403 and snapshot(db, vol) == before, "real-objects")
    unfinished = descriptor(draft, data, "SFX", "wav")
    current = ok(app, a, "open", unfinished)["upload"]
    tmp = dict(view, upload=current)
    expired = login(auth, name, secret)
    expire_token(expired[0])
    routes = {"edit": dict(view, title="changed"), "remove": dict(view, versions=[new_pic["version"]]),
              "view": view, "progress": tmp, "open": descriptor(draft, data, "SFX", "wav"),
              "finish": tmp, "chunk": dict(tmp, offset=0), "cancel": tmp, "create": {}}
    for who, pair, expected in (("foreign", b, 403), ("admin", admin, 403),
                                ("anonymous", (None, None), 401), ("expired", expired, 401),
                                ("revoked", revoked, 401)):
        for route, params in routes.items():
            if who == "foreign" and route == "create":
                continue
            before = snapshot(db, vol)
            status, _ = call(app, pair, route, params, block if route == "chunk" else None)
            after = snapshot(db, vol)
            check("deny_"+who+"_"+route, status == expected and before == after, "real-objects",
                  http=status, dbDelta=int(before[0] != after[0]), fileDelta=int(before[1] != after[1]))
    for name0, extra in (("csrf", {"HTTP_X_CSRF_TOKEN": ""}), ("origin", {"HTTP_ORIGIN": "null"})):
        before = snapshot(db, vol)
        check("transport_"+name0, call(app, a, "cancel", tmp, override=extra)[0] == 403 and
              before == snapshot(db, vol), "real-objects")
    before = snapshot(db, vol)
    check("owner_injection", call(app, a, "open", dict(unfinished, owner_id=str(owner)))[0] == 409
          and snapshot(db, vol) == before, "real-objects")
    # Real session expiry while the writer waits on the draft, not just before the call.
    test_token = login(auth, name, secret)

    from storage_fixture import intercept
    from barlink_studio.draft_api import DraftAPI
    from barlink_studio.drafts import Drafts
    from auth_client import ORIGIN
    started = threading.Event()
    backend = []

    def observe(conn, sql, args):
        if "FROM studio.drafts" in sql and "FOR UPDATE" in sql:
            backend.append(conn.execute("SELECT pg_backend_pid()").fetchone()[0])
            started.set()
        return conn.execute(sql, *args)

    delayed_app = DraftAPI(Drafts(config, intercept(connect, observe), vol,
                                  service.limits, service.probe), ORIGIN)

    def delayed():
        try:
            return call(delayed_app, test_token, "edit", dict(view, title="late"))[0]
        finally:
            close()

    with ThreadPoolExecutor(1) as workers:
        with db.transaction():
            db.execute("SELECT 1 FROM studio.drafts WHERE id=%s FOR UPDATE", (d,))
            late = workers.submit(delayed)
            assert started.wait(4)
            stop = time.monotonic() + 1.5
            while time.monotonic() < stop:
                if scalar("SELECT pg_backend_pid()=ANY(pg_blocking_pids(%s))", backend[0]):
                    break
                time.sleep(.02)
            else:
                raise AssertionError("wait")
            expire_token(test_token[0])
        check("expiry_after_lock", late.result(timeout=6) == 401 and
              ok(app, a, "view", view)["title"] == "synthetic", "concurrent-PG", blocked=True)
    # Short fixture time changes only. Confirm flags are not silently cleared by expiry.
    def age(hours):
        db.execute("UPDATE studio.drafts SET activity=clock_timestamp()-%s*interval '1 hour' WHERE id=%s",
                   (hours, d))

    def collect():
        with service.transaction() as tx:
            expire(tx, owner, d)

    age(12)
    check("active_upload_held", outcome(collect)[0] == "busy", "PG")
    age(0)
    ok(app, a, "chunk", dict(tmp, offset=0), block)
    for j in range(1024, len(data), 1024):
        ok(app, a, "chunk", dict(tmp, offset=j), data[j:j+1024])
    service.prepare(a[0], d, UUID(current))
    age(12)
    check("prepared_held", outcome(collect)[0] == "busy", "PG")
    age(0)
    ok(app, a, "cancel", tmp)
    ok(app, a, "remove", dict(view, versions=[new_pic["version"]]))
    check("owner_remove", len(ok(app, a, "view", view)["assets"]) == 1, "real-objects")
    age(11)
    check("not_due", outcome(collect)[0] == "early", "PG")
    age(12)
    collect()
    check("expired_12h", scalar("SELECT state FROM studio.drafts WHERE id=%s", d) == "DELETING"
          and call(app, a, "view", view)[0] == 409, "PG")
    epoch = datetime(2026, 1, 1, tzinfo=timezone.utc)
    check("boot_and_terminal", not protection(epoch + timedelta(hours=11), epoch, epoch)[0]
          and protection(epoch + timedelta(hours=12), epoch, epoch) == (True, epoch+timedelta(hours=1))
          and not protection(epoch + timedelta(days=1), epoch, epoch, occupied=True)[0], "rule")
    check("native_exit", all(type(rc) is int for _, rc, _ in calls), "native-tool",
          exits=[rc for _, rc, _ in calls], outputs=sum(n for _, _, n in calls))
