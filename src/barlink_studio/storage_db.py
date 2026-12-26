"""Core storage migration. v1 and v2 remain executable at their original checksums."""

import hashlib
import os
from contextlib import contextmanager, nullcontext

from .queue_schema import CHECKSUM as FIFTH, DDL as QUEUE_DDL, TABLES as EXTRA
from .contracts import RunMode, RuntimeState
from .infrastructure import DatabaseConfig, Incompatible
from .schema import BASE, CHECKSUM as SECOND, TABLES as OLD, database_state as bootstrap

TABLES = tuple(sorted((*OLD, "volumes", "drafts", "uploads", "objects", "snapshots", "input_refs")))
DDL = (
    """CREATE TABLE studio.volumes(
        volume_id uuid PRIMARY KEY, filesystem text NOT NULL UNIQUE, device text NOT NULL,
        binding text NOT NULL UNIQUE, purpose text NOT NULL CHECK(purpose IN ('test','media')),
        enabled boolean NOT NULL DEFAULT true)""",
    """CREATE TABLE studio.drafts(
        id uuid PRIMARY KEY, owner_id uuid NOT NULL REFERENCES studio.accounts,
        revision bigint NOT NULL DEFAULT 1, state text NOT NULL DEFAULT 'OPEN'
          CHECK(state IN ('OPEN','ACCEPTED','DELETING','DELETED')),
        activity timestamptz NOT NULL DEFAULT clock_timestamp(), title text NOT NULL DEFAULT '',
        plan jsonb NOT NULL DEFAULT '{}', UNIQUE(id,owner_id))""",
    """CREATE TABLE studio.uploads(
        id uuid PRIMARY KEY, owner_id uuid NOT NULL, draft_id uuid NOT NULL,
        FOREIGN KEY(draft_id,owner_id) REFERENCES studio.drafts(id,owner_id),
        volume_id uuid NOT NULL REFERENCES studio.volumes,
        request_id uuid NOT NULL, UNIQUE(owner_id,request_id),
        asset_id uuid NOT NULL, replaces uuid REFERENCES studio.uploads,
        role text NOT NULL CHECK(role IN ('VISUAL','NARRATION','REFERENCE','BGM','SFX')),
        suffix text NOT NULL, total bigint NOT NULL CHECK(total>0),
        expected text NOT NULL CHECK(expected ~ '^[a-f0-9]{64}$'),
        block_size integer NOT NULL CHECK(block_size>0),
        confirmed bigint NOT NULL DEFAULT 0 CHECK(confirmed BETWEEN 0 AND total),
        reserved bigint NOT NULL CHECK(reserved>=0),
        state text NOT NULL DEFAULT 'RECEIVING' CHECK(state IN
          ('RECEIVING','PREPARED','VALID','INVALID','CANCELLED','RETIRED')),
        samples bigint, rate integer, created timestamptz NOT NULL DEFAULT clock_timestamp(),
        UNIQUE(draft_id,asset_id,id))""",
    """CREATE UNIQUE INDEX current_asset ON studio.uploads(draft_id,asset_id) WHERE state='VALID'""",
    "CREATE INDEX reservations ON studio.uploads(volume_id) WHERE reserved>0",
    """CREATE TABLE studio.objects(
        key uuid PRIMARY KEY, upload_id uuid NOT NULL REFERENCES studio.uploads,
        position bigint NOT NULL CHECK(position>=-1), bytes bigint NOT NULL CHECK(bytes>0),
        checksum text NOT NULL, state text NOT NULL CHECK(state IN
          ('WRITING','VALID','INVALID','DELETING','DELETED')),
        lease_until timestamptz NOT NULL, file_id text, ticket uuid,
        exited boolean NOT NULL DEFAULT false, recorded timestamptz NOT NULL DEFAULT clock_timestamp())""",
    """CREATE UNIQUE INDEX single_writer ON studio.objects(upload_id) WHERE state='WRITING'""",
    """CREATE UNIQUE INDEX valid_piece ON studio.objects(upload_id,position) WHERE state='VALID'""",
    """CREATE TABLE studio.snapshots(
        draft_id uuid PRIMARY KEY, owner_id uuid NOT NULL, revision bigint NOT NULL,
        payload bytea NOT NULL, checksum text NOT NULL,
        FOREIGN KEY(draft_id,owner_id) REFERENCES studio.drafts(id,owner_id))""",
    """CREATE TABLE studio.input_refs(
        draft_id uuid NOT NULL REFERENCES studio.snapshots, asset_id uuid NOT NULL,
        version uuid NOT NULL, PRIMARY KEY(draft_id,asset_id),
        FOREIGN KEY(draft_id,asset_id,version) REFERENCES studio.uploads(draft_id,asset_id,id))""",
    """CREATE FUNCTION studio.lock_mode() RETURNS TABLE(mode text,revision bigint)
        LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS
        'SELECT r.mode,r.revision FROM studio.runtime r WHERE singleton FOR SHARE'""",
    "REVOKE ALL ON FUNCTION studio.lock_mode() FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION studio.lock_mode() TO studio_auth",
    "GRANT SELECT ON studio.volumes TO studio_auth",
    "GRANT SELECT,INSERT ON studio.drafts,studio.uploads,studio.objects,"
    "studio.snapshots,studio.input_refs TO studio_auth",
    "GRANT UPDATE(revision,state,activity,title,plan) ON studio.drafts TO studio_auth",
    "GRANT UPDATE(confirmed,reserved,state,samples,rate) ON studio.uploads TO studio_auth",
    "GRANT UPDATE(state,file_id,ticket,exited) ON studio.objects TO studio_auth",
    "ALTER TABLE studio.schema_version ADD COLUMN second_checksum text",
    "UPDATE studio.schema_version SET second_checksum=checksum",
    "ALTER TABLE studio.schema_version ALTER COLUMN second_checksum SET NOT NULL",
    "UPDATE studio.schema_version SET version=3, checksum=%s",
)
CHECKSUM = hashlib.sha256("\n".join(DDL).encode()).hexdigest()


