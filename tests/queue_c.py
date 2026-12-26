"""C. Real sessions, independent Core restarts and explicit injected Boot boundaries."""

import io
import json
import os
import secrets
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from barlink_studio.accounts import Accounts, IdleMaintenance, Protection, has_live_batch
from barlink_studio.closure import finalize
from barlink_studio.infrastructure import Incompatible
from barlink_studio.reclaim import claim, protection, reconcile_exit
from barlink_studio.recovery import (Candidate, effect_allowed, fence, recheck, reconcile,
                                     source_hold, transition)
from barlink_studio.submission import preview
from queue_engine import Engine, SAFE, stamp
from queue_fixture import Lab, duel
from storage_client import call, descriptor, login, ok, sha, wav
from storage_fixture import intercept, outcome


def old_writer(x, vol, index, admitted):
    db = x.db
    name, password, pair, uid = x.users[index]
    policy = "admin" if index else "self"
    draft = ok(x.app,pair,"create")["draft"]
    data = wav(6000)
    upload = ok(x.app,pair,"open",descriptor(draft,data,"NARRATION","wav"))["upload"]
    obj = dict(draft=draft, upload=upload)
    step = x.service.limits.block
    ok(x.app,pair,"chunk",dict(obj,offset=0),data[:step])
    tail = data[step:]
    replacement = "123456" if index else secrets.token_hex(14)
    core = x.core()
    def backend():
        with core.transaction() as (conn,_):
            return conn.execute("SELECT pg_backend_pid()").fetchone()[0]
    original = backend()
    changed = []

    def rotate():
        try:
            other = backend()
            assert other!=original
            service = Accounts(x.config,x.connect)
            if not index:
                service.change_password(pair[0],password,replacement)
            else:
                row, = [r for r in service.directory(x.admin[0]) if str(r["user_id"])==str(uid)]
                service.reset_password(x.admin[0],str(uid),row["login"],row["revision"])
            changed.append(other)
        finally:
            x.close()

    class Reader(io.BytesIO):
        def read(self, n):
            if self.tell()==0:
                return super().read(128)
            if not changed:
                with ThreadPoolExecutor(1) as pool:
                    pool.submit(rotate).result(timeout=7)
            return super().read(n)

    status, _ = call(x.app,pair,"chunk",dict(obj,offset=step),tail,reader=Reader(tail))
    key, confirmed, reserved, state, owner = db.execute("""SELECT o.key,u.confirmed,u.reserved,u.state,u.owner_id
        FROM studio.uploads u JOIN studio.objects o ON u.id=o.upload_id
        WHERE u.id=%s AND o.state='WRITING' AND NOT o.exited""",(upload,)).fetchone()
    with vol.target(key) as path:
        written = sha(path.read_bytes())==sha(tail)
    x.check(policy+"_old_confirm_denied",status==401 and len(changed)==1 and written and
            confirmed==step and reserved>=len(tail) and state=="RECEIVING" and owner==uid and
            call(x.app,pair,"finish",obj)[0]==401 and x.one(
                "SELECT count(*) FROM studio.sessions WHERE user_id=%s",uid)==0,
            "real-F+PG", sessions=2,offset=confirmed,tail=len(tail),oldHTTP=status)
    fresh = login(x.auth,name,replacement)
    with core.transaction() as (conn,_):
        assert reconcile_exit(conn,vol,uid,UUID(draft),UUID(upload),key,stopped=True)=="INVALID"
    assert ok(x.app,fresh,"progress",obj)["offset"]==step
    ok(x.app,fresh,"chunk",dict(obj,offset=step),tail)
    verified = ok(x.app,fresh,"finish",obj)
    newkey, identity, checksum, own = db.execute("""SELECT key,file_id,checksum,owner_id
        FROM studio.objects o JOIN studio.uploads u ON o.upload_id=u.id
        WHERE u.id=%s AND o.position=-1 AND o.state='VALID'""",(upload,)).fetchone()
    with vol.read(newkey,identity) as f:
        digest = sha(f.read())
    x.check(policy+"_resumed",digest==checksum==sha(data) and own==uid and verified["state"]=="VALID"
            and newkey!=key and x.post(fresh,"status",dict(batch=admitted["batch"]))[1]["state"]=="QUEUED",
            "real-F+PG",length=len(data),digest=digest)
    return fresh


