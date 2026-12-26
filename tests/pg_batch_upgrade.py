"""Run only via the disposable PG16 harness. Never accept a database address."""

import hashlib
import json
import secrets
from contextlib import contextmanager
from uuid import uuid4

from barlink_studio.accounts import Accounts, digest, encode_password
from barlink_studio.drafts import Drafts
from barlink_studio.infrastructure import DatabaseConfig
from barlink_studio.storage_db import ACCOUNT_CHECKSUM, database_state


def migration(mode, h):
    def test(key, ok):
        h.record(mode+"."+key, bool(ok))
        h.require(ok, key)

    def tables():
        return h.admin("SELECT string_agg(tablename,',' ORDER BY tablename) FROM pg_tables "
                       "WHERE schemaname='studio'").split(",")

    def command(action, expected):
        answer = h.launch(action, expected)
        return (answer["error_code"] == expected and not answer["accepting"] and
                not answer["listening"] and not answer["media_enabled"] and
                (expected != "ok" or (answer["mode"], answer["revision"]) == (state, revision)))

    h.reader_denials(True)
    h.admin(f"""CREATE ROLE studio_auth LOGIN PASSWORD '{h.creds['studio_auth']}';
          GRANT CONNECT ON DATABASE {h.NAME} TO studio_auth;""")
    old = "accounts,audit,drafts,input_refs,login_limits,objects,runtime,schema_version,sessions,snapshots,uploads,volumes"
    added = "attempts,batches,boot_log,fifo,queue_events,queue_runtime,stages,targets,worker_receipts"
    state, revision = ("STOP", 1) if mode == "empty" else (mode, 17)
    test("empty_check", command("check", "migration_required"))
    if mode != "empty":
        h.launch("migrate", "ok", root=h.HERE/"restored")
        h.admin(f"UPDATE studio.runtime SET mode='{mode}',revision=17")
        test("v4_start_refused", command("start", "migration_required"))
        test("exact_v4", tables() == old.split(",") and
             h.admin("SELECT checksum FROM studio.schema_version WHERE version=4") == ACCOUNT_CHECKSUM)
    if mode == "NORMAL":
        uid, draft, accepted, volume, audio, visual = [uuid4() for _ in range(6)]
        tok = secrets.token_urlsafe(32)
        plan = dict(count=1, groups=[dict(voices=[str(audio)], visuals=[str(visual)])], rules=[])
        payload = json.dumps(dict(contract="studio.input.v1", draft=str(accepted), owner=str(uid),
                                  targets=[dict(number=1, allowed=[str(visual)])])).encode()
        with h.db("studio_migrate") as db:
            db.execute("""INSERT INTO studio.accounts(user_id,login_name,display_name,password_hash)
                VALUES (%s,'prior','prior',%s)""", (uid, encode_password(secrets.token_hex(10))))
            db.execute("INSERT INTO studio.sessions(token_hash,user_id) VALUES (%s,%s)", (digest(tok), uid))
            db.execute("INSERT INTO studio.volumes VALUES (%s,'fixture','test','old','test',false)", (volume,))
            db.execute("""INSERT INTO studio.drafts(id,owner_id,plan,state)
                VALUES (%s,%s,%s,'OPEN'),(%s,%s,'{}','ACCEPTED')""",
                       (draft, uid, json.dumps(plan), accepted, uid))
            for version, role, parent in [(audio, "NARRATION", draft),
                                          (visual, "VISUAL", draft), (uuid4(), "VISUAL", accepted)]:
                asset = uuid4()
                db.execute("""INSERT INTO studio.uploads(id,owner_id,draft_id,volume_id,request_id,asset_id,
                    role,suffix,total,expected,block_size,confirmed,reserved,state,samples,rate)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,8,%s,8,8,0,'VALID',8000,8000)""",
                           (version, uid, parent, volume, uuid4(), asset, role,
                            "png" if role == "VISUAL" else "wav", "a"*64))
            db.execute("INSERT INTO studio.snapshots VALUES (%s,%s,1,%s,%s)",
                       (accepted, uid, payload, hashlib.sha256(payload).hexdigest()))
            db.execute("INSERT INTO studio.input_refs VALUES (%s,%s,%s)", (accepted, asset, version))
    before = tables()

    @contextmanager
    def fault(**kw):
        with h.psycopg.connect(**kw) as db:
            class Proxy:
                autocommit = False

                def execute(self, sql, *params):
                    result = db.execute(sql, *params)
                    if "SET version=5" in sql:
                        db.execute("SELECT 1/0")
                    return result
            yield Proxy()
    cfg = DatabaseConfig(h.NAME, h.port, h.creds["studio_migrate"])
    try:
        database_state(cfg, fault, migrate=True)
    except h.psycopg.errors.DivisionByZero:
        test("rollback", tables() == before and (mode == "empty" or
             h.admin("SELECT version FROM studio.schema_version") == "4"))
    else:
        test("rollback", False)
    test("migrate", command("migrate", "ok"))
    test("exact_v5", tables() == sorted((old+","+added).split(",")))
    test("repeat", command("migrate", "ok"))
    test("start", command("start", "ok"))
    test("mode", command("check", "ok"))
    if mode == "empty":
        h.admin("UPDATE studio.schema_version SET version=6")
        test("future", command("migrate", "schema_version"))
        h.admin("UPDATE studio.schema_version SET version=5,fourth_checksum='bad'")
        test("tamper", command("check", "schema_version"))
    if mode == "NORMAL":
        cfg = DatabaseConfig(h.NAME, h.port, h.creds["studio_auth"])
        test("session", Accounts(cfg, h.psycopg.connect).current(tok).user_id == uid)
        view = Drafts(cfg, h.psycopg.connect, None, None, None).view(tok, draft)
        test("prior_plan", view["plan"] == plan and len(view["assets"]) == 2)
        with h.db("studio_auth") as db:
            test("prior_snapshot", db.execute("""SELECT payload,checksum,asset_id,version FROM studio.snapshots
                JOIN studio.input_refs USING(draft_id) WHERE draft_id=%s""", (accepted,)).fetchone()
                 == (payload, hashlib.sha256(payload).hexdigest(), asset, version))
            for field, sql in (("counter_delete", "DELETE FROM studio.fifo"),
                               ("change_order", "UPDATE studio.batches SET number=1"),
                               ("drop_history", "DELETE FROM studio.queue_events"),
                               ("change_mode", "UPDATE studio.runtime SET mode='NORMAL'")):
                try:
                    db.execute(sql)
                except h.psycopg.errors.InsufficientPrivilege:
                    test(field, True)
                else:
                    test(field, False)