# Account lifecycle, v4. No guessed backfill for legacy accounts.
ACCOUNT_DDL = (
    """ALTER TABLE studio.accounts
        ADD COLUMN created_at timestamptz, ADD COLUMN last_active_at timestamptz,
        ADD COLUMN cancelled_at timestamptz, ADD COLUMN cancellation_reason text""",
    """ALTER TABLE studio.accounts
        ALTER COLUMN created_at SET DEFAULT statement_timestamp(),
        ALTER COLUMN last_active_at SET DEFAULT statement_timestamp(),
        ADD CONSTRAINT idle_tombstone CHECK (
            (cancelled_at IS NULL AND cancellation_reason IS NULL) OR
            (cancelled_at IS NOT NULL AND cancellation_reason IS NOT NULL
             AND cancellation_reason='inactive_40_days' AND role='user' AND password_hash=''))""",
    """ALTER TABLE studio.audit DROP CONSTRAINT audit_event_check,
        ADD COLUMN actor_id uuid REFERENCES studio.accounts,
        ADD CHECK(event IN ('register','login','failed','logout','rename','change_password',
                            'admin_reset','idle_cancel')),
        ADD CHECK((event='admin_reset')=(actor_id IS NOT NULL))""",
    "GRANT INSERT(actor_id) ON studio.audit TO studio_auth",
    "GRANT UPDATE(last_active_at,cancelled_at,cancellation_reason) ON studio.accounts TO studio_auth",
    "ALTER TABLE studio.schema_version ADD COLUMN third_checksum text",
    "UPDATE studio.schema_version SET third_checksum=checksum",
    "ALTER TABLE studio.schema_version ALTER COLUMN third_checksum SET NOT NULL",
    "UPDATE studio.schema_version SET version=4,checksum=%s",
)
ACCOUNT_CHECKSUM = hashlib.sha256("\n".join(ACCOUNT_DDL).encode()).hexdigest()


