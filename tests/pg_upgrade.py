"""Real DEV-02 migration probes. Only called by the isolated owner harness."""

from barlink_studio.schema import BASE, CHECKSUM


def upgrade(mode, admin, launch, old_launch, reader, create_auth, verify, auth_db, reader_db):
    def tables():
        return admin("SELECT string_agg(tablename, ',' ORDER BY tablename) FROM pg_tables "
                     "WHERE schemaname='studio'")

    def runtime():
        return admin("SELECT mode || ':' || revision FROM studio.runtime")

    def event(case, command, expected, **kw):
        row = launch(command, expected, **kw)
        verify(case, row["error_code"] == expected and row["base_ok"] == (expected == "ok")
               and row["alive"] and row["business"] == "disabled"
               and not any(row[k] for k in ("accepting", "listening", "dispatch", "media_enabled"))
               and row["media"] == "unconfigured" and ((row["mode"], row["revision"]) ==
                   ((state, rev) if expected == "ok" else (None, None))))
        return row

    reader(create=True)
    verify("pg16_empty", not tables() and admin("SHOW server_version_num").startswith("16"))
    state, rev = ("STOP", 1) if mode == "empty" else (mode, 7)
    if mode != "empty":
        old = old_launch("migrate", "ok")
        verify("old_stop", (old["mode"], old["revision"], old["base_ok"]) == ("STOP", 1, True))
        verify("only_two_tables", admin(
            "SELECT string_agg(tablename, ',' ORDER BY tablename) FROM pg_tables "
            "WHERE schemaname='studio'") == "runtime,schema_version")
        verify("base_match", admin("SELECT checksum FROM studio.schema_version WHERE version=1") == BASE)
        admin(f"UPDATE studio.runtime SET mode='{mode}',revision=7")
        if mode == "STOP":
            admin("UPDATE studio.schema_version SET checksum='altered'")
            event("old_checksum_rejected", "migrate", "schema_version")
            admin(f"UPDATE studio.schema_version SET checksum='{BASE}'")
    event("no_lazy_ddl", "start", "migration_required")
    proof = event("upgrade_rollback", "migrate", "migration_failed")
    verify("rollback_exact", proof["sqlstate"] == "42704" and (
        (not tables()) if mode == "empty" else (
            tables() == "runtime,schema_version" and runtime() == f"{mode}:7" and
            admin("SELECT checksum FROM studio.schema_version WHERE version=1") == BASE and
            admin("SELECT count(*) FROM information_schema.columns WHERE table_schema='studio'"
                  " AND column_name='base_checksum'") == "0")))
    create_auth()
    event("upgrade_commit", "migrate", "ok")
    verify("exact_six", tables() == "accounts,audit,login_limits,runtime,schema_version,sessions")
    verify("checksum_pair", admin("SELECT checksum FROM studio.schema_version WHERE version=2 AND "
                                 f"base_checksum='{BASE}'") == CHECKSUM)
    event("idempotent", "migrate", "ok")
    event("read_only_check", "check", "ok")
    event("foreground_stop", "start", "ok")
    event("foreground_eof", "start", "ok", eof=True)
    verify("preserved", runtime() == f"{state}:{rev}" and admin(
        "SELECT count(*) FROM studio.accounts") == "0")
    if mode == "empty":
        admin("UPDATE studio.schema_version SET version=99")
        for cmd in ("start", "check", "migrate"):
            event("future_" + cmd, cmd, "schema_version")
        verify("future_unchanged", admin("SELECT version FROM studio.schema_version") == "99")
        admin("UPDATE studio.schema_version SET version=2,checksum='altered'")
        event("wrong_hash_check", "check", "schema_version")
        event("wrong_hash_migrate", "migrate", "schema_version")
        admin(f"UPDATE studio.schema_version SET checksum='{CHECKSUM}',base_checksum='broken'")
        event("wrong_base", "migrate", "schema_version")
        admin(f"UPDATE studio.schema_version SET base_checksum='{BASE}'")
        event("bad_auth", "check", "database_unavailable", wrong=True)
        event("bad_control", "start", "ok", bad_control=True)
        event("recover", "check", "ok")
    if mode in ("empty", "NORMAL"):
        with auth_db() as db:
            verify("auth_role_limits", db.execute("""SELECT NOT rolsuper AND NOT rolcreatedb
                AND NOT rolcreaterole AND NOT rolbypassrls AND NOT pg_has_role('studio_migrate','MEMBER')
                AND NOT pg_has_role('studio_reader','MEMBER') FROM pg_roles WHERE rolname=current_user
            """).fetchone() == (True,))
        for factory, key, sql in (
            (auth_db, "mode", "UPDATE studio.runtime SET mode='NORMAL'"),
            (auth_db, "ddl", "CREATE TABLE studio.forbidden(n int)"),
            (auth_db, "grant_role", "UPDATE studio.accounts SET role='admin'"),
            (auth_db, "owner", "UPDATE studio.accounts SET user_id=gen_random_uuid()"),
            (auth_db, "enable", "UPDATE studio.accounts SET enabled=true"),
            (auth_db, "audit", "SELECT * FROM studio.audit"),
            (auth_db, "audit_delete", "DELETE FROM studio.audit"),
            (auth_db, "history", "DELETE FROM studio.accounts"),
            (auth_db, "extend", "UPDATE studio.sessions SET expires_at=now()"),
            (auth_db, "schema", "UPDATE studio.schema_version SET version=1"),
            (reader_db, "read_users", "SELECT * FROM studio.accounts"),
            (reader_db, "read_sessions", "SELECT * FROM studio.sessions"),
            (reader_db, "read_limits", "SELECT * FROM studio.login_limits"),
            (reader_db, "read_audit", "SELECT * FROM studio.audit"),
        ):
            with factory() as db:
                try:
                    db.execute(sql)
                except Exception as exc:
                    verify("deny_" + key, getattr(exc, "sqlstate", None) == "42501")
                else:
                    verify("deny_" + key, False)
