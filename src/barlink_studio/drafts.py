"""Core draft operations. Data movement and verification happen outside SQL transactions."""

import hashlib
import re
from pathlib import Path
from dataclasses import dataclass
from uuid import UUID, uuid4

from .accounts import record_activity, session_owner
from .capacity import Capacity, one, pool, touch, visual_conflict
from .volume import Refused, hash_stream, require


@dataclass(frozen=True)
class Upload:
    asset: UUID
    state: str
    confirmed: int
    total: int
    block: int
    expected: str
    role: str
    suffix: str
    replaces: UUID | None

    def receipt(self, key):
        return dict(version=key, asset=self.asset, state=self.state, offset=self.confirmed,
                    total=self.total, block=self.block)


def _chunks(db, upload):
    return db.execute("""SELECT key,file_id,position,bytes,checksum FROM studio.objects
        WHERE upload_id=%s AND state='VALID' AND position>=0 ORDER BY position""",
                      (upload,)).fetchall()


def close_unopened(db,vol,key,owner,upload,position,count,checksum,epoch):
    """Call only after the exact writer exited or an independently witnessed fence."""
    vol.bound(db)
    if not vol.unopened(key,owner,upload,position,count,checksum,epoch):
        return False
    row = db.execute("""SELECT o.key FROM studio.objects o JOIN studio.uploads u ON o.upload_id=u.id
        JOIN studio.drafts d ON u.draft_id=d.id AND d.owner_id=u.owner_id
        WHERE o.key=%s AND u.id=%s AND u.owner_id=%s AND u.volume_id=%s AND o.position=%s
          AND o.bytes=%s AND o.checksum=%s AND u.state='RECEIVING' AND u.reserved>=o.bytes
          AND o.state='WRITING' AND o.file_id IS NULL AND o.ticket IS NULL AND NOT o.exited
          AND NOT EXISTS(SELECT FROM studio.snapshots WHERE draft_id=d.id)
        FOR UPDATE OF d,u,o""",(key,upload,owner,vol.volume_id,position,count,checksum)).fetchone()
    require(row==(key,), "conflict")
    require(vol.unopened(key,owner,upload,position,count,checksum,epoch), "conflict")
    # This is the same never-created tombstone as reclaim.reconcile_exit. Reservation,
    # confirmed bytes, 12h activity and all real objects are unchanged.
    require(db.execute("""UPDATE studio.objects SET state='DELETED',exited=true
        WHERE key=%s AND state='WRITING' AND NOT exited""",(key,)).rowcount==1, "conflict")
    return True