@contextmanager
def _open(config, connect, role):
    if type(config) is not DatabaseConfig or any(k.upper().startswith("PG") for k in os.environ):
        raise Incompatible("invalid_config")
    try:
        conn = connect(host="127.0.0.1", hostaddr="127.0.0.1", port=config.port,
                       dbname=config.instance, user=role, password=config.password,
                       connect_timeout=3, sslmode="disable", gssencmode="disable", autocommit=False,
                       options="-csearch_path=pg_catalog -cstatement_timeout=5000 -clock_timeout=2000",
                       application_name="barlink-core")
    except ImportError:
        raise
    except Exception:
        raise ConnectionError("database unavailable") from None
    with conn as db:
        if db.autocommit:
            raise Incompatible("transaction_required")
        if role == "studio_reader":
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        else:
            db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        if db.execute("""SELECT current_database(), current_user, current_setting('cluster_name'),
                current_setting('server_version_num')::int/10000, pg_is_in_recovery(),
                current_setting('is_superuser')""").fetchone() != (
                config.instance, role, config.instance, 16, False, "off"):
            raise Incompatible("target_mismatch")
        yield db


MUSIC_DDL = (
    """CREATE TABLE studio.music_beds(
        attempt uuid PRIMARY KEY REFERENCES studio.attempts(id),
        task uuid NOT NULL REFERENCES studio.stages(id),
        generation bigint NOT NULL CHECK(generation>0), UNIQUE(task,generation),
        logic text NOT NULL, spec jsonb NOT NULL, volume_hash text NOT NULL,
        reserved bigint NOT NULL CHECK(reserved>=0),
        state text NOT NULL CHECK(state IN ('WRITING','STARTED','VALID','INVALID','DELETING')),
        file_id text, evidence jsonb, consumers uuid[] NOT NULL DEFAULT '{}',
        eligible_at timestamptz,
        CHECK(state<>'VALID' OR (file_id IS NOT NULL AND evidence IS NOT NULL)),
        CHECK(state='VALID' OR cardinality(consumers)=0))""",
    "CREATE UNIQUE INDEX music_current ON studio.music_beds(task) WHERE state<>'INVALID'",
    "GRANT SELECT,INSERT,UPDATE(state,file_id,evidence,consumers,eligible_at,reserved) "
    "ON studio.music_beds TO studio_auth",
    "ALTER TABLE studio.schema_version ADD COLUMN fifth_checksum text",
    "UPDATE studio.schema_version SET fifth_checksum=checksum",
    "ALTER TABLE studio.schema_version ALTER COLUMN fifth_checksum SET NOT NULL",
    "UPDATE studio.schema_version SET version=6,checksum=%s",
)
SIXTH = hashlib.sha256("\n".join(MUSIC_DDL).encode()).hexdigest()


CANDIDATE_DDL = (
    """CREATE TABLE studio.candidates(
        id uuid PRIMARY KEY, owner_id uuid NOT NULL, batch_id uuid NOT NULL, ordinal integer NOT NULL,
        target uuid NOT NULL UNIQUE REFERENCES studio.targets(plan_id),
        FOREIGN KEY(batch_id,ordinal) REFERENCES studio.targets,
        task uuid NOT NULL REFERENCES studio.stages, attempt uuid NOT NULL UNIQUE REFERENCES studio.attempts,
        generation bigint NOT NULL CHECK(generation>0), UNIQUE(task,generation),
        volume_id uuid NOT NULL REFERENCES studio.volumes, binding jsonb NOT NULL,
        state text NOT NULL DEFAULT 'WRITING' CHECK(state IN ('WRITING','VALID','INVALID')),
        started timestamptz NOT NULL DEFAULT clock_timestamp(), reserved bigint NOT NULL CHECK(reserved>=0),
        entity jsonb, generated timestamptz, expiry timestamptz,
        proof jsonb, receipt uuid UNIQUE, CHECK((generated IS NULL)=(expiry IS NULL)),
        CHECK(expiry IS NULL OR expiry=generated+interval '72 hours'),
        CHECK((proof IS NULL)=(receipt IS NULL)),
        CHECK(state<>'VALID' OR (entity IS NOT NULL AND expiry IS NOT NULL AND receipt IS NOT NULL)))""",
    "GRANT SELECT,INSERT,UPDATE(state,reserved,entity,generated,expiry,proof,receipt) "
    "ON studio.candidates TO studio_auth",
    "ALTER TABLE studio.schema_version ADD COLUMN sixth_checksum text",
    "UPDATE studio.schema_version SET sixth_checksum=checksum",
    "ALTER TABLE studio.schema_version ALTER COLUMN sixth_checksum SET NOT NULL",
    "UPDATE studio.schema_version SET version=7,checksum=%s",
)
SEVENTH = hashlib.sha256("\n".join(CANDIDATE_DDL).encode()).hexdigest()


