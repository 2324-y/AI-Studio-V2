"""Append-only v5 queue migration, executed exclusively by the Core migrator."""

import hashlib


TABLES = ("attempts", "batches", "boot_log", "fifo", "queue_events", "queue_runtime",
          "stages", "targets", "worker_receipts")
DDL = (
    """CREATE TABLE studio.fifo(singleton boolean PRIMARY KEY CHECK(singleton),
        last_number bigint NOT NULL CHECK(last_number>=0))""",
    "INSERT INTO studio.fifo VALUES(true,0)",
    """CREATE TABLE studio.queue_runtime(singleton boolean PRIMARY KEY CHECK(singleton),
        boot text, started timestamptz, epoch uuid, ready boolean NOT NULL DEFAULT false,
        panel_revision bigint NOT NULL DEFAULT 0)""",
    "INSERT INTO studio.queue_runtime(singleton) VALUES(true)",
    """CREATE TABLE studio.boot_log(boot text PRIMARY KEY, started timestamptz NOT NULL,
        recorded timestamptz NOT NULL DEFAULT clock_timestamp())""",
    """CREATE TABLE studio.batches(
        id uuid PRIMARY KEY, owner_id uuid NOT NULL, draft_id uuid NOT NULL UNIQUE REFERENCES studio.snapshots,
        FOREIGN KEY(draft_id,owner_id) REFERENCES studio.drafts(id,owner_id),
        request_id uuid NOT NULL, UNIQUE(owner_id,request_id), fingerprint text NOT NULL,
        number bigint NOT NULL UNIQUE CHECK(number>0), accepted timestamptz NOT NULL DEFAULT clock_timestamp(),
        quantity integer NOT NULL CHECK(quantity BETWEEN 1 AND 20),
        state text NOT NULL DEFAULT 'QUEUED' CHECK(state IN
          ('QUEUED','RUNNING','CANCELLING','VERIFY','COMPLETE','PARTIAL','FAILED','CANCELLED')),
        cancel_id uuid, UNIQUE(owner_id,cancel_id), closed timestamptz,
        CHECK((closed IS NOT NULL)=(state IN ('COMPLETE','PARTIAL','FAILED','CANCELLED'))))""",
    "CREATE UNIQUE INDEX owner_live ON studio.batches(owner_id) WHERE closed IS NULL",
    "CREATE INDEX queue_live ON studio.batches(number) WHERE closed IS NULL",
    """CREATE TABLE studio.targets(
        batch_id uuid REFERENCES studio.batches, ordinal integer CHECK(ordinal BETWEEN 1 AND 20),
        plan_id uuid NOT NULL UNIQUE, voice uuid NOT NULL REFERENCES studio.uploads,
        samples bigint NOT NULL CHECK(samples>0), rate integer NOT NULL CHECK(rate>0),
        allowed uuid[] NOT NULL CHECK(cardinality(allowed)>0), PRIMARY KEY(batch_id,ordinal),
        state text NOT NULL DEFAULT 'WAITING' CHECK(state IN
          ('WAITING','READY','VERIFIED','REVIEW','CANCELLED','BOOT_CANCELLED','FAILED','ISOLATED')),
        registration uuid, registered_version bigint, original_expiry timestamptz,
        review_reason text, boot_cancelled timestamptz, pending_boot text REFERENCES studio.boot_log,
        CHECK((state='BOOT_CANCELLED')=(boot_cancelled IS NOT NULL)))""",
    """CREATE TABLE studio.stages(
        id uuid PRIMARY KEY, batch_id uuid NOT NULL REFERENCES studio.batches,
        voice uuid NOT NULL REFERENCES studio.uploads, ordinal integer,
        role text NOT NULL CHECK(role IN ('analysis','music','render')),
        CHECK((role='render')=(ordinal IS NOT NULL)),
        FOREIGN KEY(batch_id,ordinal) REFERENCES studio.targets,
        UNIQUE NULLS NOT DISTINCT(batch_id,role,voice,ordinal),
        state text NOT NULL DEFAULT 'PENDING' CHECK(state IN
          ('PENDING','ACTIVE','RETRY','DONE','FAILED','REVOKED')),
        version bigint NOT NULL DEFAULT 0, progress integer NOT NULL DEFAULT 0 CHECK(progress BETWEEN 0 AND 100),
        retry_at timestamptz)""",
    """CREATE TABLE studio.attempts(
        id uuid PRIMARY KEY, task_id uuid NOT NULL REFERENCES studio.stages,
        version bigint NOT NULL CHECK(version>0), UNIQUE(task_id,version),
        instance uuid NOT NULL, slot integer NOT NULL CHECK(slot>0), lease uuid NOT NULL UNIQUE,
        until_at timestamptz NOT NULL, budget_end timestamptz NOT NULL, last_progress timestamptz NOT NULL,
        heartbeat timestamptz, state text NOT NULL CHECK(state IN ('ACTIVE','DONE','FAILED','REVOKED')),
        released boolean NOT NULL DEFAULT false, CHECK(NOT released OR state<>'ACTIVE'))""",
    "CREATE UNIQUE INDEX held_slot ON studio.attempts(slot) WHERE NOT released",
    "CREATE UNIQUE INDEX held_task ON studio.attempts(task_id) WHERE NOT released",
    "CREATE UNIQUE INDEX held_instance ON studio.attempts(instance) WHERE NOT released",
    """CREATE TABLE studio.worker_receipts(instance uuid, operation text, request_id uuid,
        role text NOT NULL, fingerprint text NOT NULL, response jsonb NOT NULL,
        PRIMARY KEY(instance,operation,request_id))""",
    """CREATE TABLE studio.queue_events(trace_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        recorded timestamptz NOT NULL DEFAULT clock_timestamp(), batch_id uuid NOT NULL REFERENCES studio.batches,
        task_id uuid REFERENCES studio.stages, attempt_id uuid REFERENCES studio.attempts,
        module_name text NOT NULL, error_code text, event text NOT NULL,
        ordinal integer, artifact_id uuid, execute_version bigint, original_expiry timestamptz)""",
    "GRANT SELECT ON studio.fifo,studio.queue_runtime TO studio_auth",
    "GRANT SELECT,INSERT ON studio.boot_log,studio.batches,studio.targets,studio.stages,"
    "studio.attempts,studio.worker_receipts,studio.queue_events TO studio_auth",
    "GRANT UPDATE(last_number) ON studio.fifo TO studio_auth",
    "GRANT UPDATE(boot,started,epoch,ready,panel_revision) ON studio.queue_runtime TO studio_auth",
    "GRANT UPDATE(state,cancel_id,closed) ON studio.batches TO studio_auth",
    "GRANT UPDATE(state,registration,registered_version,original_expiry,review_reason,"
    "boot_cancelled,pending_boot) ON studio.targets TO studio_auth",
    "GRANT UPDATE(state,version,progress,retry_at) ON studio.stages TO studio_auth",
    "GRANT UPDATE(until_at,last_progress,heartbeat,state,released) ON studio.attempts TO studio_auth",
    "ALTER TABLE studio.schema_version ADD COLUMN fourth_checksum text",
    "UPDATE studio.schema_version SET fourth_checksum=checksum",
    "ALTER TABLE studio.schema_version ALTER COLUMN fourth_checksum SET NOT NULL",
    "UPDATE studio.schema_version SET version=5,checksum=%s",
)
CHECKSUM = hashlib.sha256("\n".join(DDL).encode()).hexdigest()
