"""Account service inside Core. The browser cannot supply roles, owners or SQL."""

import hashlib
import hmac
import re
import secrets
import unicodedata
from dataclasses import dataclass, field
from uuid import UUID

from .storage_db import auth_transaction


USER_LIMIT = 99
_FORMAT = "scrypt$v1$16384$8$5$"
_TOKEN = re.compile("[A-Za-z0-9_-]{43}")


class Rejected(Exception):
    """Only fixed public codes, never inputs or diagnostics."""


def _text(value):
    if type(value) is not str or not value:
        raise Rejected("invalid")
    try:
        value.encode()
    except UnicodeError:
        raise Rejected("invalid") from None
    return value


def login_name(raw):
    name = unicodedata.normalize("NFC", _text(raw).strip())
    name = unicodedata.normalize("NFC", name.casefold())
    if not name or "\x00" in name or len(name.encode()) > 2048:
        raise Rejected("invalid")
    return name


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _derive(password, salt):
    return hashlib.scrypt(_text(password).encode(), salt=salt, n=16384, r=8, p=5,
                          maxmem=64 * 1024**2)


def encode_password(password):
    salt = secrets.token_bytes(16)
    return _FORMAT + salt.hex() + "$" + _derive(password, salt).hex()


def matches(password, encoded):
    if not encoded.startswith(_FORMAT):
        return False
    parts = encoded[len(_FORMAT):].split("$")
    if len(parts) != 2 or len(parts[0]) != 32 or len(parts[1]) != 128:
        return False
    try:
        salt, expected = map(bytes.fromhex, parts)
    except ValueError:
        return False
    return len(salt) == 16 and hmac.compare_digest(_derive(password, salt), expected)


def csrf_for(token):
    return hmac.digest(token.encode(), b"studio.v2.csrf", "sha256").hex()


@dataclass(frozen=True, slots=True)
class Identity:
    user_id: UUID
    login: str
    display: str
    role: str


@dataclass(frozen=True, slots=True)
class Session:
    actor: Identity
    token: str = field(repr=False)


def _audit(db, event, uid=None):
    db.execute("INSERT INTO studio.audit(event,user_id) VALUES (%s,%s)", (event, uid))


def _limited(db, bucket):
    return db.execute("""SELECT EXISTS (SELECT 1 FROM studio.login_limits
        WHERE bucket=%s AND failures>=8
        AND started_at+interval '10 minutes'>clock_timestamp())""", (bucket,)).fetchone()[0]


def _credentials(db, name, *, lock=False):
    sql = """SELECT user_id,login_name,display_name,role,enabled,revision,password_hash
             FROM studio.accounts WHERE login_name=%s AND cancelled_at IS NULL"""
    return db.execute(sql + (" FOR UPDATE" if lock else ""), (name,)).fetchone()


def _actor(db, token):
    if type(token) is not str or not _TOKEN.fullmatch(token):
        raise Rejected("unauthorized")
    key = digest(token)
    # Lock only the account first. Re-read the session in a fresh READ COMMITTED
    # statement after any concurrent password change or logout has committed.
    row = db.execute("""SELECT a.user_id,a.login_name,a.display_name,a.role,a.revision,a.password_hash
        FROM studio.accounts a JOIN studio.sessions s USING(user_id)
        WHERE s.token_hash=%s AND a.enabled AND a.cancelled_at IS NULL FOR UPDATE OF a""", (key,)).fetchone()
    if not row or not db.execute("""SELECT 1 FROM studio.sessions
            WHERE token_hash=%s AND user_id=%s AND expires_at>clock_timestamp()""",
                                 (key, row[0])).fetchone():
        raise Rejected("unauthorized")
    return Identity(*row[:4]), row[4], row[5]


def administrator(db, token):
    actor = _actor(db, token)[0]
    if actor.role != "admin":
        raise Rejected("forbidden")
    return actor.user_id


def record_activity(db, uid):
    """Called by Core only after a substantive user action in its own transaction."""
    db.execute("""UPDATE studio.accounts SET last_active_at=greatest(last_active_at,clock_timestamp())
        WHERE user_id=%s AND enabled AND cancelled_at IS NULL""", (uid,))