# v8 is append-only. The delivery root is provisioned before admission by trusted setup.
DELIVERY_DDL = (
    """CREATE TABLE studio.delivery_root(
        singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
        run uuid NOT NULL UNIQUE, database_name text NOT NULL, volume uuid NOT NULL REFERENCES studio.volumes,
        binding text NOT NULL, opened timestamptz NOT NULL DEFAULT clock_timestamp())""",
    """CREATE TABLE studio.publications(
        id uuid PRIMARY KEY REFERENCES studio.candidates, run uuid NOT NULL REFERENCES studio.delivery_root(run),
        request uuid NOT NULL UNIQUE, fingerprint text NOT NULL,
        owner_id uuid NOT NULL REFERENCES studio.accounts, target uuid NOT NULL UNIQUE REFERENCES studio.targets(plan_id),
        generation bigint NOT NULL, entity jsonb NOT NULL, generated timestamptz NOT NULL,
        expiry timestamptz NOT NULL CHECK(expiry=generated+interval '72 hours'),
        published timestamptz NOT NULL CHECK(published>=generated AND published<expiry),
        delivered uuid UNIQUE)""",
    """CREATE TABLE studio.transfers(
        id uuid PRIMARY KEY, film uuid NOT NULL REFERENCES studio.publications, session_hash text NOT NULL,
        epoch uuid NOT NULL, state text NOT NULL CHECK(state IN
          ('INTENT','VOID','ACTIVE','ABORTED','UNCERTAIN','SENT','SETTLED')),
        created timestamptz NOT NULL, started timestamptz, until_at timestamptz,
        sent bigint NOT NULL DEFAULT 0 CHECK(sent>=0), ended timestamptz, settled timestamptz)""",
    """CREATE UNIQUE INDEX film_exclusive ON studio.transfers(film)
        WHERE state IN ('ACTIVE','UNCERTAIN','SENT','SETTLED')""",
    "ALTER TABLE studio.publications ADD FOREIGN KEY(delivered) REFERENCES studio.transfers(id)",
    """CREATE TABLE studio.disposals(
        id uuid PRIMARY KEY, run uuid NOT NULL REFERENCES studio.delivery_root(run),
        kind text NOT NULL CHECK(kind IN ('film','single','shared','source','invalid','draft')),
        entity jsonb NOT NULL, generation bigint NOT NULL, origin uuid, terminal timestamptz NOT NULL,
        deadline timestamptz, hold_until timestamptz, blockers text[] NOT NULL,
        state text NOT NULL CHECK(state IN ('QUEUED','DELETING','RETRY','DELETED')),
        lease uuid UNIQUE, worker uuid, epoch uuid, until_at timestamptz,
        armed timestamptz, completed timestamptz, fault text, late_seconds integer,
        accounted bigint NOT NULL DEFAULT 0)""",
    """CREATE TABLE studio.delivery_events(
        seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, event_id uuid UNIQUE NOT NULL DEFAULT gen_random_uuid(),
        run uuid NOT NULL REFERENCES studio.delivery_root(run), object_id uuid NOT NULL, operation uuid,
        event text NOT NULL, observed timestamptz NOT NULL, facts jsonb NOT NULL)""",
    "GRANT SELECT,INSERT ON studio.delivery_events TO studio_auth",
    "GRANT SELECT ON studio.delivery_root TO studio_auth",
    "GRANT SELECT,INSERT,UPDATE(delivered) ON studio.publications TO studio_auth",
    "GRANT SELECT,INSERT,UPDATE(state,started,until_at,sent,ended,settled) ON studio.transfers TO studio_auth",
    """GRANT SELECT,INSERT,UPDATE(state,lease,worker,epoch,until_at,armed,completed,fault,
        late_seconds,accounted,blockers,hold_until) ON studio.disposals TO studio_auth""",
    "ALTER TABLE studio.schema_version ADD COLUMN seventh_checksum text",
    "UPDATE studio.schema_version SET seventh_checksum=checksum",
    "ALTER TABLE studio.schema_version ALTER COLUMN seventh_checksum SET NOT NULL",
    "UPDATE studio.schema_version SET version=8,checksum=%s",
)
EIGHTH = hashlib.sha256("\n".join(DELIVERY_DDL).encode()).hexdigest()
DELIVERY_TABLES = ("music_beds", "candidates", "delivery_root", "publications", "transfers",
                   "disposals", "delivery_events")


