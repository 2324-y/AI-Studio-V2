"""Same-origin desktop entry point. No general file or worker access."""

from pathlib import Path

from .accounts import Rejected, session_owner
from .admission import identifier
from .auth_api import AuthAPI, request_body
from .batch_api import BatchAPI
from .draft_api import DraftAPI
from .desk import DeskAPI, progress, results
from .preview import PreviewAPI
from .volume import Refused


_FILES = {"": ("studio.html", "text/html"), "studio.css": ("studio.css", "text/css"),
          "studio.js": ("studio.js", "text/javascript"), "transfer.js": ("transfer.js", "text/javascript")}
_FILES.update({name: (name, "text/css" if name.endswith(".css") else "text/javascript")
               for name in ('portal.js', 'art.js', 'tasks.js', 'feedback.js', 'outputs.js', 'preview.js', 'portal.css')})
_POLICY = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
           "img-src 'self' blob:; media-src blob:; base-uri 'none'; form-action 'self'; "
           "frame-ancestors 'none'; object-src 'none'")


class Library(AuthAPI):
    """Read models only. Never touch idle time on polling or preview lookup."""

    def _request(self, env):
        method = self.check_transport(env)
        token = self.session_token(env)
        route = env.get("PATH_INFO", "").removeprefix(chr(47))
        if method == "GET" and route == "v2/studio/mode":
            with self.accounts.core.transaction() as (db, mode):
                session_owner(db, token)
                return 200, dict(mode=mode.mode), []
        if method != "POST":
            raise Rejected("forbidden")
        if route == "v2/studio/mine":
            request_body(env, set())
            return 200, self.mine(token), []
        if route == "v2/studio/inventory":
            data = request_body(env, {"draft"})
            try:
                return 200, self.inventory(token, identifier(data["draft"])), []
            except Refused as exc:
                raise Rejected("closed" if str(exc) == "closed" else "forbidden") from None
        raise Rejected("forbidden")

    def mine(self, token):
        with self.accounts.core.transaction() as (db, mode):
            owner = session_owner(db, token)
            batches = progress(db, owner)
            ready = db.execute("SELECT epoch,ready FROM studio.queue_runtime WHERE singleton").fetchone()
            accepting = mode.mode == "NORMAL" and ready == (self.accounts.core.epoch, True)
            gate = getattr(self.accounts, "accepting", None)
            if gate is not None:
                accepting = accepting and gate()
            outputs = results(db, owner)
            drafts = []
            if mode.mode == "NORMAL":
                drafts = db.execute("""SELECT id,title FROM studio.drafts WHERE owner_id=%s
                    AND state='OPEN' AND activity+interval '12 hours'>clock_timestamp()
                    ORDER BY activity DESC, id""", (owner,)).fetchall()
            session_owner(db, token)
            return dict(mode=mode.mode, drafts=[dict(draft=k, title=t) for k, t in drafts],
                        batches=batches, accepting=accepting, outputs=outputs)

    def inventory(self, token, draft):
        with self.accounts.drafts.locked(token, draft) as (db, owner, row):
            rows = db.execute("""SELECT id,role,suffix,total,confirmed,state,expected
                FROM studio.uploads WHERE owner_id=%s AND draft_id=%s
                AND state IN ('RECEIVING','PREPARED','VALID') ORDER BY asset_id,id""",
                              (owner, draft)).fetchall()
            return dict(revision=row[0], items=[
                dict(version=v, role=r, suffix=s, total=n, offset=o, state=t, checksum=h)
                for v, r, s, n, o, t, h in rows])


class Workbench:
    """Mount on an already trusted HTTPS adapter, never open a listener on import."""

    def __init__(self, accounts, admission, origin, *, preview=None):
        self.routes = {"desk": DeskAPI(admission, origin), "auth": AuthAPI(accounts, origin), "drafts": DraftAPI(admission.drafts, origin),
                       "batches": BatchAPI(admission, origin), "studio": Library(admission, origin)}

        self.registered = False
        self.staff = False
        if preview is not None:
            service, derive = preview
            if getattr(getattr(service,"volume",None),"purpose",None)=="media":
                service.volume.authority()
                self.registered = True
                self.staff = getattr(accounts, "staff", False) is True
            self.routes["preview"] = PreviewAPI(service, origin, derive)
            self.routes["desk"].service = service

    def __call__(self, env, start):
        path = env.get("PATH_INFO", "")
        parts = path.split(chr(47))
        if len(parts) == 4 and parts[:2] == ["", "v2"] and parts[2] in self.routes:
            return self.routes[parts[2]](env, start)
        try:
            method = self.routes["auth"].check_transport(env)
        except Rejected:
            method = None
        if method != "GET" or len(parts) != 2 or parts[0] or parts[1] not in _FILES:
            start("404 Not Found", [("Content-Length", "0"), ("Cache-Control", "no-store")])
            return [b""]
        name, mime = _FILES[parts[1]]
        body = (Path(__file__).resolve().parents[2] / "web" / name).read_bytes()
        if self.registered and name=="studio.html":
            label = b"staff" if self.staff else b"restricted"
            body=body.replace(b'<html lang="zh-CN">',b'<html lang="zh-CN" data-service="'+label+b'">',1)
        start("200 OK", [("Content-Type", mime+"; charset=utf-8"), ("Content-Length", str(len(body))),
                         ("Cache-Control", "no-store"), ("Content-Security-Policy", _POLICY),
                         ("Referrer-Policy", "no-referrer"), ("X-Content-Type-Options", "nosniff"),
                         ("X-Frame-Options", "DENY")])
        return [body]