@dataclass(frozen=True, slots=True)
class Protection:
    batch: bool
    delivery: bool
    reconciliation: bool
    cleanup: bool

    def clear(self):
        return all(flag is False for flag in
                   (self.batch, self.delivery, self.reconciliation, self.cleanup))


def has_live_batch(db, uid):
    """Call while holding the account row. Never infer queue state from a draft."""
    return db.execute("""SELECT EXISTS(SELECT FROM studio.batches
                         WHERE owner_id=%s AND closed IS NULL)""", (uid,)).fetchone()[0]


def _pending_inputs(db, uid):
    # Writers acquire the account lock before creating references. Cleanup can only
    # make an existing protection obsolete. Recheck each table after acquiring the lock.
    return db.execute("""SELECT EXISTS (
        SELECT FROM studio.drafts WHERE owner_id=%s AND state<>'DELETED'
        UNION ALL SELECT FROM studio.uploads WHERE owner_id=%s AND
            (reserved>0 OR state IN ('RECEIVING','PREPARED','VALID'))
        UNION ALL SELECT FROM studio.objects o JOIN studio.uploads u ON u.id=o.upload_id
            WHERE u.owner_id=%s AND (NOT o.exited OR o.state<>'DELETED')
        UNION ALL SELECT FROM studio.snapshots WHERE owner_id=%s)""",
                      (uid, uid, uid, uid)).fetchone()[0]


class IdleMaintenance:
    """Trusted Core tick only. No session, target or cutoff argument and no HTTP route."""

    def __init__(self, config, connect, protections=None):
        self._transaction = lambda: auth_transaction(config, connect)
        self._protections = protections

    def run(self):
        if self._protections is None:
            return 0
        with self._transaction() as db:
            due = db.execute("""SELECT user_id,revision FROM studio.accounts
                WHERE role='user' AND enabled AND cancelled_at IS NULL
                AND last_active_at <= clock_timestamp()-interval '960 hours'
                ORDER BY last_active_at,user_id LIMIT 99""").fetchall()
        count = 0
        for uid, revision in due:
            with self._transaction() as db:
                db.execute("SELECT pg_advisory_xact_lock(164027, 2)")
                row = db.execute("""SELECT revision FROM studio.accounts WHERE user_id=%s
                    AND role='user' AND enabled AND cancelled_at IS NULL
                    AND last_active_at <= clock_timestamp()-interval '960 hours'
                    FOR UPDATE""", (uid,)).fetchone()
                if row != (revision,) or has_live_batch(db, uid) or _pending_inputs(db, uid):
                    continue
                state = self._protections(db, uid)
                if type(state) is not Protection or not state.clear():
                    continue
                changed = db.execute("""UPDATE studio.accounts SET cancelled_at=clock_timestamp(),
                    cancellation_reason='inactive_40_days',password_hash='',revision=revision+1
                    WHERE user_id=%s AND revision=%s AND role='user' AND enabled
                    AND cancelled_at IS NULL
                    AND last_active_at <= clock_timestamp()-interval '960 hours'""", (uid, revision))
                if changed.rowcount != 1:
                    continue
                db.execute("DELETE FROM studio.sessions WHERE user_id=%s", (uid,))
                _audit(db, "idle_cancel", uid)
                count += 1
        return count


