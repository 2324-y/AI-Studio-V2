"""Short transactions for one capacity pool per filesystem. No media I/O under locks."""

import re
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import UUID, uuid4

from .accounts import record_activity, session_owner
from .storage_db import auth_transaction
from .volume import Refused, require


@dataclass(frozen=True)
class Limits:
    file: int
    batch: int
    margin: int
    block: int
    seconds: int = 60
    visuals: int = 100

    def __post_init__(self):
        require(all(type(x) is int and 0 < x < 2**62 for x in vars(self).values())
                and self.block <= 8 * 1024**2 and self.file <= self.batch, "limits")


def one(db, sql, params):
    row = db.execute(sql, params).fetchone()
    require(row is not None, "denied")
    return row


def lock_draft(db, owner, draft):
    return one(db, """SELECT revision,title,plan,state,
            activity+interval '12 hours' > clock_timestamp() FROM studio.drafts
            WHERE owner_id=%s AND id=%s FOR UPDATE""", (owner, draft))


def touch(db, draft):
    owner, = one(db, """UPDATE studio.drafts SET activity=clock_timestamp(),revision=revision+1
                  WHERE id=%s RETURNING owner_id""", (draft,))
    record_activity(db, owner)


def pool(db, volume, limits, extra=0, *, kind="inputs", writing=False):
    require(type(limits) is Limits and volume is not None, "unconfigured")
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 31))", (volume.filesystem,))
    volume.bound(db)
    reserved = int(db.execute("""SELECT coalesce(sum(reserved),0) FROM studio.uploads
                              WHERE volume_id=%s""", (volume.volume_id,)).fetchone()[0])
    uploads = reserved
    reserved += int(db.execute("""SELECT coalesce(sum(reserved),0) FROM studio.candidates
                               WHERE volume_id=%s""", (volume.volume_id,)).fetchone()[0])
    require(volume.free() >= reserved + limits.margin + extra, "space")
    if extra or writing:
        require(type(extra) is int and extra >= 0 and kind in ("inputs", "films"), "space")
        gate = getattr(volume, "allocation_gate", None)
        if gate is None:
            require(reserved + extra <= 10 * 1024**3, "space")
        else:
            gate(db, dict(inputs=uploads, films=reserved-uploads), extra, kind)
    return reserved


def visual_conflict(db, owner, draft, checksum, size, replaces=None, *, opening=False):
    """Called with the owning draft locked. Pending declarations never certify a duplicate."""
    rows = db.execute("""SELECT id,state FROM studio.uploads WHERE draft_id=%s AND owner_id=%s
        AND role='VISUAL' AND expected=%s AND total=%s
        AND state IN ('VALID','RECEIVING','PREPARED')""", (draft, owner, checksum, size)).fetchall()
    if any(state == "VALID" and key != replaces for key, state in rows):
        return "duplicate_visual"
    if opening and any(state != "VALID" for _, state in rows):
        return "visual_pending"
    return None


