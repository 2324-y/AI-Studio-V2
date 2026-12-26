"""Volume and budget acceptance on a new standard-token directory."""

import hashlib
import io
import os
import secrets
import subprocess
import sys
import json
from dataclasses import replace
from uuid import uuid4

from barlink_studio.accounts import Accounts
from barlink_studio.capacity import Capacity, Limits, pool
from barlink_studio.volume import Refused, Volume, file_id, plain
from storage_fixture import outcome, race


def exercise(config, connect, fixture, vol, check, close, directory, evidence, record):
    users, drafts = [], []
    accounts = Accounts(config, connect)
    for _ in range(2):
        name, value = secrets.token_hex(8), secrets.token_hex(6)
        accounts.register(name, value)
        users.append(accounts.login(name, value))
        drafts.append(uuid4())
        fixture.execute("INSERT INTO studio.drafts(id,owner_id) VALUES (%s,%s)",
                        (drafts[-1], users[-1].actor.user_id))
    check("no_volume_account", accounts.current(users[0].token) == users[0].actor, "PG")
    check("unique_root", not vol.root.is_symlink() and vol.root.parent == vol.root.parent.parent)
    try:
        vol.root.mkdir()
    except FileExistsError:
        check("no_adoption", True)
    else:
        check("no_adoption", False)
    for key, fake in (("marker", replace(vol, marker="wrong")),
                      ("device", replace(vol, identity=vol.identity | {"disk": -1})),
                      ("filesystem", replace(vol, identity=vol.identity | {"guid": "other"})),
                      ("root", replace(vol, root_id="other")),
                      ("production", replace(vol, purpose="media"))):
        check("reject_" + key, outcome(fake.verify)[0] != "ok", "injected")
    for idx, key in enumerate(("..", "C:\\other", "../escape", "a/b", "x:ads")):
        def bad():
            with vol.target(key):
                pass
        check("key_" + str(idx), outcome(bad)[0] == "invalid_key", "injected")
    check("no_side_effects", list(vol.root.iterdir()) == [vol.root / "test.id"])
    limits = Limits(8000, 9000, 2000, 4096)
    budget = [18000]

    class Small(type(vol)):
        def free(self):
            return min(super().free(), budget[0])

    small = Small(**vars(vol))
    data = secrets.token_bytes(6000)
    digest = hashlib.sha256(data).hexdigest()
    ids = [uuid4(), uuid4()]

    def start(factory, i, size=6000, request=None, cfg=limits):
        return Capacity(config, factory, small, cfg).reserve(
            users[i].token, drafts[i], request or ids[i], "VISUAL", "png", size, digest)

    check("no_limits", outcome(lambda: start(connect, 0, cfg=None))[0] == "unconfigured", "PG")
    check("per_file", outcome(lambda: start(connect, 0, 8001))[0] == "invalid", "PG")
    first, _ = race(connect, close, fixture, "same_pool",
                    [lambda db: start(db, 0), lambda db: start(db, 1)],
                    "pg_advisory_xact_lock(hashtextextended", check, ["ok", "space"])

    def reserved():
        return int(fixture.execute("SELECT sum(reserved) FROM studio.uploads").fetchone()[0])

    check("replay", start(connect, 0) == first and reserved() == 12000, "PG", pending=reserved())
    check("batch_limit", outcome(lambda: start(connect, 0, 3001, uuid4()))[0] == "batch_limit", "PG")
    code = """
import sys,json,psycopg
sys.path.insert(0,sys.argv[1])
from barlink_studio.infrastructure import DatabaseConfig
from barlink_studio.storage_db import auth_transaction
from barlink_studio.accounts import session_owner
cfg,token,key=json.load(sys.stdin)
with auth_transaction(DatabaseConfig(*cfg),psycopg.connect) as db:
    uid=session_owner(db,token)
    assert db.execute("SELECT reserved FROM studio.uploads WHERE id=%s AND owner_id=%s",
                      (key,uid)).fetchone()==(12000,)
"""
    p = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(directory.parents[2] /
                       "System_studio_v2" / "src")], input=json.dumps([[config.instance, config.port,
                       config.password], users[0].token, str(first)]).encode(), capture_output=True,
                       timeout=9, creationflags=subprocess.CREATE_NO_WINDOW)
    check("fresh_process", not p.returncode and not p.stderr and not p.stdout, "fresh-PG", rc=p.returncode)
    budget[0] = 13000
    service = Capacity(config, connect, small, limits)

    def resume():
        with service.locked(users[0].token, drafts[0]) as (db, owner, row):
            pool(db, small, limits)

    check("external_loss", outcome(resume)[0] == "space" and reserved() == 12000, "injected")
    budget[0] = 18000
    resume()
    # Isolated file lifecycle exercise, no database upload body is accepted here.
    key = uuid4()
    try:
        vol.create(key, lambda _: (_ for _ in ()).throw(OSError("injected")), len(data), digest)
    except OSError as exc:
        check("failed_write_held", str(exc) == "injected" and reserved() == 12000, "injected")
    else:
        check("failed_write_held", False)
    with vol.target(key) as target:
        identity = file_id(plain(target))
    vol.discard(key, identity)
    check("drop_after_reconcile", reserved() == 12000)
    service.cancel(users[0].token, drafts[0], first)
    check("release", reserved() == 0, "PG", pending=reserved())
    second = start(connect, 1)
    check("reapply", second != first and reserved() == 12000, "PG", pending=reserved())
    service.cancel(users[1].token, drafts[1], second)
    key = uuid4()
    identity = vol.create(key, io.BytesIO(data).read, len(data), digest)
    with vol.read(key, identity) as f:
        check("readback", hashlib.sha256(f.read()).hexdigest() == digest, sha256=digest)
        try:
            vol.discard(key, identity)
        except OSError as exc:
            check("busy_not_absent", exc.winerror in (5, 32), winerror=exc.winerror)
        else:
            check("busy_not_absent", False)
    vol.discard(key, identity)
    check("released", reserved() == 0)