class Accounts:
    def __init__(self, config, connect):
        self._transaction = lambda: auth_transaction(config, connect)

    def register(self, username, password):
        name = login_name(username)
        display = username.strip()[:60]
        encoded = encode_password(password)
        with self._transaction() as db:
            db.execute("SELECT pg_advisory_xact_lock(164027, 2)")
            count = db.execute("SELECT count(*) FROM studio.accounts WHERE role='user' AND cancelled_at IS NULL").fetchone()[0]
            if count >= USER_LIMIT:
                raise Rejected("full")
            row = db.execute("""INSERT INTO studio.accounts(login_name,display_name,password_hash)
                VALUES (%s,%s,%s) ON CONFLICT(login_name) DO NOTHING RETURNING user_id""",
                             (name, display, encoded)).fetchone()
            if not row:
                raise Rejected("taken")
            _audit(db, "register", row[0])

    def login(self, username, password):
        name = login_name(username)
        _text(password)
        bucket = digest(name)
        with self._transaction() as db:
            if _limited(db, bucket):
                raise Rejected("limited")
            snapshot = _credentials(db, name)
        # Unknown names pay the same KDF cost. Do not hold database locks while hashing.
        if snapshot:
            valid = matches(password, snapshot[-1])
        else:
            _derive(password, secrets.token_bytes(16))
            valid = False
        with self._transaction() as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 19))", (bucket,))
            if _limited(db, bucket):
                raise Rejected("limited")
            row = _credentials(db, name, lock=True)
            if valid and row and row[4] and row[0] == snapshot[0] and row[5:] == snapshot[5:]:
                db.execute("DELETE FROM studio.login_limits WHERE bucket=%s", (bucket,))
                token = secrets.token_urlsafe(32)
                db.execute("INSERT INTO studio.sessions(token_hash,user_id) VALUES (%s,%s)",
                           (digest(token), row[0]))
                record_activity(db, row[0])
                _audit(db, "login", row[0])
                return Session(Identity(*row[:4]), token)
            db.execute("""INSERT INTO studio.login_limits AS l(bucket,failures) VALUES (%s,1)
                ON CONFLICT(bucket) DO UPDATE SET
                  failures=CASE WHEN l.started_at+interval '10 minutes'<=excluded.started_at
                                THEN 1 ELSE l.failures+1 END,
                  started_at=CASE WHEN l.started_at+interval '10 minutes'<=excluded.started_at
                                  THEN excluded.started_at ELSE l.started_at END""", (bucket,))
            _audit(db, "failed")
        # Reject outside the transaction so a wrong password commits the failure.
        raise Rejected("unauthorized")

    def current(self, token):
        with self._transaction() as db:
            return _actor(db, token)[0]

    def rename(self, token, display):
        value = _text(display).strip()
        if not 1 <= len(value) <= 60 or "\x00" in value:
            raise Rejected("invalid")
        with self._transaction() as db:
            actor = _actor(db, token)[0]
            if actor.display == value:
                return
            record_activity(db, actor.user_id)
            db.execute("UPDATE studio.accounts SET display_name=%s WHERE user_id=%s",
                       (value, actor.user_id))
            _audit(db, "rename", actor.user_id)

    def logout(self, token):
        with self._transaction() as db:
            actor = _actor(db, token)[0]
            db.execute("DELETE FROM studio.sessions WHERE token_hash=%s", (digest(token),))
            _audit(db, "logout", actor.user_id)

    def change_password(self, token, current, replacement):
        with self._transaction() as db:
            before = _actor(db, token)
        if not matches(current, before[2]):
            raise Rejected("unauthorized")
        encoded = encode_password(replacement)
        with self._transaction() as db:
            actor, revision, previous = _actor(db, token)
            if (actor.user_id, revision, previous) != (before[0].user_id, *before[1:]):
                raise Rejected("unauthorized")
            db.execute("""UPDATE studio.accounts SET password_hash=%s,revision=revision+1
                          WHERE user_id=%s""", (encoded, actor.user_id))
            db.execute("DELETE FROM studio.sessions WHERE user_id=%s", (actor.user_id,))
            record_activity(db, actor.user_id)
            _audit(db, "change_password", actor.user_id)

    def directory(self, token):
        """Ordinary accounts only. ID and revision are control fields for compare-and-set."""
        with self._transaction() as db:
            administrator(db, token)
            rows = db.execute("""SELECT user_id,login_name,display_name,created_at,last_active_at,
                    CASE WHEN cancelled_at IS NOT NULL THEN 'cancelled'
                         WHEN enabled THEN 'active' ELSE 'disabled' END, cancelled_at, revision
                FROM studio.accounts WHERE role='user' ORDER BY created_at,user_id""")
            keys = ("user_id", "login", "display", "created_at", "last_active_at",
                    "status", "cancelled_at", "revision")
            return [dict(zip(keys, (*row[:7], str(row[7])), strict=True)) for row in rows]

    def reset_password(self, token, user_id, login, revision):
        """A deliberate reset acts only on the exact account version the admin reviewed."""
        try:
            uid = UUID(_text(user_id))
        except ValueError:
            raise Rejected("invalid") from None
        if (str(uid) != user_id or login_name(login) != login
                or not re.fullmatch("[1-9][0-9]{0,18}", _text(revision))):
            raise Rejected("invalid")
        with self._transaction() as db:
            actor = administrator(db, token)
        encoded = encode_password("123456")
        with self._transaction() as db:
            if administrator(db, token) != actor:
                raise Rejected("forbidden")
            row = db.execute("""SELECT login_name,revision FROM studio.accounts
                WHERE user_id=%s AND role='user' AND enabled AND cancelled_at IS NULL
                FOR UPDATE""", (uid,)).fetchone()
            if not row or row[0] != login or uid == actor:
                raise Rejected("forbidden")
            if str(row[1]) != revision:
                raise Rejected("stale")
            if administrator(db, token) != actor:
                raise Rejected("forbidden")
            db.execute("UPDATE studio.accounts SET password_hash=%s,revision=revision+1 WHERE user_id=%s",
                       (encoded, uid))
            db.execute("DELETE FROM studio.sessions WHERE user_id=%s", (uid,))
            db.execute("INSERT INTO studio.audit(event,user_id,actor_id) VALUES ('admin_reset',%s,%s)",
                       (uid, actor))

    def owned(self, token, action, ids, select_owned):
        """Trusted Core repository callback must filter by owner and IDs together."""
        if not ids or any(type(i) is not UUID for i in ids) or len(set(ids)) != len(ids):
            raise Rejected("forbidden")
        with self._transaction() as db:
            actor = _actor(db, token)[0]
            if actor.role != "user" or type(action) is not str or action not in _STATES:
                raise Rejected("forbidden")
            rows = tuple(select_owned(db, actor.user_id, tuple(ids)))
            if (len(rows) != len(ids) or {r.resource_id for r in rows} != set(ids)
                    or any(r.owner_user_id != actor.user_id or r.state not in _STATES[action]
                           or r.kind != action.split(".")[0] for r in rows)):
                raise Rejected("forbidden")
            return rows

    def overview(self, token, read_metrics):
        with self._transaction() as db:
            if _actor(db, token)[0].role != "admin":
                raise Rejected("forbidden")
            return tuple(_project(row) for row in read_metrics(db))


