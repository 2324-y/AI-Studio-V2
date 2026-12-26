"""Real PG16 checks. Called only by the owning, isolated DEV-01 harness.

admin is fixture-only, scoped to the newly created database. Never run on a
shared system. The application has no admin or mode mutation command.
"""


def exercise(admin, launch, reader_denials, record):
    def verify(case, ok):
        record(case, bool(ok))
        if not ok:
            raise AssertionError(case)

    def state():
        return admin("SELECT mode || ':' || revision FROM studio.runtime")

    def count():
        return admin("SELECT count(*) FROM pg_namespace WHERE nspname='studio'")

    def observed(case, command, expected, *, mode=None, revision=None, **kw):
        event = launch(command, expected, **kw)
        if case == "last_grant_denied":
            verify("migration_failure_classified", event["database"] == "operation_failed"
                   and event["sqlstate"] == "42704")
        if case == "bad_login_redacted":
            verify("connection_failure_classified", event["database"] == "connection_failed")
        verify(case, event["error_code"] == expected and event["mode"] == mode
               and event["revision"] == revision
               and event["base_ok"] == (expected == "ok")
               and event["media"] == "unconfigured" and event["alive"]
               and event["resources"] == "unassessed" and event["business"] == "disabled"
               and not any(event[k] for k in ("accepting", "dispatch", "media_enabled", "listening")))

    verify("pg16", admin("SHOW server_version_num").startswith("16"))
    verify("empty_before", count() == "0")
    # studio_reader does not yet exist. GRANT fails after transactional DDL + insert.
    observed("last_grant_denied", "migrate", "migration_failed")
    verify("ddl_rollback", count() == "0" and admin(
        "SELECT count(*) FROM pg_roles WHERE rolname='studio_reader'") == "0")
    reader_denials(create=True)
    observed("ordinary_check_no_ddl", "check", "migration_required")
    observed("ordinary_start_no_ddl", "start", "migration_required")
    verify("no_lazy_init", count() == "0")
    observed("first_commit_stop", "migrate", "ok", mode="STOP", revision=1)
    verify("only_two_tables", admin(
        "SELECT string_agg(tablename, ',' ORDER BY tablename) FROM pg_tables "
        "WHERE schemaname='studio'") == "runtime,schema_version")
    verify("initial_rows", state() == "STOP:1" and admin(
        "SELECT count(*) FROM studio.schema_version WHERE version=1") == "1")
    old = admin("SELECT checksum FROM studio.schema_version")
    observed("repeat_migration", "migrate", "ok", mode="STOP", revision=1)
    verify("repeat_no_overwrite", state() == "STOP:1" and
           admin("SELECT checksum FROM studio.schema_version") == old)
    verify("runtime_least_privilege", reader_denials(create=False))
    observed("bad_login_redacted", "check", "database_unavailable", wrong=True)
    observed("normal_check_no_media", "check", "ok", mode="STOP", revision=1)
    for revision, mode in enumerate(("DRAINING", "MAINTENANCE", "STOP", "NORMAL"), 2):
        # Only the external fixture prepares snapshots. No operations CLI in DEV-01.
        admin(f"UPDATE studio.runtime SET mode='{mode}', revision=revision+1 "
              f"WHERE revision={revision-1}")
        observed("start_" + mode, "start", "ok", mode=mode, revision=revision)
        observed("restart_" + mode, "start", "ok", mode=mode, revision=revision, eof=True)
        observed("migrate_" + mode, "migrate", "ok", mode=mode, revision=revision)
        verify("preserve_" + mode, state() == f"{mode}:{revision}")
    admin("UPDATE studio.runtime SET mode='STOP', revision=revision+1")
    observed("unknown_control", "start", "ok", mode="STOP", revision=6, bad_control=True)
    admin("UPDATE studio.schema_version SET version=99")
    for cmd in ("check", "migrate", "start"):
        observed("future_schema_" + cmd, cmd, "schema_version")
    verify("future_version_retained", admin("SELECT version FROM studio.schema_version") == "99")
    admin("UPDATE studio.schema_version SET version=1, checksum='altered'")
    observed("bad_checksum", "check", "schema_version")
    admin(f"UPDATE studio.schema_version SET checksum='{old}'")
    admin("ALTER TABLE studio.runtime DROP CONSTRAINT runtime_mode_check; "
          "UPDATE studio.runtime SET mode='INVALID'")
    observed("unknown_mode", "start", "unknown_mode")
    observed("no_repair_unknown", "migrate", "unknown_mode")
    verify("no_normal_fallback", state() == "INVALID:6")
    admin("DELETE FROM studio.runtime")
    observed("missing_mode", "check", "missing_mode")
    observed("no_reinit", "migrate", "missing_mode")
    verify("no_new_row", admin("SELECT count(*) FROM studio.runtime") == "0")
    verify("connections_closed", admin(
        "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() "
        "AND usename IN ('studio_reader','studio_migrate')") == "0")
