"""Isolated PG16 checks called by the owner harness only."""

import secrets
from contextlib import contextmanager
from pathlib import Path

from barlink_studio.accounts import Accounts, Rejected, digest
from barlink_studio.infrastructure import DatabaseConfig
from barlink_studio.storage_db import database_state


def migration(mode, harness):
    h = harness
    admin, launch = h.admin, h.launch

    def test(case, ok):
        h.record(mode + "." + case, bool(ok))
        if not ok:
            raise AssertionError(case)

    def tables():
        return admin("SELECT string_agg(tablename, ',' ORDER BY tablename) FROM pg_tables "
                     "WHERE schemaname='studio'")

    def event(cmd, expected, **kw):
        row = launch(cmd, expected, **kw)
        test(cmd+"_"+expected, row["error_code"] == expected and row["base_ok"] == (expected == "ok")
             and row["media"] == "unconfigured" and row["business"] == "disabled"
             and not any(row[k] for k in ("accepting", "dispatch", "listening", "media_enabled"))
             and (expected != "ok" or (row["mode"], row["revision"]) == (state, revision)))

    h.reader_denials(True)
    h.creds["studio_auth"] = secrets.token_hex(32)
    admin(f"""CREATE ROLE studio_auth LOGIN PASSWORD '{h.creds['studio_auth']}';
          GRANT CONNECT ON DATABASE {h.NAME} TO studio_auth;""")
    state, revision = ("STOP", 1) if mode == "empty" else (mode, 12)
    conf = DatabaseConfig(h.NAME, h.port, h.creds["studio_auth"])
    legacy = h.W / "runtime" / "DEV-02" / "run-20261217-175117-6ea312ea" / "restored"
    if mode != "empty":
        event("check", "migration_required")
        launch("migrate", "ok", root=legacy)
        test("only_two_tables", tables() == "runtime,schema_version")
        launch("migrate", "ok", root=h.HERE / "restored")
        test("only_six_tables", tables() == "accounts,audit,login_limits,runtime,schema_version,sessions")
        admin(f"UPDATE studio.runtime SET mode='{state}',revision=12")
        event("start", "migration_required")
        if state == "NORMAL":
            import subprocess
            import json
            import sys
            code = """
import json,sys,secrets,psycopg
sys.path.insert(0,'src')
from barlink_studio.accounts import Accounts, Rejected
from barlink_studio.infrastructure import DatabaseConfig
svc=Accounts(DatabaseConfig(*json.load(sys.stdin)),psycopg.connect)
name='pre'+secrets.token_hex(6)
pw=secrets.token_hex(9)
svc.register(name,pw)
old=svc.login(name,pw)
current=svc.login(name,pw)
svc.logout(old.token)
for _ in range(8):
    try:svc.login(name,secrets.token_hex(9))
    except Rejected:pass
print(json.dumps([name,pw,old.token,current.token,str(current.actor.user_id)]))
"""
            run = subprocess.run([sys.executable, "-I", "-B", "-c", code], cwd=h.HERE / "restored",
                                 capture_output=True, timeout=24, creationflags=subprocess.CREATE_NO_WINDOW,
                                 input=json.dumps([conf.instance, conf.port, conf.password]).encode())
            test("seed_before", run.returncode == 0 and not run.stderr)
            name, pw, old, current, uid = json.loads(run.stdout)
            expiry = admin("SELECT expires_at FROM studio.sessions")
        if state == "STOP":
            previous = admin("SELECT checksum FROM studio.schema_version")
            admin("UPDATE studio.schema_version SET checksum='bad'")
            event("migrate", "schema_version")
            admin(f"UPDATE studio.schema_version SET checksum='{previous}'")
    else:
        event("start", "migration_required")
    before = tables()

    @contextmanager
    def inject(**kw):
        with h.psycopg.connect(**kw) as conn:
            class Proxy:
                autocommit = False

                def execute(self, sql, *args):
                    result = conn.execute(sql, *args)
                    if "SET version=3" in sql:
                        conn.execute("SELECT 1/0")
                    return result
            yield Proxy()

    cfg = DatabaseConfig(h.NAME, h.port, h.creds["studio_migrate"])
    try:
        database_state(cfg, inject, migrate=True)
    except h.psycopg.errors.DivisionByZero:
        test("rollback", tables() == before and (not before or
             admin("SELECT version FROM studio.schema_version") == "2"))
    else:
        test("rollback", False)
    event("migrate", "ok")
    test("exact_twelve", tables() == "accounts,audit,drafts,input_refs,login_limits,objects,"
         "runtime,schema_version,sessions,snapshots,uploads,volumes")
    event("migrate", "ok")
    event("start", "ok")
    event("check", "ok")
    if mode == "empty":
        previous = admin("SELECT checksum FROM studio.schema_version")
        admin("UPDATE studio.schema_version SET version=99")
        event("start", "schema_version")
        event("migrate", "schema_version")
        admin("UPDATE studio.schema_version SET version=3,checksum='bad'")
        event("check", "schema_version")
        event("migrate", "schema_version")
        admin(f"UPDATE studio.schema_version SET checksum='{previous}'")
    if state == "NORMAL":
        svc = Accounts(conf, h.psycopg.connect)
        test("owner_expiry", str(svc.current(current).user_id) == uid and
             expiry == admin("SELECT expires_at FROM studio.sessions"))
        for label, request, reason in (("revoked", lambda: svc.current(old), "unauthorized"),
                                       ("limited", lambda: svc.login(name, pw), "limited")):
            try:
                request()
            except Rejected as exc:
                test(label, str(exc) == reason)
            else:
                test(label, False)
    with h.db("studio_auth") as db:
        acl = db.execute("""SELECT table_name, string_agg(privilege_type,',' ORDER BY privilege_type)
             FROM information_schema.table_privileges WHERE grantee=current_user
             AND table_schema='studio' GROUP BY table_name""").fetchall()
        test("acl", dict(acl) == {
            "accounts": "SELECT", "drafts": "INSERT,SELECT", "sessions": "DELETE,SELECT",
            "login_limits": "DELETE,INSERT,SELECT,UPDATE", "schema_version": "SELECT",
            "runtime": "SELECT", "volumes": "SELECT", "uploads": "INSERT,SELECT",
            "objects": "INSERT,SELECT", "input_refs": "INSERT,SELECT", "snapshots": "INSERT,SELECT"})
        for key, sql in {"owner": "UPDATE studio.drafts SET owner_id=gen_random_uuid()",
                         "volume": "UPDATE studio.volumes SET enabled=false",
                         "snap": "DELETE FROM studio.snapshots", "ref": "DELETE FROM studio.input_refs",
                         "mode": "UPDATE studio.runtime SET mode='NORMAL'",
                         "object": "UPDATE studio.objects SET key=gen_random_uuid()"}.items():
            try:
                db.execute(sql)
            except h.psycopg.errors.InsufficientPrivilege:
                test("deny_" + key, True)
            else:
                test("deny_" + key, False)
    with h.db("studio_reader") as db:
        test("reader_only", db.execute("""SELECT count(*) FROM information_schema.table_privileges
            WHERE grantee=current_user AND table_schema='studio'""").fetchone() == (2,))
