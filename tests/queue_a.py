"""DEV-04A. End-to-end admission and observed contention on real PG16."""

from uuid import UUID, uuid4

from barlink_studio.accounts import Rejected
from barlink_studio.reclaim import expire
from barlink_studio.submission import preview
from queue_fixture import Lab, duel, hold
from storage_client import ok
from storage_fixture import intercept, outcome


def exercise(config, connect, db, vol, check, close, directory, evidence, record):
    x = Lab(config, connect, db, vol, check, close, directory)
    a, b, admin = x.a, x.b, x.admin
    d, e = x.form(a), x.form(b, 20)
    check("preview_free", x.one("SELECT count(*) FROM studio.batches") == 0 and
          x.one("SELECT count(*) FROM studio.snapshots") == 0)
    for name, who, headers, status in (
            ("admin", admin, {}, 403), ("foreign", b, {}, 403), ("anonymous", (None, None), {}, 401),
            ("origin", a, {"HTTP_ORIGIN": "http://other.invalid"}, 403),
            ("csrf", (a[0], "wrong"), {}, 403)):
        check("deny_"+name, x.post(who, "submit", d, **headers)[0] == status, "WSGI-PG")
    check("no_owner", x.post(a, "submit", dict(d, owner="fake"))[0] == 400, "WSGI-PG")
    for route in ("approve", "issue", "download", "sql", "force"):
        check("no_"+route, x.post(admin, route, d)[0] == 403, "WSGI-PG")
    ok(x.app, a, "edit", dict(draft=d["draft"], title="edited"))
    check("old_review", x.post(a, "submit", d)[0] == 409, "WSGI-PG")

    def refresh(pair, data):
        code, view = x.post(pair, "review", dict(draft=data["draft"]))
        assert code == 200
        data["review"] = view["review"]

    refresh(a, d)

    def prepared(who, data, fault=False):
        key, did = UUID(data["request"]), UUID(data["draft"])
        view = preview(x.service, who[0], did)

        def abort(conn, sql, args):
            result = conn.execute(sql, *args)
            if "INSERT INTO studio.queue_events" in sql:
                raise Rejected("closed")
            return result

        def run(factory):
            svc = x.admitter(intercept(factory, abort) if fault else factory)
            return svc.commit(who[0], did, key, view.checksum, view)
        return run

    action = prepared(a, d)
    result = hold(db, connect, close, check, "mode_blocks_submit",
                  "UPDATE studio.runtime SET mode='STOP',revision=revision+1",
                  lambda c: outcome(lambda: action(c)), "studio.lock_mode()")
    check("mode_wins", result[0] == "closed" and x.one("SELECT last_number FROM studio.fifo") == 0)
    db.execute("UPDATE studio.runtime SET mode='NORMAL',revision=revision+1")
    check("revision_rejected", x.post(a, "submit", d)[0] == 409)
    refresh(a, d)
    refresh(b, e)
    e["request"] = d["request"]
    race = lambda label, jobs, marker, expected: duel(connect, close, db, check, label,
                                                     jobs, [marker, marker], expected)
    _, rb = race("counter_rollback", [prepared(a, d, True), prepared(b, e)],
                 "UPDATE studio.fifo", ["closed", "ok"])
    check("rollback_intact", rb["number"] == 1 and x.one(
        "SELECT state FROM studio.drafts WHERE id=%s", d["draft"]) == "OPEN" and
        x.one("SELECT count(*) FROM studio.snapshots") == 1 and
        x.one("SELECT count(*) FROM studio.input_refs WHERE draft_id=%s", d["draft"]) == 0 and
        x.one("SELECT count(*) FROM studio.stages") == 22, "injected-PG")
    left, right = race("same_key", [prepared(a, d), prepared(a, d)],
                       "FOR UPDATE OF a", ["ok", "ok"])
    check("one_receipt", left == right == x.submit(a, d) and left["number"] == 2 and
          rb == x.submit(b, e) and left["batch"] != rb["batch"], "WSGI-PG")
    check("different_payload", x.post(a, "submit", dict(d, review="0"*64)) ==
          (409, {"error": "conflict"}), "WSGI-PG")
    check("second_key", x.post(a, "submit", dict(d, request=str(uuid4())))[0] == 409)
    db.execute("UPDATE studio.runtime SET mode='STOP',revision=revision+1")
    check("reply_after_stop", x.submit(a, d) == left, "WSGI-PG")
    db.execute("UPDATE studio.runtime SET mode='NORMAL',revision=revision+1")
    c, f = x.new(), x.new()
    u, v = x.form(c, 2, 2), x.form(f, 20, 20)
    first, second = race("ordered_commit", [prepared(c, u), prepared(f, v)],
                         "UPDATE studio.fifo", ["ok", "ok"])
    check("serial", [first["number"], second["number"]] == [3, 4] and x.one(
        "SELECT array_agg(number ORDER BY number) FROM studio.batches") == [1, 2, 3, 4])
    for pair, form, n, m in ((a, d, 1, 1), (b, e, 1, 20), (c, u, 2, 2), (f, v, 20, 20)):
        receipt = x.submit(pair, form)
        batch = receipt["batch"]
        rows = db.execute("""SELECT ordinal,plan_id,voice,samples,rate,allowed FROM studio.targets
            WHERE batch_id=%s ORDER BY ordinal""", (batch,)).fetchall()
        raw = x.one("SELECT payload FROM studio.snapshots WHERE draft_id=%s", form["draft"])
        import json
        data = json.loads(raw)["targets"]
        check(f"mapping_{n}_{m}", len(rows) == m and len({r[1] for r in rows}) == m and
              all(r[0] == t["number"] and str(r[2]) == t["narration"]["version"] and
                  r[3:5] == (t["samples"], t["rate"]) and [str(v) for v in r[5]] ==
                  [z["version"] for z in t["allowed"]] for r, t in zip(rows, data, strict=True))
              and x.one("SELECT count(*) FROM studio.stages WHERE batch_id=%s", batch) == n*2+m,
              "real-media-PG", targets=m, voiceCount=n)
    pair = x.new()
    x1, x2 = x.form(pair), x.form(pair)
    race("competing_keys", [prepared(pair, x1), prepared(pair, x2)], "FOR UPDATE OF a", ["ok", "busy"])
    check("account_limit", x.one("SELECT count(*) FROM studio.batches") == 5 and
          x.one("SELECT count(DISTINCT owner_id) FROM studio.batches") == 5)
    db.execute("UPDATE studio.drafts SET activity=clock_timestamp()-interval '13 hours' WHERE id=%s",
               (d["draft"],))
    with db.transaction():
        check("queue_13h", outcome(lambda: expire(db, x.users[0][3], UUID(d["draft"])))[0] == "closed")
    check("no_admin_drafts", x.post(admin, "review", {"draft": d["draft"]})[0] == 403)
    x.finish()