DESK_TABLES = ("feedback", "bulletins", "message_reads")
DESK_DDL = (
    """CREATE TABLE studio.feedback(
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(), author uuid NOT NULL REFERENCES studio.accounts,
        request uuid NOT NULL, UNIQUE(author,request), created timestamptz NOT NULL DEFAULT statement_timestamp(),
        categories text[] NOT NULL CHECK(cardinality(categories)>0),
        body text NOT NULL CHECK(length(body) BETWEEN 1 AND 500),
        film uuid REFERENCES studio.publications, generation bigint,
        CHECK((film IS NULL)=(generation IS NULL)),
        reply text CHECK(length(reply) BETWEEN 1 AND 500), reply_request uuid UNIQUE,
        replied timestamptz, responder uuid REFERENCES studio.accounts,
        CHECK(num_nonnulls(reply,reply_request,replied,responder) IN (0,4)))""",
    """CREATE TABLE studio.bulletins(
        id uuid PRIMARY KEY, author uuid NOT NULL REFERENCES studio.accounts,
        title text NOT NULL CHECK(length(title) BETWEEN 1 AND 36),
        body text NOT NULL CHECK(length(body) BETWEEN 1 AND 500),
        created timestamptz NOT NULL DEFAULT statement_timestamp(), withdrawn timestamptz)""",
    """CREATE TABLE studio.message_reads(
        recipient uuid REFERENCES studio.accounts, message text NOT NULL,
        seen timestamptz NOT NULL DEFAULT statement_timestamp(), PRIMARY KEY(recipient,message))""",
    "GRANT SELECT, INSERT, UPDATE(reply,reply_request,replied,responder) ON studio.feedback TO studio_auth",
    "GRANT SELECT, INSERT, UPDATE(withdrawn) ON studio.bulletins TO studio_auth",
    "GRANT SELECT, INSERT ON studio.message_reads TO studio_auth",
    "ALTER TABLE studio.schema_version ADD COLUMN eighth_checksum text",
    "UPDATE studio.schema_version SET eighth_checksum=checksum",
    "ALTER TABLE studio.schema_version ALTER COLUMN eighth_checksum SET NOT NULL",
    "UPDATE studio.schema_version SET version=9,checksum=%s",
)
NINTH = hashlib.sha256("\n".join(DESK_DDL).encode()).hexdigest()


