"""Isolated read-only projection of a published, unclaimed numbered output."""
import re
import time
from threading import Lock

from .accounts import Rejected, session_owner
from .admission import ensure, identifier
from .auth_api import AuthAPI, request_body
from .delivery import check_registered, now, pinned

FIELDS = {"batch", "target", "film", "generation"}
_slot = Lock()


def position(value, frames):
    """Integer milliseconds on the half-open display timeline, never AAC padding."""
    ensure(type(value) is str and re.fullmatch(r"0|[1-9][0-9]{0,7}", value))
    ms = int(value)
    ensure(30 * ms < 1000 * frames)
    return ms


def eligible(service, db, mode, owner, data):
    ensure(service is not None, "closed")
    service.gate(db, mode)
    key = identifier(data["film"])
    row = db.execute("""SELECT p.generation,p.entity,p.expiry,c.proof->'clock',c.proof->>'isolated_k2'
        FROM studio.publications p JOIN studio.candidates c ON c.id=p.id
        JOIN studio.targets t ON t.plan_id=p.target AND t.registration=p.id
        JOIN studio.batches b ON b.id=t.batch_id AND b.owner_id=p.owner_id
        JOIN studio.stages s ON s.id=c.task AND s.batch_id=b.id
        WHERE p.id=%s AND p.run=%s AND c.volume_id=%s AND p.owner_id=%s
        AND b.id=%s AND p.target=%s AND p.owner_id=c.owner_id AND p.entity=c.entity
        AND c.state='VALID' AND c.generation=p.generation AND s.version=p.generation
        AND c.expiry=p.expiry AND t.state='VERIFIED' AND t.pending_boot IS NULL
        AND p.delivered IS NULL AND c.proof->>'qc'='PASS' AND c.proof->>'K2'='pending'
        AND c.proof->'production'='false'::jsonb
        AND NOT EXISTS (SELECT FROM studio.disposals WHERE id=p.id)
        AND NOT EXISTS (SELECT FROM studio.transfers WHERE film=p.id AND state
                        IN ('ACTIVE','INTENT','SENT','UNCERTAIN','SETTLED'))""",
        (key, service.run, service.volume.volume_id, owner,
         identifier(data["batch"]), identifier(data["target"]))).fetchone()
    ensure(row and str(row[0]) == data["generation"], "forbidden")
    ensure(row[2] > now(db), "stale")
    if service.volume.purpose=="media":
        ensure(owner in service.volume.authority().owners and row[4]=="PASS","forbidden")
        check_registered(db,service,key,owner)
    frames = row[3]["frames"]
    real = row[4] == "PASS"
    ensure(type(frames) is int and 0 < frames <= (1800 if real else 900)
           and 0 < row[1]["size"] <= (256 if real else 64)*1024**2, "full")
    return key, row[1], frames


class PreviewAPI(AuthAPI):
    def __init__(self, service, origin, derive):
        super().__init__(service, origin)
        self.derive = derive

    def open(self, env):
        ensure(self.check_transport(env) == "POST" and env["PATH_INFO"].split(chr(47)) == ["", "v2", "preview", "open"]
               and "HTTP_RANGE" not in env, "forbidden")
        token = self.session_token(env)
        fields = request_body(env, FIELDS)
        svc = self.accounts

        def current():
            with svc.core.transaction() as (db, mode):
                return eligible(svc, db, mode, session_owner(db, token), fields)

        snapshot = current()
        key, entity, frames = snapshot

        def check():
            ensure(current() == snapshot, "stale")

        ensure(_slot.acquire(False), "busy")
        try:
            check()
            with pinned(svc.volume, key, entity) as source:
                check()
                # The pinned stream stays open across the entire bounded CPU job.
                movie = self.derive(source, check)
                ensure(source.tell() == entity["size"], "stale")
            ensure(0 < len(movie) <= 12*1024**2, "full")
            check()
            return movie, frames, check
        finally:
            _slot.release()

    def __call__(self, env, start):
        headers = [("Cache-Control", "private, no-store"), ("X-Content-Type-Options", "nosniff"),
                   ("Cross-Origin-Resource-Policy", "same-origin")]
        try:
            movie, frames, check = self.open(env)
        except Exception as exc:
            error = str(exc) if isinstance(exc, Rejected) else "unavailable"
            status = {"stale":"410 Gone", "full":"413 Content Too Large", "busy":"409 Conflict",
                      "invalid":"400 Bad Request", "forbidden":"403 Forbidden",
                      "unauthorized":"401 Unauthorized"}.get(error, "503 Service Unavailable")
            start(status, headers+[("Content-Length", "0")])
            return [b""]
        start("200 OK", headers+[("Content-Length", str(len(movie))), ("Content-Type", "video/mp4"),
                                  ("X-Display-Frames", str(frames))])

        def stream():
            deadline = time.monotonic()+20
            for i in range(0, len(movie), 131072):
                check()
                ensure(time.monotonic() < deadline, "stale")
                yield bytes(movie[i:i+131072])
        return stream()
