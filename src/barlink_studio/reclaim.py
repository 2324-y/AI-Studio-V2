"""Core-only recovery and deletion handoff. No upload imports or autonomous cleaner."""

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from .volume import file_id, plain, require


def protection(now, terminal, first_boot_cancel=None, *, occupied=False):
    """Separate clocks. The first confirmation remains authoritative on replay."""
    if terminal is None:
        return False, None
    deadline = terminal + timedelta(hours=1)
    return (not occupied and (first_boot_cancel is None or
            now >= first_boot_cancel + timedelta(hours=12))), deadline


def _lock(db, draft, owner):
    row = db.execute("""SELECT state,activity FROM studio.drafts WHERE id=%s AND owner_id=%s
                        FOR UPDATE""", (draft, owner)).fetchone()
    require(row, "denied")
    return row


def _assets(db, draft, owner):
    return db.execute("""SELECT id,state FROM studio.uploads WHERE draft_id=%s AND owner_id=%s
                         ORDER BY asset_id,id FOR UPDATE""", (draft, owner)).fetchall()


def reconcile_exit(db, volume, owner, draft, upload, key, *, stopped):
    """Only a trusted observer of writer termination may call this. Never accept from HTTP."""
    require(stopped is True, "busy")
    volume.bound(db)
    _lock(db, draft, owner)
    require((upload, "RECEIVING") in _assets(db, draft, owner), "closed")
    row = db.execute("""SELECT o.state FROM studio.objects o JOIN studio.uploads u ON u.id=o.upload_id
              WHERE o.key=%s AND u.id=%s AND u.volume_id=%s FOR UPDATE OF o""",
                     (key, upload, volume.volume_id)).fetchone()
    require(row, "denied")
    if row[0] != "WRITING":
        return row[0]
    with volume.target(key) as path:
        try:
            identity = file_id(plain(path))
        except FileNotFoundError:
            volume.verify()
            identity = None
    # A tail is never promoted. The full remaining reservation covers a fresh writer.
    state = "INVALID" if identity else "DELETED"
    db.execute("UPDATE studio.objects SET exited=true,state=%s,file_id=%s WHERE key=%s",
               (state, identity, key))
    return state


def expire(db, owner, draft):
    state, _ = _lock(db, draft, owner)
    require(state == "OPEN", "closed")
    rows = _assets(db, draft, owner)
    require(not any(s in ("RECEIVING", "PREPARED") for _, s in rows), "busy")
    require(not db.execute("""SELECT 1 FROM studio.objects o JOIN studio.uploads u ON o.upload_id=u.id
        WHERE u.draft_id=%s AND (NOT o.exited OR o.state IN ('WRITING','DELETING'))""",
                           (draft,)).fetchone(), "busy")
    require(not db.execute("SELECT 1 FROM studio.input_refs WHERE draft_id=%s",
                           (draft,)).fetchone(), "referenced")
    updated = db.execute("""UPDATE studio.drafts SET state='DELETING' WHERE id=%s
                        AND activity+interval '12 hours'<=clock_timestamp()""", (draft,))
    require(updated.rowcount == 1, "early")


@dataclass(frozen=True)
class Ticket:
    volume: UUID
    owner: UUID
    draft: UUID
    key: UUID
    identity: str
    nonce: UUID


def claim(db, volume, owner, draft, key):
    require(db.execute("SELECT mode FROM studio.lock_mode()").fetchall() == [("NORMAL",)], "closed")
    volume.bound(db)
    state, _ = _lock(db, draft, owner)
    require(state in ("OPEN", "DELETING"), "protected")
    _assets(db, draft, owner)
    row = db.execute("""SELECT u.id,u.state,o.state,o.file_id,o.exited FROM studio.objects o
          JOIN studio.uploads u ON u.id=o.upload_id WHERE o.key=%s AND u.draft_id=%s
          AND u.owner_id=%s AND u.volume_id=%s FOR UPDATE OF o""",
                     (key, draft, owner, volume.volume_id)).fetchone()
    require(row and row[4] and row[3] and row[2] in ("INVALID", "VALID"), "busy")
    require(state == "DELETING" or row[1] in ("CANCELLED", "RETIRED", "INVALID")
            or row[2] == "INVALID", "protected")
    require(not db.execute("SELECT 1 FROM studio.input_refs WHERE version=%s",
                           (row[0],)).fetchone(), "referenced")
    ticket = Ticket(volume.volume_id, owner, draft, key, row[3], uuid4())
    db.execute("UPDATE studio.objects SET state='DELETING',ticket=%s WHERE key=%s",
               (ticket.nonce, key))
    return ticket


def complete(db, volume, ticket):
    volume.bound(db)
    require(volume.volume_id == ticket.volume, "volume")
    _lock(db, ticket.draft, ticket.owner)
    _assets(db, ticket.draft, ticket.owner)
    with volume.target(ticket.key) as path:
        try:
            path.lstat()
        except FileNotFoundError:
            volume.verify()
        else:
            require(False, "busy")
    result = db.execute("""UPDATE studio.objects o SET state='DELETED' FROM studio.uploads u
        WHERE u.id=o.upload_id AND u.owner_id=%s AND u.draft_id=%s AND u.volume_id=%s
        AND o.key=%s AND o.ticket=%s AND o.file_id=%s AND o.state='DELETING'""",
        (ticket.owner, ticket.draft, ticket.volume, ticket.key, ticket.nonce, ticket.identity))
    require(result.rowcount == 1, "stale")
    db.execute("""UPDATE studio.drafts SET state='DELETED' WHERE id=%s AND state='DELETING'
        AND NOT EXISTS (SELECT 1 FROM studio.objects o JOIN studio.uploads u ON o.upload_id=u.id
                        WHERE u.draft_id=%s AND o.state<>'DELETED')""", (ticket.draft, ticket.draft))
