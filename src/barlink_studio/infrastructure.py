"""External media settings and the local PostgreSQL adapter."""

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from .contracts import MediaStatus, RunMode, RuntimeState


def inspect_media(settings: Mapping[str, str]) -> MediaStatus:
    if not settings.get("media_volume_id", "").strip():
        return MediaStatus.UNCONFIGURED
    # A declared ID cannot prove the physical device or the mount identity.
    return MediaStatus.UNVERIFIED


# The connection factory belongs to the local Core launcher. Nothing connects at import.
@dataclass(frozen=True, slots=True)
class DatabaseConfig:
    instance: str
    port: int
    password: str = field(repr=False)

    def __post_init__(self):
        if (type(self.instance) is not str
                or re.fullmatch(r"bl01_[0-9a-f]{24}", self.instance) is None
                or type(self.port) is not int or not 1024 <= self.port <= 65535
                or type(self.password) is not str or not 24 <= len(self.password) <= 256
                or not self.password.isascii() or not self.password.isprintable()):
            raise ValueError("invalid database config")


class Incompatible(Exception):
    """Only internal error codes may cross the adapter boundary."""


_DDL = (
    "CREATE SCHEMA studio",
    """CREATE TABLE studio.schema_version (
        singleton boolean PRIMARY KEY CHECK (singleton),
        version integer NOT NULL CHECK (version > 0),
        checksum text NOT NULL)""",
    """CREATE TABLE studio.runtime (
        singleton boolean PRIMARY KEY CHECK (singleton),
        mode text NOT NULL CHECK (mode IN ('NORMAL','DRAINING','STOP','MAINTENANCE')),
        revision bigint NOT NULL CHECK (revision > 0))""",
    "INSERT INTO studio.runtime VALUES (true,'STOP',1)",
    "GRANT USAGE ON SCHEMA studio TO studio_reader",
    "GRANT SELECT ON studio.schema_version, studio.runtime TO studio_reader",
)
_CHECKSUM = hashlib.sha256("\n".join(_DDL).encode()).hexdigest()


def _inspect(db) -> RuntimeState:
    versions = db.execute("SELECT singleton, version, checksum FROM studio.schema_version").fetchall()
    if versions != [(True, 1, _CHECKSUM)]:
        raise Incompatible("schema_version")
    rows = db.execute("SELECT singleton, mode, revision FROM studio.runtime").fetchall()
    if len(rows) != 1 or rows[0][0] is not True:
        raise Incompatible("missing_mode")
    try:
        return RuntimeState(RunMode(rows[0][1]), rows[0][2])
    except ValueError:
        raise Incompatible("unknown_mode") from None


def database_state(config: DatabaseConfig, connect, *, migrate: bool = False) -> RuntimeState:
    """One bounded transaction per invocation. Only the explicit migration uses DDL."""
    role = "studio_migrate" if migrate else "studio_reader"
    try:
        connection = connect(
            host="127.0.0.1", hostaddr="127.0.0.1", port=config.port,
            dbname=config.instance, user=role, password=config.password,
            connect_timeout=3, sslmode="disable", gssencmode="disable",
            options="-csearch_path=pg_catalog -cstatement_timeout=5000 -clock_timeout=2000",
            application_name="barlink-core",
        )
    except ImportError:
        raise
    except Exception:
        raise ConnectionError("database unavailable") from None
    with connection as db:
        if not migrate:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        identity = db.execute("""
            SELECT current_database(), current_user, current_setting('cluster_name'),
                   current_setting('server_version_num')::int / 10000, pg_is_in_recovery(),
                   current_setting('is_superuser')
        """).fetchone()
        if identity != (config.instance, role, config.instance, 16, False, "off"):
            raise Incompatible("target_mismatch")
        if migrate:
            db.execute("SELECT pg_advisory_xact_lock(164027, 1)")
        present = db.execute("SELECT to_regnamespace('studio') IS NOT NULL").fetchone()[0]
        if not present:
            if not migrate:
                raise Incompatible("migration_required")
            if db.execute("""SELECT EXISTS (
                SELECT 1 FROM pg_namespace WHERE nspname NOT LIKE 'pg!_%' ESCAPE '!'
                  AND nspname NOT IN ('information_schema','public')
                UNION ALL SELECT 1 FROM pg_class WHERE relnamespace='public'::regnamespace
            )""").fetchone()[0]:
                raise Incompatible("foreign_schema")
            for sql in _DDL:
                db.execute(sql)
            db.execute("INSERT INTO studio.schema_version VALUES (true,1,%s)", (_CHECKSUM,))
        return _inspect(db)
