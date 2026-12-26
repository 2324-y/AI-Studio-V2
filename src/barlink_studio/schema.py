"""Core schema v2. Keep the original v1 migration byte-for-byte intact."""

import hashlib
import os
from contextlib import contextmanager, nullcontext

from .contracts import RunMode, RuntimeState
from .infrastructure import DatabaseConfig, Incompatible, database_state as bootstrap


BASE = "7cc7ac505a528de4e890958b219ccd9de060898b375ed1357eb5e054ec6cccb9"
TABLES = ("accounts", "audit", "login_limits", "runtime", "schema_version", "sessions")
DDL = (
    """CREATE TABLE studio.accounts (
        user_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        login_name text COLLATE "C" NOT NULL UNIQUE CHECK (login_name <> ''),
        display_name text NOT NULL CHECK (length(display_name) BETWEEN 1 AND 60),
        password_hash text NOT NULL,
        role text NOT NULL DEFAULT 'user' CHECK (role IN ('user','admin')),
        enabled boolean NOT NULL DEFAULT true,
        revision bigint NOT NULL DEFAULT 1 CHECK (revision > 0))""",
    """CREATE TABLE studio.sessions (
        token_hash text PRIMARY KEY CHECK (token_hash ~ '^[a-f0-9]{64}$'),
        user_id uuid NOT NULL REFERENCES studio.accounts,
        issued_at timestamptz NOT NULL DEFAULT statement_timestamp(),
        expires_at timestamptz NOT NULL DEFAULT statement_timestamp() + interval '12 hours',
        CHECK (expires_at > issued_at))""",
    "CREATE INDEX sessions_owner ON studio.sessions(user_id)",
    """CREATE TABLE studio.login_limits (
        bucket text PRIMARY KEY CHECK (bucket ~ '^[a-f0-9]{64}$'),
        failures integer NOT NULL CHECK (failures BETWEEN 1 AND 8),
        started_at timestamptz NOT NULL DEFAULT clock_timestamp())""",
    """CREATE TABLE studio.audit (
        at_time timestamptz NOT NULL DEFAULT clock_timestamp(),
        user_id uuid REFERENCES studio.accounts,
        event text NOT NULL CHECK (event IN
          ('register','login','failed','logout','rename','change_password')))""",
    "ALTER TABLE studio.schema_version ADD COLUMN base_checksum text",
    "UPDATE studio.schema_version SET base_checksum=checksum",
    "ALTER TABLE studio.schema_version ALTER COLUMN base_checksum SET NOT NULL",
    "GRANT USAGE ON SCHEMA studio TO studio_auth",
    "GRANT SELECT ON studio.schema_version,studio.runtime TO studio_auth",
    """GRANT SELECT, INSERT(login_name,display_name,password_hash),
        UPDATE(display_name,password_hash,revision) ON studio.accounts TO studio_auth""",
    "GRANT SELECT,INSERT(token_hash,user_id),DELETE ON studio.sessions TO studio_auth",
    "GRANT SELECT,INSERT,UPDATE,DELETE ON studio.login_limits TO studio_auth",
    "GRANT INSERT(user_id,event) ON studio.audit TO studio_auth",
    "UPDATE studio.schema_version SET version=2,checksum=%s",
)
CHECKSUM = hashlib.sha256("\n".join(DDL).encode()).hexdigest()


@contextmanager
def _transaction(config: DatabaseConfig, connect, role):
    if type(config) is not DatabaseConfig or any(k.upper().startswith("PG") for k in os.environ):
        raise Incompatible("invalid_config")
    try:
        connection = connect(
            host="127.0.0.1", hostaddr="127.0.0.1", port=config.port, dbname=config.instance,
            user=role, password=config.password, connect_timeout=3, sslmode="disable",
            gssencmode="disable", autocommit=False,
            options="-csearch_path=pg_catalog -cstatement_timeout=5000 -clock_timeout=2000",
            application_name="barlink-core",
        )
    except ImportError:
        raise
    except Exception:
        raise ConnectionError("database unavailable") from None
    with connection as db:
        if db.autocommit:
            raise Incompatible("transaction_required")
        if role == "studio_reader":
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        else:
            db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        identity = db.execute("""
            SELECT current_database(), current_user, current_setting('cluster_name'),
                   current_setting('server_version_num')::int / 10000, pg_is_in_recovery(),
                   current_setting('is_superuser')
        """).fetchone()
        if identity != (config.instance, role, config.instance, 16, False, "off"):
            raise Incompatible("target_mismatch")
        yield db


def _layout(db):
    if not db.execute("SELECT to_regnamespace('studio') IS NOT NULL").fetchone()[0]:
        return 0
    rows = db.execute("SELECT singleton,version,checksum FROM studio.schema_version").fetchall()
    tables = tuple(r[0] for r in db.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname='studio' ORDER BY tablename"))
    if rows == [(True, 1, BASE)] and tables == ("runtime", "schema_version"):
        return 1
    if (rows == [(True, 2, CHECKSUM)] and tables == TABLES and
            db.execute("SELECT base_checksum FROM studio.schema_version").fetchone() == (BASE,)):
        return 2
    raise Incompatible("schema_version")


def _current(db):
    if _layout(db) < 2:
        raise Incompatible("migration_required")
    rows = db.execute("SELECT singleton,mode,revision FROM studio.runtime").fetchall()
    if len(rows) != 1 or rows[0][0] is not True:
        raise Incompatible("missing_mode")
    try:
        return RuntimeState(RunMode(rows[0][1]), rows[0][2])
    except ValueError:
        raise Incompatible("unknown_mode") from None


def database_state(config: DatabaseConfig, connect, *, migrate: bool = False) -> RuntimeState:
    with _transaction(config, connect, "studio_migrate" if migrate else "studio_reader") as db:
        if migrate:
            db.execute("SELECT pg_advisory_xact_lock(164027, 1)")
            if _layout(db) < 2:
                # The outer context owns commit/rollback, including a fresh v1 bootstrap.
                bootstrap(config, lambda **_: nullcontext(db), migrate=True)
                for sql in DDL[:-1]:
                    db.execute(sql)
                db.execute(DDL[-1], (CHECKSUM,))
        return _current(db)


@contextmanager
def auth_transaction(config: DatabaseConfig, connect):
    with _transaction(config, connect, "studio_auth") as db:
        if _current(db).mode is not RunMode.NORMAL:
            raise Incompatible("closed")
        yield db