class Capacity:
    def __init__(self, config, connect, volume=None, limits=None):
        self.transaction = lambda: auth_transaction(config, connect)
        self.volume, self.limits = volume, limits

    @contextmanager
    def locked(self, token, draft):
        with self.transaction() as db:
            owner = session_owner(db, token)
            if getattr(self.volume, "purpose", None) == "media":
                require(owner in self.volume.authority().owners, "ownership")
            row = lock_draft(db, owner, draft)
            require(row[3] == "OPEN" and row[4], "closed")
            session_owner(db, token)
            yield db, owner, row
            require(session_owner(db, token)==owner,"ownership")
            if getattr(self.volume,"purpose",None)=="media":
                require(owner in self.volume.authority().owners,"ownership")

    def reserve(self, token, draft, request, role, suffix, size, checksum, replaces=None):
        require(self.volume is not None and type(self.limits) is Limits, "unconfigured")
        require(type(request) is UUID and type(size) is int and 0 < size <= self.limits.file
                and type(checksum) is str and re.fullmatch("[0-9a-f]{64}", checksum)
                and (replaces is None or type(replaces) is UUID), "invalid")
        formats = {"VISUAL": ("mp4", "mov", "png", "jpg", "jpeg")}
        for name in ("NARRATION", "BGM", "SFX", "REFERENCE"):
            formats[name] = ("wav", "flac", "mp3")
        require(type(role) is str and suffix in formats.get(role, ()), "format")
        with self.locked(token, draft) as (db, owner, _):
            self.volume.bound(db)
            prior = db.execute("""SELECT id,draft_id,role,suffix,total,expected,replaces,volume_id
                FROM studio.uploads WHERE owner_id=%s AND request_id=%s""", (owner, request)).fetchone()
            if prior:
                require(prior[1:] == (draft, role, suffix, size, checksum, replaces,
                                      self.volume.volume_id), "conflict")
                return prior[0]
            if getattr(self.volume, "purpose", None) == "media":
                roster = getattr(self.volume, "restricted_inputs", None)
                if roster is not None:
                    require(type(roster) is dict and roster.get(checksum) == [role, size], "denied")
            asset, credit = uuid4(), 0
            if replaces:
                asset, credit = one(db, """SELECT asset_id,total FROM studio.uploads
                    WHERE draft_id=%s AND owner_id=%s AND id=%s AND role=%s AND state='VALID'
                    FOR UPDATE""", (draft, owner, replaces, role))
                require(not db.execute("""SELECT 1 FROM studio.uploads WHERE replaces=%s
                    AND state IN ('RECEIVING','PREPARED')""", (replaces,)).fetchone(), "busy")
            if role == "VISUAL":
                conflict = visual_conflict(db, owner, draft, checksum, size, replaces, opening=True)
                if conflict:
                    raise Refused(conflict)
            used, count = db.execute("""SELECT coalesce(sum(total),0),
                   count(*) FILTER (WHERE role=%s AND (replaces IS NULL OR state='VALID'))
                FROM studio.uploads WHERE draft_id=%s AND state IN ('VALID','RECEIVING','PREPARED')""",
                                     (role, draft)).fetchone()
            require(used - credit + size <= self.limits.batch, "batch_limit")
            if not replaces and role in ("VISUAL", "NARRATION"):
                require(count < (self.limits.visuals if role == "VISUAL" else 20), "count_limit")
            # Distinct chunk objects and one new assembled copy. Old files are already on disk.
            pool(db, self.volume, self.limits, 2 * size)
            if getattr(self.volume,"purpose",None)=="media":
                require(owner in self.volume.authority().owners,"ownership")
            key = uuid4()
            db.execute("""INSERT INTO studio.uploads(id,owner_id,draft_id,volume_id,request_id,
                asset_id,replaces,role,suffix,total,expected,block_size,reserved)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", (
                key, owner, draft, self.volume.volume_id, request, asset, replaces, role, suffix,
                size, checksum, self.limits.block, 2 * size))
            record_activity(db, owner)
            return key

    def cancel(self, token, draft, upload):
        with self.locked(token, draft) as (db, owner, _):
            state, = one(db, """SELECT state FROM studio.uploads WHERE draft_id=%s
                AND id=%s AND owner_id=%s AND volume_id=%s FOR UPDATE""",
                         (draft, upload, owner, self.volume.volume_id))
            if state in ("CANCELLED", "INVALID"):
                return
            require(state in ("RECEIVING", "PREPARED"), "closed")
            self.volume.bound(db)
            require(not db.execute("""SELECT 1 FROM studio.objects WHERE upload_id=%s
                    AND (NOT exited OR state IN ('WRITING','DELETING'))""", (upload,)).fetchone(), "busy")
            db.execute("UPDATE studio.uploads SET state='CANCELLED',reserved=0 WHERE id=%s", (upload,))
            record_activity(db, owner)