MOMENT_DDL = (
    """ALTER TABLE studio.feedback ADD COLUMN position_ms integer
        CHECK(position_ms IS NULL OR (film IS NOT NULL AND position_ms >= 0))""",
    "ALTER TABLE studio.schema_version ADD COLUMN ninth_checksum text",
    "UPDATE studio.schema_version SET ninth_checksum=checksum",
    "ALTER TABLE studio.schema_version ALTER COLUMN ninth_checksum SET NOT NULL",
    "UPDATE studio.schema_version SET version=10,checksum=%s",
)
TENTH = hashlib.sha256("\n".join(MOMENT_DDL).encode()).hexdigest()


def _layout(db):
    if not db.execute("SELECT to_regnamespace('studio') IS NOT NULL").fetchone()[0]:
        return 0
    version = db.execute("SELECT singleton,version,checksum FROM studio.schema_version").fetchall()
    tables = tuple(x[0] for x in db.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname='studio' ORDER BY tablename"))
    if tables == ("runtime", "schema_version") and version == [(True, 1, BASE)]:
        return 1
    if tables == OLD and version == [(True, 2, SECOND)] and db.execute(
            "SELECT base_checksum FROM studio.schema_version").fetchone() == (BASE,):
        return 2
    if tables == TABLES and version == [(True, 3, CHECKSUM)] and db.execute(
            "SELECT base_checksum,second_checksum FROM studio.schema_version").fetchone() == (BASE, SECOND):
        return 3
    if tables == TABLES and version == [(True, 4, ACCOUNT_CHECKSUM)] and db.execute(
            "SELECT base_checksum,second_checksum,third_checksum FROM studio.schema_version"
            ).fetchone() == (BASE, SECOND, CHECKSUM):
        return 4
    if tables == tuple(sorted(TABLES + EXTRA)) and version == [(True, 5, FIFTH)] and db.execute(
            "SELECT base_checksum,second_checksum,third_checksum,fourth_checksum FROM studio.schema_version"
            ).fetchone() == (BASE, SECOND, CHECKSUM, ACCOUNT_CHECKSUM):
        return 5
    if tables == tuple(sorted(TABLES + EXTRA + ("music_beds",))) and version == [(True, 6, SIXTH)] and db.execute(
            "SELECT base_checksum,second_checksum,third_checksum,fourth_checksum,fifth_checksum "
            "FROM studio.schema_version").fetchone() == (BASE, SECOND, CHECKSUM, ACCOUNT_CHECKSUM, FIFTH):
        return 6
    if tables == tuple(sorted(TABLES + EXTRA + ("music_beds", "candidates"))) and version == [(True, 7, SEVENTH)] and db.execute(
            "SELECT base_checksum,second_checksum,third_checksum,fourth_checksum,fifth_checksum,sixth_checksum "
            "FROM studio.schema_version").fetchone() == (BASE, SECOND, CHECKSUM, ACCOUNT_CHECKSUM, FIFTH, SIXTH):
        return 7
    if tables == tuple(sorted(TABLES + EXTRA + DELIVERY_TABLES)) and version == [(True, 8, EIGHTH)] and db.execute(
            "SELECT base_checksum,second_checksum,third_checksum,fourth_checksum,fifth_checksum,"
            "sixth_checksum,seventh_checksum FROM studio.schema_version").fetchone() == (
                BASE, SECOND, CHECKSUM, ACCOUNT_CHECKSUM, FIFTH, SIXTH, SEVENTH):
        return 8
    if tables == tuple(sorted(TABLES + EXTRA + DELIVERY_TABLES + DESK_TABLES)) and version == [(True, 9, NINTH)] and db.execute(
            "SELECT base_checksum,second_checksum,third_checksum,fourth_checksum,fifth_checksum,"
            "sixth_checksum,seventh_checksum,eighth_checksum FROM studio.schema_version").fetchone() == (
                BASE, SECOND, CHECKSUM, ACCOUNT_CHECKSUM, FIFTH, SIXTH, SEVENTH, EIGHTH):
        return 9
    if tables == tuple(sorted(TABLES + EXTRA + DELIVERY_TABLES + DESK_TABLES)) and version == [(True, 10, TENTH)] and db.execute(
            "SELECT base_checksum,second_checksum,third_checksum,fourth_checksum,fifth_checksum,"
            "sixth_checksum,seventh_checksum,eighth_checksum,ninth_checksum FROM studio.schema_version").fetchone() == (
                BASE, SECOND, CHECKSUM, ACCOUNT_CHECKSUM, FIFTH, SIXTH, SEVENTH, EIGHTH, NINTH):
        return 10
    raise Incompatible("schema_version")


def read_mode(db, *, lock=False):
    sql = ("SELECT * FROM studio.lock_mode()" if lock else
           "SELECT mode,revision FROM studio.runtime WHERE singleton")
    rows = db.execute(sql).fetchall()
    if len(rows) != 1:
        raise Incompatible("missing_mode")
    try:
        return RuntimeState(RunMode(rows[0][0]), rows[0][1])
    except ValueError:
        raise Incompatible("unknown_mode") from None


def database_state(config, connect, *, migrate=False):
    with _open(config, connect, "studio_migrate" if migrate else "studio_reader") as db:
        if migrate:
            db.execute("SELECT pg_advisory_xact_lock(164027, 1)")
            if _layout(db) < 3:
                bootstrap(config, lambda **_: nullcontext(db), migrate=True)
                for sql in DDL[:-1]:
                    db.execute(sql)
                db.execute(DDL[-1], (CHECKSUM,))
            if _layout(db) == 3:
                for sql in ACCOUNT_DDL[:-1]:
                    db.execute(sql)
                db.execute(ACCOUNT_DDL[-1], (ACCOUNT_CHECKSUM,))
            if _layout(db) == 4:
                for sql in QUEUE_DDL[:-1]:
                    db.execute(sql)
                db.execute(QUEUE_DDL[-1], (FIFTH,))
            if _layout(db) == 5:
                for sql in MUSIC_DDL[:-1]:
                    db.execute(sql)
                db.execute(MUSIC_DDL[-1], (SIXTH,))
            if _layout(db) == 6:
                for sql in CANDIDATE_DDL[:-1]:
                    db.execute(sql)
                db.execute(CANDIDATE_DDL[-1], (SEVENTH,))
            if _layout(db) == 7:
                for sql in DELIVERY_DDL[:-1]:
                    db.execute(sql)
                db.execute(DELIVERY_DDL[-1], (EIGHTH,))
            if _layout(db) == 8:
                for sql in DESK_DDL[:-1]:
                    db.execute(sql)
                db.execute(DESK_DDL[-1], (NINTH,))
            if _layout(db) == 9:
                for sql in MOMENT_DDL[:-1]:
                    db.execute(sql)
                db.execute(MOMENT_DDL[-1], (TENTH,))
        if _layout(db) != 10:
            raise Incompatible("migration_required")
        return read_mode(db)


@contextmanager
def queue_transaction(config, connect):
    with _open(config, connect, "studio_auth") as db:
        if _layout(db) != 10:
            raise Incompatible("migration_required")
        yield db, read_mode(db, lock=True)


@contextmanager
def auth_transaction(config, connect):
    with queue_transaction(config, connect) as (db, mode):
        if mode.mode is not RunMode.NORMAL:
            raise Incompatible("closed")
        yield db


# Two-int advisory namespace. 1 belongs to migrations and 2 to account capacity.
HOST_LOCK = (164027, 3)


@contextmanager
def host_lock(config, connect):
    """A dedicated session owns the lock. Commit before waiting for operator commands."""
    with _open(config, connect, "studio_auth") as db:
        if _layout(db) != 10:
            raise Incompatible("migration_required")
        pid, held = db.execute("SELECT pg_backend_pid(),pg_try_advisory_lock(%s,%s)",
                               HOST_LOCK).fetchone()
        if held is not True:
            raise Incompatible("host_busy")
        db.commit()
        # No explicit unlock. A disconnected or failed Core loses this session lock.
        yield pid
