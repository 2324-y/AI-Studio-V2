"""PG16-only development harness. The old schemas are run from sealed source snapshots."""

from contextlib import contextmanager
import secrets

from barlink_studio.accounts import Accounts, IdleMaintenance, Protection, encode_password
from barlink_studio.infrastructure import DatabaseConfig, Incompatible
from barlink_studio.storage_db import database_state, CHECKSUM, ACCOUNT_CHECKSUM


def migration(mode, h, config, connect, check):
    admin = h.admin
    state, rev = ("STOP", 1) if mode == "empty" else (mode, 73)
    src3 = h.W / "backups" / "DEV-03" / h.HERE.name / "source"
    src2 = h.W / "runtime" / "DEV-03" / "run-20261217-181212-5269a69d" / "restored"
    exact = ("accounts,audit,drafts,input_refs,login_limits,objects,runtime,schema_version,"
             "sessions,snapshots,uploads,volumes")

    def tables():
        return admin("SELECT string_agg(tablename,',' ORDER BY tablename) FROM pg_tables "
                     "WHERE schemaname='studio'")

    def event(cmd, expected, **kw):
        answer = h.launch(cmd, expected, **kw)
        return (answer["error_code"] == expected and answer["base_ok"] == (expected == "ok")
                and not any(answer[k] for k in ("accepting", "dispatch", "listening", "media_enabled"))
                and (expected != "ok" or (answer["mode"], answer["revision"]) == (state, rev)))

    check("no_auto_migration", event("check", "migration_required"))
    if mode != "empty":
        h.launch("migrate", "ok", root=src2)
        check("six", tables() == "accounts,audit,login_limits,runtime,schema_version,sessions")
        admin(f"UPDATE studio.runtime SET mode='{state}',revision=73")
        check("v3", event("migrate", "ok", root=src3) and tables() == exact)
        check("v3_checksum", admin("SELECT checksum FROM studio.schema_version") == CHECKSUM)
        check("need_v4", event("start", "migration_required"))
        with h.db("studio_migrate") as db:
            pw = secrets.token_hex(12)
            uid = db.execute("""INSERT INTO studio.accounts(login_name,display_name,password_hash)
                VALUES ('legacy','legacy',%s) RETURNING user_id""", (encode_password(pw),)).fetchone()[0]
    migration_config = DatabaseConfig(h.NAME, h.port, h.creds["studio_migrate"])

    @contextmanager
    def fault(**kw):
        with connect(**kw) as db:
            class Proxy:
                autocommit = False

                def execute(self, sql, *params):
                    result = db.execute(sql, *params)
                    if "SET version=4" in sql:
                        db.execute("SELECT 1/0")
                    return result
            yield Proxy()
    try:
        database_state(migration_config, fault, migrate=True)
    except h.psycopg.errors.DivisionByZero:
        check("rollback", (not tables() if mode == "empty" else
              (tables() == exact and admin("SELECT version FROM studio.schema_version") == "3"
               and admin("SELECT count(*) FROM information_schema.columns WHERE table_schema='studio' "
                         "AND column_name='cancelled_at'") == "0")), "injected")
    else:
        check("rollback", False)
    check("upgrade", event("migrate", "ok") and tables() == exact)
    check("repeat", event("migrate", "ok"))
    check("mode_revision", event("check", "ok") and event("start", "ok"))
    check("checksum", admin("SELECT checksum FROM studio.schema_version WHERE version=4")
          == ACCOUNT_CHECKSUM)
    check("history_hash", admin("SELECT third_checksum FROM studio.schema_version") == CHECKSUM)
    if mode == "empty":
        admin("UPDATE studio.schema_version SET third_checksum='bad'")
        check("reject_history", event("migrate", "schema_version"))
        admin(f"UPDATE studio.schema_version SET third_checksum='{CHECKSUM}',version=5")
        check("reject_future", event("start", "schema_version"))
        admin("UPDATE studio.schema_version SET version=4,checksum='bad'")
        check("reject_checksum", event("check", "schema_version"))
        admin(f"UPDATE studio.schema_version SET checksum='{ACCOUNT_CHECKSUM}'")
    else:
        check("legacy_unknown", admin("SELECT count(*) FROM studio.accounts WHERE created_at IS NULL "
              "AND last_active_at IS NULL AND cancelled_at IS NULL") == "1")
    with h.db("studio_auth") as db:
        for column in ("login_name", "role", "enabled", "user_id", "created_at"):
            try:
                db.execute(f"UPDATE studio.accounts SET {column}={column} WHERE false")
            except h.psycopg.errors.InsufficientPrivilege:
                check("fixed_"+column, True)
            else:
                check("fixed_"+column, False)
    idle = IdleMaintenance(config, connect, lambda *_: Protection(False, False, False, False))
    if state == "NORMAL":
        check("skip_legacy", idle.run() == 0)
        check("real_activity", Accounts(config, connect).login("legacy", pw).actor.user_id == uid
              and admin("SELECT count(*) FROM studio.accounts WHERE last_active_at IS NOT NULL "
                        "AND created_at IS NULL") == "1")
    else:
        admin("UPDATE studio.accounts SET last_active_at=clock_timestamp()-interval '961 hours'")
        try:
            idle.run()
        except Incompatible as ex:
            check("closed", str(ex) == "closed" and
                  admin("SELECT count(*) FROM studio.accounts WHERE cancelled_at IS NOT NULL") == "0")
        else:
            check("closed", False)