class Drafts(Capacity):
    def __init__(self, config, connect, volume, limits, probe):
        super().__init__(config, connect, volume, limits)
        self.probe = probe

    def create(self, token):
        with self.transaction() as db:
            owner = session_owner(db, token)
            if getattr(self.volume, "purpose", None) == "media":
                require(owner in self.volume.authority().owners, "ownership")
            draft = uuid4()
            db.execute("INSERT INTO studio.drafts(id,owner_id) VALUES (%s,%s)", (draft, owner))
            record_activity(db, owner)
            return draft

    def view(self, token, draft):
        with self.locked(token, draft) as (db, owner, row):
            items = db.execute("""SELECT asset_id,id,role,samples,rate FROM studio.uploads
                WHERE owner_id=%s AND draft_id=%s AND state='VALID' ORDER BY created,asset_id,id""",
                               (owner, draft)).fetchall()
            return dict(revision=row[0], title=row[1], plan=row[2], assets=[
                dict(asset=a, version=v, role=r, samples=s, rate=f) for a, v, r, s, f in items])

    def edit(self, token, draft, title):
        require(type(title) is str and 0 < len(title.strip()) <= 120 and "\0" not in title)
        with self.locked(token, draft) as (db, _, row):
            if title.strip() != row[1]:
                db.execute("UPDATE studio.drafts SET title=%s WHERE id=%s", (title.strip(), draft))
                touch(db, draft)

    def remove(self, token, draft, versions):
        require(versions and len(versions) == len(set(versions)))
        with self.locked(token, draft) as (db, owner, _):
            self.volume.bound(db)
            rows = db.execute("""SELECT id FROM studio.uploads WHERE draft_id=%s AND owner_id=%s
                AND state='VALID' AND id=ANY(%s::uuid[]) ORDER BY asset_id FOR UPDATE""",
                              (draft, owner, versions)).fetchall()
            require(len(rows) == len(versions), "denied")
            for version, in rows:
                self._retire(db, version)
            touch(db, draft)

    @staticmethod
    def _retire(db, version):
        require(not db.execute("SELECT 1 FROM studio.input_refs WHERE version=%s",
                               (version,)).fetchone(), "referenced")
        db.execute("UPDATE studio.uploads SET state='RETIRED' WHERE id=%s", (version,))

    def _upload(self, db, owner, draft, upload):
        self.volume.bound(db)
        return Upload(*one(db, """SELECT asset_id,state,confirmed,total,block_size,expected,
                   role,suffix,replaces FROM studio.uploads WHERE owner_id=%s AND draft_id=%s
                   AND id=%s AND volume_id=%s FOR UPDATE""",
                   (owner, draft, upload, self.volume.volume_id)))

    def progress(self, token, draft, upload):
        with self.locked(token, draft) as (db, owner, _):
            return self._upload(db, owner, draft, upload).receipt(upload)

    def _intent(self, db, upload, position, count, checksum, *, owner):
        def check():
            if self.volume.purpose == "media":
                require(owner in self.volume.authority().owners, "ownership")
        check()
        require(not db.execute("SELECT 1 FROM studio.objects WHERE upload_id=%s AND state='WRITING'",
                               (upload,)).fetchone(), "busy")
        pool(db, self.volume, self.limits, writing=True)
        key = uuid4()
        if self.volume.purpose == "media":
            check()
            self.volume.plan_write(key, owner, upload, position, count, checksum)
            check()
        db.execute("""INSERT INTO studio.objects(key,upload_id,position,bytes,checksum,state,lease_until)
            VALUES (%s,%s,%s,%s,%s,'WRITING',clock_timestamp()+interval '5 minutes')""",
                   (key, upload, position, count, checksum))
        check()
        return key

    def _write(self, token, owner, draft, upload, key, position, count, checksum, read):
        vol = self.volume
        if vol.purpose != "media":
            return vol.create(key, read, count, checksum)
        intent = dict(upload=str(upload),owner=str(owner),position=position)
        epoch = vol._writer_epoch
        def permission():
            with self.locked(token, draft) as (db, current, _):
                require(current == owner and vol._writer_epoch == epoch, "ownership")
                require(db.execute("""SELECT 1 FROM studio.objects WHERE key=%s AND upload_id=%s
                    AND state='WRITING' AND NOT exited AND ticket IS NULL AND file_id IS NULL
                    AND position=%s AND bytes=%s AND checksum=%s AND lease_until>clock_timestamp()
                    FOR SHARE""",(key,upload,position,count,checksum)).fetchone(), "expired")
        try:
            permission()
            return vol.create(key, read, count, checksum, intent=intent, recheck=permission)
        except Exception:
            # This synchronous call has unwound. No other writer receives the key.
            # Only an unentered open may retire here. Never account absent media as removed.
            with self.transaction() as db:
                close_unopened(db,vol,key,owner,upload,position,count,checksum,epoch)
            raise

    def _confirm(self, token, draft, upload, key, identity, timing=None):
        with self.locked(token, draft) as (db, owner, _):
            u = self._upload(db, owner, draft, upload)
            require(u.state == "RECEIVING", "closed")
            pos, length = one(db, """SELECT position,bytes FROM studio.objects
                WHERE key=%s AND upload_id=%s AND state='WRITING' AND NOT exited FOR UPDATE""",
                              (key, upload))
            require(db.execute("""SELECT lease_until>clock_timestamp() FROM studio.objects
                                  WHERE key=%s""", (key,)).fetchone()[0], "expired")
            require(pos == u.confirmed or pos == -1 and u.confirmed == u.total)
            with self.volume.read(key, identity) as handle:
                require(handle.seek(0, 2) == length, "length")
            session_owner(db, token)
            changed = db.execute("""UPDATE studio.objects SET file_id=%s,state='VALID',exited=true
                     WHERE key=%s AND lease_until>clock_timestamp()""", (identity, key))
            require(changed.rowcount == 1, "expired")
            if pos == -1:
                db.execute("""UPDATE studio.uploads SET reserved=reserved-%s,state='PREPARED',
                              samples=%s,rate=%s WHERE id=%s""", (length, *timing, upload))
            else:
                db.execute("""UPDATE studio.uploads SET reserved=reserved-%s,confirmed=confirmed+%s
                              WHERE id=%s""", (length, length, upload))
                touch(db, draft)
            return self._upload(db, owner, draft, upload).receipt(upload)

    def append(self, token, draft, upload, offset, checksum, length, read):
        require(type(offset) is int and type(length) is int and type(checksum) is str
                and re.fullmatch("[a-f0-9]{64}", checksum))
        with self.locked(token, draft) as (db, owner, _):
            u = self._upload(db, owner, draft, upload)
            require(u.state in ("RECEIVING", "PREPARED", "VALID") and 0 <= offset < u.total
                    and offset <= u.confirmed and offset % u.block == 0
                    and length == min(u.block, u.total-offset), "offset")
            replay = offset < u.confirmed
            if replay:
                saved, = one(db, """SELECT checksum FROM studio.objects WHERE upload_id=%s
                      AND position=%s AND state='VALID'""", (upload, offset))
                require(checksum == saved, "conflict")
            else:
                key = self._intent(db, upload, offset, length, checksum, owner=owner)
        if replay:
            require(hash_stream(read, length) == checksum, "conflict")
            return self.progress(token, draft, upload)
        identity = self._write(token,owner,draft,upload,key,offset,length,checksum,read)
        return self._confirm(token, draft, upload, key, identity)

    def _merge(self, rows, total):
        offset = 0
        for obj, identity, at, size, expected in rows:
            require(offset == at, "offset")
            sha = hashlib.sha256()
            with self.volume.read(obj, identity) as stream:
                remaining = size
                while remaining:
                    block = stream.read(min(65536, remaining))
                    require(block, "length")
                    sha.update(block)
                    remaining -= len(block)
                    yield block
                require(not stream.read(1) and sha.hexdigest() == expected, "hash_mismatch")
            offset += size
        require(offset == total, "length")

    def _verify(self, key, identity, u):
        with self.volume.read(key, identity) as stream:
            require(hash_stream(stream.read, u.total) == u.expected and not stream.read(1),
                    "hash_mismatch")
            return self.probe.inspect(Path(stream.name), u.role, u.suffix, self.limits.seconds)

    def prepare(self, token, draft, upload):
        with self.locked(token, draft) as (db, owner, _):
            u = self._upload(db, owner, draft, upload)
            if u.state in ("PREPARED", "VALID"):
                return u.receipt(upload)
            require(u.state == "RECEIVING" and u.confirmed == u.total, "incomplete")
            rows = _chunks(db, upload)
            key = self._intent(db, upload, -1, u.total, u.expected, owner=owner)
        pieces = self._merge(rows, u.total)
        try:
            identity = self._write(token,owner,draft,upload,key,-1,u.total,u.expected,
                                   lambda n: next(pieces,b""))
            require(next(pieces, None) is None, "length")
            try:
                timing = self._verify(key, identity, u)
            except Refused as exc:
                if str(exc) in {"format", "audio_only", "duration", "timeline", "decode", "hash_mismatch"}:
                    # Only this completed writer can invalidate its own fully closed object.
                    with self.locked(token, draft) as (db, owner, _):
                        self._upload(db, owner, draft, upload)
                        changed = db.execute("""UPDATE studio.objects SET state='INVALID',
                            exited=true,file_id=%s WHERE key=%s AND upload_id=%s
                            AND state='WRITING' AND lease_until>clock_timestamp()""",
                                             (identity, key, upload))
                        require(changed.rowcount == 1, "expired")
                        db.execute("UPDATE studio.uploads SET state='INVALID',reserved=0 WHERE id=%s",
                                   (upload,))
                raise
        finally:
            pieces.close()
        return self._confirm(token, draft, upload, key, identity, timing)

    def finish(self, token, draft, upload):
        result = self.prepare(token, draft, upload)
        if result["state"] == "VALID":
            return result
        with self.locked(token, draft) as (db, owner, _):
            u = self._upload(db, owner, draft, upload)
            if u.state == "VALID":
                return u.receipt(upload)
            require(u.state == "PREPARED", "closed")
            key, identity = one(db, """SELECT key,file_id FROM studio.objects
                WHERE upload_id=%s AND position=-1 AND state='VALID'""", (upload,))
        with self.volume.read(key, identity) as file:
            require(hash_stream(file.read, u.total) == u.expected and not file.read(1), "hash_mismatch")
        with self.locked(token, draft) as (db, owner, _):
            u = self._upload(db, owner, draft, upload)
            if u.state == "VALID":
                return u.receipt(upload)
            require(u.state == "PREPARED", "closed")
            one(db, """SELECT key FROM studio.objects WHERE upload_id=%s AND key=%s AND
                       file_id=%s AND state='VALID' AND position=-1 FOR UPDATE""", (upload, key, identity))
            if u.replaces:
                old = self._upload(db, owner, draft, u.replaces)
                require(old.asset == u.asset and old.state == "VALID", "stale")
            duplicate = u.role == "VISUAL" and visual_conflict(
                db, owner, draft, u.expected, u.total, u.replaces)
            if not duplicate:
                if u.replaces:
                    self._retire(db, u.replaces)
                db.execute("UPDATE studio.uploads SET state='VALID' WHERE id=%s", (upload,))
                touch(db, draft)
                return self._upload(db, owner, draft, upload).receipt(upload)
            # Two pre-existing uploads can finish concurrently. Settle only this closed writer.
            done = db.execute("""UPDATE studio.uploads SET state='CANCELLED'
                WHERE id=%s AND state='PREPARED' AND confirmed=total AND reserved=0
                  AND NOT EXISTS (SELECT FROM studio.objects WHERE upload_id=%s AND
                                  (NOT exited OR state IN ('WRITING','DELETING')))""", (upload, upload))
            require(done.rowcount == 1, "busy")
        # Report only after the losing reservation is durably closed.
        raise Refused(duplicate)
