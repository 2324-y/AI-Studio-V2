"""Service-side account selection. Client requests cannot name storage, owners or a grant."""
from dataclasses import replace
from threading import Lock
from uuid import UUID
from barlink_studio.accounts import Accounts, Rejected, USER_LIMIT
from barlink_studio.host_checks import require

STAFF = "registered-staff/1"


def account_mode(registration, grant, permit):
    mode = registration.get("access", "restricted")
    require(mode in ("restricted", STAFF) and all(
        record.get("access", "restricted") == mode for record in (grant, permit)),
        "账号许可与登记不一致")
    if mode == STAFF:
        release = registration["plan"]["release"]
        for field in ("opening_approval", "k2_approval"):
            item = permit.get(field)
            require(type(item) is dict and item == grant.get(field) and
                    item.get("release") == release and item.get("scope") == STAFF and
                    item.get("run") == grant["run"] and item.get("binding") == grant["binding"]
                    and item.get("decision") == "APPROVED" and item.get("id"),
                    "未取得本次运行的独立营业和质量许可")
        require(permit["opening_approval"]["id"] != permit["k2_approval"]["id"], "审批记录混用")
    return mode


class RegisteredAccounts(Accounts):
    def __init__(self, config, connect, delivery, mode, accepting):
        super().__init__(config, connect)
        self.delivery = delivery
        self.staff = mode == STAFF
        self.accepting = accepting
        self.members = Lock()
        require(mode in ("restricted", STAFF), "未知账号策略")
        self.refresh()

    def refresh(self, actor=None):
        # Re-read after commit, before exposing the session to the browser.
        # User activation always comes from this exact DB at the current service fence.
        with self.members:
            with self.delivery.core.transaction() as (db, mode):
                self.delivery.gate(db, mode, normal=True)
                volume = self.delivery.volume
                auth = volume.authority()
                raw = db.execute("""SELECT user_id,role FROM studio.accounts WHERE
                                  enabled AND cancelled_at IS NULL ORDER BY user_id FOR SHARE""").fetchall()
                users = frozenset(k for k, role in raw if role == "user")
                admins = frozenset(k for k, role in raw if role == "admin")
                require(len(users) <= USER_LIMIT and len(admins) <= 1 and not users & admins
                        and all(type(k) is UUID and k.int for k, _ in raw)
                        and len(raw) == len(users) + len(admins), "岗位或账号集合异常")
                if not self.staff:
                    require(users == auth.owners, "受限账号范围不一致")
                else:
                    # Never include an administrator in the volume set. Lazy disk cleanup
                    # uses original object, run and lease; it does not depend on this login.
                    amended = replace(auth, owners=users)
                    amended.check(volume)
                if actor is not None and not (
                    (actor.role == "user" and actor.user_id in users)
                    or (self.staff and actor.role == "admin" and actor.user_id in admins)
                ):
                    raise Rejected("forbidden")
            # Publish only a committed directory snapshot. Never reuse a stale owner set.
            if self.staff:
                object.__setattr__(volume, "_media", amended)

    def register(self, username, password):
        if not self.staff or self.accepting() is not True:
            raise Rejected("forbidden")
        # The existing 99-seat transaction remains the sole registration path.
        super().register(username, password)
        self.refresh()

    def login(self, username, password):
        session = super().login(username, password)
        try:
            self.refresh(session.actor)
        except Exception:
            self.logout(session.token)
            raise
        return session
