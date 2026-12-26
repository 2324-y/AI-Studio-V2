"""B. Real PG, small files and HTTP workers. Delivery and observer signals are fixtures."""

import json
import time
from dataclasses import replace
from uuid import UUID, uuid4

from barlink_studio.closure import cancel
from barlink_studio.recovery import effect_allowed
from barlink_studio.workers.window import LeaseWindow
from queue_engine import Engine, SAFE, stamp
from queue_fixture import Lab, duel, hold
from storage_fixture import outcome

HEAD = "ORDER BY number LIMIT 1 FOR UPDATE"
OWNER = "AND owner_id=%s FOR UPDATE"
FINAL = "FROM studio.batches WHERE id=%s FOR UPDATE"
INSTANCE = "pg_advisory_xact_lock"


def exercise(config, connect, db, vol, check, close, directory, evidence, record):
    x = Lab(config, connect, db, vol, check, close, directory)
    s = Engine(x)
    clock = time.monotonic()

    def step(key, ok, **details):
        check("demo_"+key, ok, "demo-PG", elapsed=round((time.monotonic()-clock)*1000), **details)

    def view(who, row):
        code, state = x.post(who, "status", dict(batch=row["batch"]))
        assert code == 200
        return state

    def stop(who, row):
        obj = dict(batch=row["batch"], request=str(uuid4()))
        ref = x.post(who, "cancel", obj)
        assert ref[0] == 200 and x.post(who, "cancel", obj) == ref

    def pair(key, jobs, markers, expected=("ok", "ok")):
        return duel(connect, close, db, check, key, jobs, markers, list(expected))

    form = x.form(x.a, 2)
    a = x.submit(x.a, form)
    mid = x.new()
    m = x.submit(mid, x.form(mid))
    b = x.submit(x.b, x.form(x.b))
    step("accepted", [a["number"], m["number"], b["number"]] == [1,2,3] and
         view(x.b,b)["position"] == 3, first=1, middle=2, second=3, position=3)
    step("replayed", x.submit(x.a, form) == a, first=1)
    stop(mid,m)
    step("middle", view(mid,m)["state"] == "CANCELLED" and view(x.b,b)["position"] == 2,
         middle=2, second=3, position=2)
    denied = [x.post(w, op, dict(batch=a["batch"], **ext))[0] for w in (x.b,x.admin)
              for op,ext in [("status",{}),("cancel",dict(request=str(uuid4())))]]
    code, report = x.post(x.admin, "overview", {})
    check("redaction", denied == [403]*4 and code == 200 and report["tasks"] and
          all(set(t) == {"group","batch_state","stage","state","progress","occupied"}
              for t in report["tasks"]) and a["batch"] not in json.dumps(report) and
          x.post(x.a, "overview", {})[0] == 403, denied=denied)

    who = s.who("analysis")
    msg = dict(instance=str(who),role="analysis",op="claim",data=dict(request=str(uuid4())))
    def call(body, host="127.0.0.1", key=s.keys[who][1]):
        return s.api.handle(host,key,json.dumps(body).encode())[0]
    negative = [call(msg, "192.0.2.1"),call(msg,key=""),call(dict(msg,role="render")),
                call(dict(msg,instance=str(s.who("render"))))]
    negative.extend(call(dict(msg,op=bad)) for bad in ("publish","sql","path","quota","state","charge","delete"))
    negative.extend(call(dict(msg,data=dict(msg["data"],**{k:"x"}))) for k in ("path","sql","slots"))
    check("closed_worker", all(400<=c<500 for c in negative) and
          x.one("SELECT count(*) FROM studio.attempts")==0, "contract", denied=len(negative))

    # Hold the first row with an independent session. No bypass to the next account.
    wait = hold(db,connect,close,check,"locked_head",
                "SELECT id FROM studio.batches WHERE number=1 FOR UPDATE",
                lambda c:s.action("render",factory=c), HEAD)
    check("no_bypass", wait == {"waiting":"dependency"}, "PG")
    check("pending_cannot_seal",s.close(a)=="work_pending" and s.close(b)=="work_pending","PG")
    with s.server():
        for role in ("analysis","music","render"):
            with s.child(role) as (proc,out):
                grant = dict(out,batch=a["batch"])
                check("process_"+role, proc.poll()==0 and out["duplicate"] and out["no_driver"] and
                      s.free(grant)=="released", "loopback", pid=proc.pid, version=out["version"])
        step("first_confirmed", s.confirm(a,1)=="VERIFIED" and view(x.b,b)["waiting"]=="earlier_batch",
             first=1, second=3, confirmed=1, waiting="earlier_batch")
        with s.writing_child(vol,record) as (p,out,file_key):
            old = dict(out,batch=a["batch"])
            task,lease = db.execute("""UPDATE studio.attempts SET until_at=clock_timestamp()-interval '1 second'
                        WHERE id=%s RETURNING task_id,lease""",(out["attempt"],)).fetchone()
            old.update(task=str(task),lease=str(lease))
            late = stamp(old,result="ok",evidence=s.proof)
            check("REG-02", p.poll() is None and outcome(lambda:s.action("render","finish",late))[0]=="stale"
                  and s.free(old,False)=="held" and "waiting" in s.action("render",index=1)
                  and "waiting" in s.action("analysis") and s.close(a)=="resource_held"
                  and x.one("SELECT count(*) FROM studio.attempts WHERE NOT released")==1,
                  "real-child+PG+expiry-fixture", pid=p.pid, held=1)
            with x.core().transaction() as (conn,mode):
                out_id = UUID(out["attempt"])
                check("live_writer_blocked",not effect_allowed(x.core(),conn,mode,"delete",out_id) and
                      not effect_allowed(x.core(),conn,mode,"charge",out_id),
                      "real-F+child+PG", bytes=12)
            with vol.target(file_key) as path:
                try:
                    with path.open("xb"):
                        raise AssertionError("collision")
                except FileExistsError:
                    assert path.read_bytes()==b"synthetic-v1"
        assert p.poll()==0
        step("retry", s.free(old)=="released" and view(x.a,a)["waiting"]=="retry" and
             "waiting" in s.action("analysis"), first=1, second=3, waiting="retry")
        db.execute("UPDATE studio.stages SET retry_at=clock_timestamp() WHERE id=%s",(task,))
        grants = pair("competing_takeover",
                      [lambda c:s.action("render",index=1,factory=c),
                       lambda c:s.action("render","finish",late,factory=c)], [HEAD]*2, ["ok","stale"])
        g = grants[0]
        check("replaced", g["version"]==2 and g["task"]==old["task"] and g["attempt"]!=old["attempt"]
              and outcome(lambda:s.action("render","heartbeat",stamp(g)))[0]=="stale","PG")
        s.complete("render",g,index=1)
    check("owner_progress",all(all(item["stages"][role]==dict(state="DONE",progress=100)
          for role in ("analysis","music","render")) for item in view(x.a,a)["targets"]),"WSGI-PG")
    step("before_close", s.confirm(a,2,2)=="VERIFIED" and "waiting" in s.action("analysis"),
         first=1, second=3, confirmed=2, waiting="closure")
    for flag in vars(SAFE):
        assert s.close(a,replace(SAFE,**{flag:False}))=="isolation_unknown"
    check("isolation", s.close(a,None)=="isolation_unknown", "fact-fixture", missing=6)
    closed = pair("duplicate_closure",[lambda c:s.close(a,factory=c)]*2,[FINAL]*2)
    step("closed", closed==["COMPLETE"]*2 and x.one(
        "SELECT count(*) FROM studio.queue_events WHERE batch_id=%s AND event='closed'",a["batch"])==1
        and view(x.b,b)["position"]==1, first=1, second=3, position=1)
    req = dict(request=str(uuid4()))
    got = pair("duplicate_claim",[lambda c:s.action("analysis",data=req,factory=c)]*2,[INSTANCE]*2)
    grant = got[0]
    step("next", grant==got[1] and grant["batch"]==b["batch"] and
         x.one("SELECT count(*) FROM studio.attempts WHERE NOT released")==1, second=3, version=1)
    fresh = x.submit(x.a,x.form(x.a))
    step("again", fresh["number"]==4 and view(x.a,fresh)["position"]==2, first=4, position=2)

    def until():
        return x.one("SELECT until_at FROM studio.attempts WHERE id=%s",grant["attempt"])
    before = until()
    assert s.action("analysis","heartbeat",stamp(grant))["alive"]
    check("heartbeat", until()==before and outcome(lambda:s.action(
          "analysis","progress",stamp(grant,progress=10,evidence=str(uuid4()))))[0]=="forbidden",
          "PG", renewed=False)
    progress = stamp(grant,progress=20,evidence=s.proof)
    ack = s.action("analysis","progress",progress)
    after = until()
    window = LeaseWindow.start(0,grant,90)
    stale = LeaseWindow.start(0,grant,90)
    check("lost_progress", before<after and stale.active(14) and not stale.active(15)
          and not stale.confirm(5,16,ack) and window.confirm(5,6,ack)
          and s.action("analysis","progress",progress)==ack and after==until()
          and not window.confirm(9,10,ack) and not window.active(20)
          and outcome(lambda:s.action("analysis","progress",dict(progress,progress=30)))[0]=="conflict",
          "PG+clock", lostDeadline=15, confirmedDeadline=20)
    result = stamp(grant,result="ok",evidence=s.proof)
    pair("cancel_first",[lambda c:cancel(x.core(c),x.b[0],b["batch"],str(uuid4())),
                         lambda c:s.action("analysis","finish",result,factory=c)],
         [OWNER,HEAD],["ok","stale"])
    check("stopping", view(x.b,b)["state"]=="CANCELLING" and s.close(b)=="resource_held"
          and s.action("analysis")=={"waiting":"head"} and s.free(grant)=="released"
          and s.close(b)=="CANCELLED" and outcome(lambda:s.action("analysis","finish",result))[0]=="stale","PG")

    g = s.action("analysis")
    op = stamp(g,progress=60,evidence=s.proof)
    late = hold(db,connect,close,check,"renew_blocked",
                f"""UPDATE studio.attempts SET until_at=clock_timestamp()+interval '350 milliseconds'
                    WHERE id='{g['attempt']}'""",
                lambda c:outcome(lambda:s.action("analysis","progress",op,factory=c)),
                "FOR UPDATE OF s,a",delay=.48)
    check("expired_after_lock",late[0]=="stale" and s.free(g)=="released" and
          x.one("SELECT progress FROM studio.stages WHERE id=%s",g["task"])==0,"PG")
    db.execute("UPDATE studio.stages SET retry_at=clock_timestamp() WHERE id=%s",(g["task"],))
    g = s.action("analysis")
    failed = s.action("analysis","finish",stamp(g,result="failed",evidence=s.proof))
    check("bounded", g["version"]==2 and failed["recorded"]=="FAILED" and
          s.free(g)=="released" and s.close(fresh)=="FAILED","PG")

    running = x.submit(x.b,x.form(x.b,4))
    s.complete("analysis")
    s.complete("music")
    slots = [s.action("render",index=i) for i in range(3)]
    check("slots",len({r["task"] for r in slots})==3 and s.action("render",index=3)=={"waiting":"capacity"},
          "simulated-slots", parallel=3)
    s.complete("render",slots[0])
    assert s.confirm(running,1)=="VERIFIED"
    expiry = x.one("SELECT original_expiry FROM studio.targets WHERE batch_id=%s AND ordinal=1",running["batch"])
    finish = stamp(slots[1],result="ok",evidence=s.proof)
    race = pair("finish_first",[lambda c:s.action("render","finish",finish,1,c),
                lambda c:cancel(x.core(c),x.b[0],running["batch"],str(uuid4()))],[HEAD,OWNER])
    check("sealed_result",s.action("render","finish",finish,1)==race[0] and
          outcome(lambda:s.confirm(running,2))[0]=="closed" and
          all(s.free(r)=="released" for r in slots[1:]) and s.close(running)=="PARTIAL"
          and x.one("SELECT original_expiry FROM studio.targets WHERE batch_id=%s AND ordinal=1",
                    running["batch"])==expiry, "PG+facts")
    for count in (19,0):
        row = x.submit(x.a,x.form(x.a,20))
        bid = row["batch"]
        db.execute("UPDATE studio.batches SET state='RUNNING' WHERE id=%s",(bid,))
        db.execute("""UPDATE studio.stages SET state=CASE WHEN ordinal>%s THEN 'FAILED' ELSE 'DONE' END,
                      version=1 WHERE batch_id=%s""",(count,bid))
        db.execute("UPDATE studio.targets SET state='READY' WHERE batch_id=%s AND ordinal<=%s",(bid,count))
        for number in range(1,count+1):
            assert s.confirm(row,number)=="VERIFIED"
        def facts():
            return db.execute("""SELECT registration,original_expiry FROM studio.targets
                         WHERE batch_id=%s AND state='VERIFIED' ORDER BY ordinal""",(bid,)).fetchall()
        saved = facts()
        check("safe_"+str(count), s.close(row,replace(SAFE,external=False))=="isolation_unknown"
              and s.close(row)==("PARTIAL" if count else "FAILED") and
              len(saved)==count and saved==facts() and x.one("""SELECT count(*) FROM studio.queue_events
                 WHERE batch_id=%s AND event='exception'""",bid)==20-count and
              outcome(lambda:s.confirm(row,20))[0]=="closed" and s.action("analysis")=={"waiting":"empty"},
              "fact-fixture",confirmed=count,exceptions=20-count,billing="independent-only")
    check("trace_join",x.one("""SELECT count(DISTINCT e.attempt_id)
              FROM studio.queue_events e JOIN studio.batches b ON b.id=e.batch_id
              JOIN studio.input_refs i ON b.draft_id=i.draft_id
              WHERE e.event='claimed' AND e.task_id IS NOT NULL AND e.module_name='queue'
              AND e.trace_id IS NOT NULL AND i.asset_id IS NOT NULL""")==
          x.one("SELECT count(*) FROM studio.attempts") and
          x.one("SELECT count(*) FROM studio.queue_events WHERE event='verified' AND artifact_id IS NULL")==0,"PG")
    x.finish()