# Closed set for the ownership contract only. No future object tables or routes.
_STATES = {
    "draft.read": {"open"}, "draft.edit": {"open"}, "draft.upload": {"open"},
    "batch.read": {"queued", "running", "finished"}, "batch.cancel": {"queued", "running"},
    "asset.read": {"ready"}, "asset.preview": {"ready"}, "asset.edit": {"ready"},
    "audio.read": {"ready"}, "film.read": {"published"}, "film.preview": {"published"},
    "film.download": {"published"},
}


@dataclass(frozen=True, slots=True)
class Resource:
    resource_id: UUID
    owner_user_id: UUID
    kind: str
    state: str


def _project(row):
    # Never forward extra keys, free text, nested fields or original object IDs.
    uid = row.get("task_id")
    if type(uid) is not UUID:
        raise Rejected("forbidden")
    result = {"task": digest(uid.hex)[:16]}
    for key, choices in (("stage", ("analysis", "render", "music", "cleanup")),
                         ("state", ("queued", "running", "finished", "failed")),
                         ("waiting", ("none", "capacity", "dependency"))):
        value = row.get(key)
        if type(value) is not str or value not in choices:
            raise Rejected("forbidden")
        result[key] = value
    for key in ("progress", "cpu_percent", "memory_mib"):
        value = row.get(key)
        if type(value) is not int or not 0 <= value <= (2**31-1 if key == "memory_mib" else 100):
            raise Rejected("forbidden")
        result[key] = value
    return result


def session_owner(db, token):
    """Resolve again after lock waits, inside the transaction that will commit."""
    actor = _actor(db, token)[0]
    if actor.role != "user":
        raise Rejected("forbidden")
    return actor.user_id