def exercise(config, connect, db, vol, check, close, directory, evidence, record):
    x = Lab(config,connect,db,vol,check,close,directory,prime=False)
    x.epoch = None
    s = Engine(x)
    boot = uuid4()
    start = datetime.fromisoformat(json.loads((evidence.parent/"before.json").read_bytes())["bootTime"])
    def pause():
        old = x.core()
        x.epoch = fence(old)
        x.endpoint.accounts = x.admitter(connect)
        return old

    def child(token=boot, when=start):
        info = [[config.instance,config.port,config.password],str(x.epoch),str(token) if token else None,
                when.isoformat()]
        p = subprocess.run([sys.executable,"-I","-B","-X","utf8",str(Path(__file__).with_name("queue_restart.py"))],
                           input=json.dumps(info).encode(),capture_output=True,timeout=10,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        assert not p.returncode and not p.stderr, "restart"
        return json.loads(p.stdout)

    def panel():
        return x.one("SELECT panel_revision FROM studio.queue_runtime")

    def mode(target, proof=SAFE, rev=None):
        with db.transaction():
            return transition(db,rev or x.one("SELECT revision FROM studio.runtime"),target,proof)

    def effect(tag, g=None):
        with x.core().transaction() as (conn,m):
            return effect_allowed(x.core(),conn,m,tag,UUID(g["attempt"]) if g else None)

    pause()
    first = child()
    check("first_boot",first["ready"] and first["changed"] and panel()==1 and first["mode"]=="NORMAL",
          "real-Core",pid=first["pid"],osBoot=start.isoformat())
    users = [x.users[i][3] for i in (0,1)]
    def age(uid):
        db.execute("UPDATE studio.accounts SET last_active_at=clock_timestamp()-interval '960 hours' WHERE user_id=%s",(uid,))
    def active(uid):
        return x.one("SELECT cancelled_at IS NULL FROM studio.accounts WHERE user_id=%s",uid)
    clear = Protection(False,False,False,False)
    def scan(c=connect,signal=clear):
        return IdleMaintenance(config,c,lambda conn,uid:signal).run()
    def kept(label, idx=0):
        uid = users[idx]
        age(uid)
        check("idle_"+label,has_live_batch(db,uid) and scan()==0 and active(uid),"PG",hours=960)

    # Independent owners race with the same trusted maintenance tick in both lock orders.
    def admission_race(i):
        who = x.users[i][2]
        form = x.form(who)
        did = UUID(form["draft"])
        view = preview(x.service,who[0],did)
        def submit(c):
            return x.admitter(c).commit(who[0],did,UUID(form["request"]),form["review"],view)
        age(users[i])
        order = [1,0] if i else [0,1]
        rows = duel(connect,close,db,check,"idle_lock_"+str(i),
                    [[submit,scan][j] for j in order],
                    [["FOR UPDATE OF a","SELECT revision FROM studio.accounts WHERE user_id"][j] for j in order],
                    ["ok","ok"])
        assert rows[1-i]==0 and active(users[i])
        return form,rows[i]
    fa,a = admission_race(0)
    fb,b = admission_race(1)
    kept("queued",1)
    x.a = old_writer(x,vol,0,a)
    x.b = old_writer(x,vol,1,b)
    check("owner_replay",x.submit(x.a,fa)==a and x.submit(x.b,fb)==b,"PG")
    old = x.a
    db.execute("UPDATE studio.sessions SET issued_at=clock_timestamp()-interval '13 hours',expires_at=clock_timestamp()-interval '1 second' WHERE user_id=%s",
               (users[0],))
    check("expired_session",x.post(old,"submit",fa)[0]==401 and has_live_batch(db,users[0]),"PG")
    # Restore a new, legitimate session via a second explicit reset using the current revision.
    auth = Accounts(config,connect)
    name = x.users[0][0]
    rev = x.one("SELECT revision FROM studio.accounts WHERE user_id=%s",users[0])
    auth.reset_password(x.admin[0],str(users[0]),name,str(rev))
    x.a = login(x.auth,name,"123456")
    isolated = x.new()
    uid = auth.current(isolated[0]).user_id
    age(uid)
    check("idle_unknown",IdleMaintenance(config,connect).run()==0 and scan(signal=None)==0 and
          scan(signal=Protection(False,True,False,False))==0 and active(uid),"signal-fixture")
    check("idle_cancelled",scan()==1 and not active(uid) and x.post(isolated,"submit",fb)[0]==401
          and not has_live_batch(db,uid),"PG")

    other = x.new()
    extra = x.form(other)
    g = s.action("analysis")
    kept("running")
    ack = stamp(g,progress=45,evidence=s.proof)
    sent = s.action("analysis","progress",ack)
    old_executor = s.make(connect)
    previous = pause()
    check("before_recovery",outcome(lambda:s.action("analysis"))[0]=="closed"
          and x.post(other,"submit",extra)[0]==409,"PG")
    rebuilt = child()
    check("same_boot",rebuilt["ready"] and not rebuilt["changed"] and panel()==1 and
          rebuilt["queue"]==[1,2] and rebuilt["held"][0]["attempt"]==g["attempt"] and
          rebuilt["receipts"]==2 and s.action("analysis","progress",ack)==sent and
          x.submit(x.a,fa)==a and outcome(lambda:fence(previous))[0]=="stale",
          "real-Core",pid=rebuilt["pid"],queue=rebuilt["queue"],held=len(rebuilt["held"]))
    from barlink_studio.execution import ExitProof
    stale = ExitProof(UUID(g["attempt"]),g["version"],True,True,True)
    check("old_core_retire",outcome(lambda:old_executor.retire(UUID(g["batch"]),stale))[0]=="closed","PG")
    pause()
    check("unknown_boot",not child(None)["ready"] and x.post(other,"submit",extra)[0]==409
          and outcome(lambda:s.action("render"))[0]=="closed" and panel()==1,"real-Core+fault")
    assert child()["ready"]
    def bad(conn,sql,args):
        if "studio.lock_mode()" in sql:
            return conn.execute("SELECT 'UNKNOWN',1")
        return conn.execute(sql,*args)
    try:
        s.action("analysis",factory=intercept(connect,bad))
    except Incompatible as exc:
        check("unknown_mode",str(exc)=="unknown_mode","injected-PG")
    else:
        check("unknown_mode",False,"injected-PG")
    assert effect("charge",g)
    rev = mode("STOP")
    check("park_requires_release",outcome(lambda:mode("MAINTENANCE"))[0]=="busy" and
          outcome(lambda:mode("NORMAL"))[0]=="busy" and
          x.one("SELECT mode FROM studio.runtime")=="STOP","PG")
    check("STOP",outcome(lambda:s.action("music"))[0]=="closed" and
          outcome(lambda:s.action("analysis","finish",stamp(g,result="ok",evidence=s.proof)))[0]=="closed"
          and x.post(other,"submit",extra)[0]==409 and x.submit(x.a,fa)==a and
          all(outcome(lambda:effect(k,g))[0]=="closed" for k in ("charge","delete"))
          and outcome(lambda:claim(db,vol,users[0],uuid4(),uuid4()))[0]=="closed"
          and outcome(lambda:mode("MAINTENANCE"))[0]=="busy" and s.free(g,False)=="held","PG")
    pause()
    suspended = child()
    check("stop_retained",suspended["mode"]=="STOP" and len(suspended["held"])==1 and
          suspended["queue"]==[1,2] and s.free(g)=="released" and
          outcome(lambda:mode("MAINTENANCE",None))[0]=="busy","real-Core",pid=suspended["pid"])
    mode("MAINTENANCE")
    pause()
    parked = child()
    check("maintenance",parked["mode"]=="MAINTENANCE" and parked["queue"]==[1,2] and
          not parked["held"] and x.post(other,"submit",extra)[0]==409 and
          outcome(lambda:s.action("analysis"))[0]=="closed" and
          outcome(lambda:mode("NORMAL",rev=rev))[0]=="stale","real-Core",pid=parked["pid"])
    mode("NORMAL")
    kept("retry")
    mode("DRAINING")
    db.execute("UPDATE studio.stages SET retry_at=clock_timestamp() WHERE state='RETRY'")
    granted = s.complete("analysis")
    check("DRAINING",granted["batch"]==a["batch"] and granted["version"]==2
          and x.post(other,"submit",extra)[0]==409 and x.submit(x.a,fa)==a
          and outcome(lambda:mode("MAINTENANCE"))[0]=="busy","PG")
    s.complete("music")
    s.complete("render")
    assert s.confirm(a,1)=="VERIFIED"
    check("not_isolated",s.close(a,replace(SAFE,publication=False))=="isolation_unknown"
          and "waiting" in s.action("analysis"),"PG+facts")
    assert s.close(a)=="COMPLETE"
    grant = s.action("analysis")
    assert grant["batch"]==b["batch"]
    cancel = dict(batch=b["batch"],request=str(uuid4()))
    assert x.post(x.b,"cancel",cancel)[0]==200
    check("no_new_effect",not effect("charge",grant) and not effect("delete") and s.close(b)=="resource_held","PG")
    # Controlled STOP parks the queue. Reopen only after explicit exit confirmation.
    assert s.free(grant)=="released" and s.close(b)=="CANCELLED"
    mode("MAINTENANCE")
    mode("NORMAL")
    check("drained",s.action("analysis")=={"waiting":"empty"} and not has_live_batch(db,users[0]) and
          x.one("SELECT count(*) FROM studio.targets WHERE boot_cancelled IS NOT NULL")==0,"PG")

    kept_row = x.submit(x.a,x.form(x.a))
    check("slot_and_delivery",kept_row["number"]==3 and
          x.one("SELECT original_expiry>clock_timestamp() FROM studio.targets WHERE batch_id=%s",a["batch"]),
          "PG+facts")
    g = s.action("analysis")
    assert x.post(x.a,"cancel",dict(batch=g["batch"],request=str(uuid4())))[0]==200
    kept("stopping")
    assert s.free(g)=="released" and s.close(kept_row)=="CANCELLED"
    unknown = x.submit(x.a,x.form(x.a))
    s.complete("analysis")
    s.complete("music")
    s.complete("render")
    assert s.confirm(unknown,1,version=7)=="REVIEW"
    kept("unisolated")
    def registration():
        return db.execute("""SELECT registration,registered_version,original_expiry,state,boot_cancelled
                  FROM studio.targets WHERE batch_id=%s""",(unknown["batch"],)).fetchone()
    saved = registration()
    first_injected = uuid4()
    boundary = x.one("SELECT clock_timestamp()")
    pause()
    verdict = reconcile(x.core(),first_injected,boundary,{UUID(unknown["batch"]):SAFE})
    check("REG-01",saved[0] is not None and saved[1]==7 and saved[3:]==("REVIEW",None) and saved==registration()
          and verdict["queue"]==[4] and s.close(unknown)=="verification" and
          s.action("render")=={"waiting":"head"},"injected-Boot+PG",registered=7,executed=1)
    with x.core().transaction() as (conn,_):
        assert finalize(conn,UUID(unknown["batch"]),SAFE,seal_review=True)=="FAILED"
    check("evidence_after_close",saved==registration() and outcome(lambda:s.confirm(unknown,1))[0]=="closed",
          "PG+facts")
    moment = x.one("SELECT clock_timestamp()")
    candidate = Candidate(True,True,True,True,True,True,True,moment+timedelta(hours=1))
    check("supplement_contract",candidate.reviewable(moment) and not candidate.reviewable(candidate.original_expiry)
          and not replace(candidate,original_expiry=None).reviewable(moment)
          and all(not replace(candidate,**{f:False}).reviewable(moment)
                  for f in vars(candidate) if f!="original_expiry"),"contract")

    row = x.submit(x.a,x.form(x.a,4))
    key = UUID(row["batch"])
    waiting = x.submit(x.b,x.form(x.b))
    s.complete("analysis")
    s.complete("music")
    s.complete("render")
    assert s.confirm(row,1)=="VERIFIED"
    expiry = x.one("SELECT original_expiry FROM studio.targets WHERE batch_id=%s AND ordinal=1",key)
    g = s.action("render")
    assert s.action("render","finish",stamp(g,result="failed",evidence=s.proof))["recorded"]=="FAILED"
    assert s.free(g)=="released"
    db.execute("UPDATE studio.stages SET retry_at=clock_timestamp()+interval '1 hour' WHERE id=%s",(g["task"],))
    alive = s.action("render",index=1)
    assert x.one("SELECT ordinal FROM studio.stages WHERE id=%s",alive["task"])==3
    source,visual = db.execute("SELECT voice,allowed[1] FROM studio.targets WHERE batch_id=%s LIMIT 1",
                               (key,)).fetchone()
    prior = panel()
    second = uuid4()
    new_at = x.one("SELECT clock_timestamp()")
    pause()
    observed = reconcile(x.core(),second,new_at,{key:SAFE,UUID(waiting["batch"]):SAFE})
    def detail():
        return db.execute("""SELECT state,boot_cancelled,pending_boot,original_expiry FROM studio.targets
                    WHERE batch_id=%s ORDER BY ordinal""",(key,)).fetchall()
    rows = detail()
    check("REG-03",observed["queue"]==[5] and len(observed["held"])==1 and
          [r[0] for r in rows]==["VERIFIED","BOOT_CANCELLED","WAITING","BOOT_CANCELLED"] and
          rows[0][3]==expiry and rows[2][1] is None and rows[2][2]==str(second)
          and s.free(alive,False)=="held" and recheck(x.core(),key,SAFE)=="resource_held" and
          detail()==rows and panel()==prior+1 and source_hold(db,source)[1] and
          "waiting" in s.action("render") and
          x.one("SELECT state FROM studio.targets WHERE batch_id=%s",waiting["batch"])=="BOOT_CANCELLED",
          "injected-Boot+PG",held=1,states=[r[0] for r in rows],panel=panel())
    pause()
    repeated = child(second,new_at)
    check("same_boot_pending",not repeated["changed"] and detail()==rows and panel()==prior+1 and
          s.free(alive)=="released" and recheck(x.core(),key,None)=="verification" and detail()==rows,
          "real-Core+injected-Boot",pid=repeated["pid"])
    evidence_time = x.one("SELECT clock_timestamp()")
    assert recheck(x.core(),key,SAFE)=="PARTIAL"
    final = detail()
    last = final[2][1]
    until = last+timedelta(hours=12)
    check("first_actual_cancel",last>=evidence_time and last>rows[1][1] and final[0][3]==expiry
          and final[1]==rows[1] and final[3]==rows[3] and recheck(x.core(),key,SAFE)=="PARTIAL"
          and final==detail() and panel()==prior+1 and
          all(source_hold(db,u)==(until,False) for u in (source,visual)) and
          not protection(until-timedelta(microseconds=1),last,last)[0] and
          protection(until,last,last)[0] and not protection(until,last,last,occupied=True)[0],
          "PG+clock",protectedHours=12,shared=True)
    pause()
    check("boot_replay_fenced",not reconcile(x.core(),boot,start,{})["ready"] and
          not child(second,new_at)["changed"] and panel()==prior+1 and
          x.one("SELECT count(*) FROM studio.boot_log")==3,"injected-Boot+PG")
    after = x.submit(x.a,x.form(x.a))
    pause()
    again = child(second,new_at)
    check("post_boot",again["queue"]==[7] and after["number"]==7 and
          x.one("SELECT count(*) FROM studio.batches")==7 and
          x.one("SELECT count(*) FROM studio.queue_events WHERE event='accepted'")==7 and
          panel()==prior+1 and detail()==final and x.submit(x.b,fb)==b,"PG",pid=again["pid"])
    assert x.post(x.a,"cancel",dict(batch=after["batch"],request=str(uuid4())))[0]==200
    check("final_empty",not has_live_batch(db,users[0]) and not has_live_batch(db,users[1])
          and x.one("SELECT count(*) FROM studio.attempts WHERE NOT released")==0 and
          x.one("SELECT count(*) FROM studio.targets WHERE state='CANCELLED' AND boot_cancelled IS NOT NULL")==0
          and saved==registration() and s.action("analysis")=={"waiting":"empty"},"PG")
    x.finish()
