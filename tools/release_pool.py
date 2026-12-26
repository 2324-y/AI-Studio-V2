"""Bounded shared pool for an operator-pinned isolated station only."""
from pathlib import Path
import json
import shutil
import time

from capacity_preview import LIMIT, MARGIN, demand, check, _measure
from station_policy import digest, load
from barlink_studio.volume import require


TEMPORARY = 32 * 1024**3


def preview(snapshot):
    """What-if calculation only. A ledger never confers allocation rights."""
    return dict(_measure(snapshot, TEMPORARY), launch_authorized=False)


def charge(history, scope, actual, reservations, free, *, limit=LIMIT):
    """One envelope. Only matching, already materialised bytes satisfy a commitment."""
    check(type(history) is int and history >= 0 and limit in (LIMIT, TEMPORARY), "ledger")
    check(scope.keys() == demand(1, 1).keys(), "envelope")
    check(set(free) == set("CDEF") and set(actual) <= set(scope) | {"outside"}, "volume")
    check(set(reservations) == {"inputs", "films"}, "reservations")
    check(all(type(n) is int and n >= 0 for d in (scope, actual, reservations, free)
              for n in d.values()), "bytes")
    # Unclassified objects, old retries and partial writes are not credited.
    net = {k: max(0, n-actual.get(k, 0)) for k, n in scope.items()}
    overlap = max(0, reservations["inputs"]-net["parts"]-net["assembled"])
    overlap += max(0, reservations["films"]-net["films"])
    need = {d: 0 for d in free}
    for k, n in net.items():
        need[{"evidence": "E", "pg_including_wal": "D"}.get(k, "F")] += n
    need["F"] += overlap
    margin = {d: free[d]-MARGIN-n-(0 if d == "F" else net["exit"]) for d, n in need.items()}
    peak = history+sum(actual.values())+sum(need.values())
    return dict(peak=peak, spare=limit-peak, held=need, margin=margin, overlap=overlap,
                ok=peak <= limit and min(margin.values()) >= 0)


def authorise(policy, volume, run, now):
    check(policy["version"] == "shared/1" and policy["purpose"] == "RELEASE-02"
          and policy["monitor"] == run and policy["binding"] == volume.binding
          and volume.purpose == "test" and policy["limit"] == TEMPORARY
          and type(policy["expires"]) is int and now < policy["expires"]
          and policy["production"] is False and policy["unknown"] == [], "scope")


def attach(config, volume):
    """Called before opening the workbench. The owner supplied the ticket via private pipe."""
    evidence = Path(config["log"])
    runtime = evidence.parents[2]/"runtime"/"RELEASE-02"/config["monitor"]
    name = "shared.json"
    approval = config.get("pool_pin")
    if approval is None:
        check(not (runtime/name).exists(), "unbound pool")
        return
    slot = config["slot"]
    policy = load(runtime/name)
    owner_pin = digest(runtime/"operator.json")
    permit = load(runtime/"permit.json")
    ticket = load(runtime/(slot+".ticket"))
    operator = load(runtime/"operator.json")
    profile = load(runtime/"station.json")
    seal = evidence/"SEALED"
    group=config.get("group","Mix")
    expected_scope="RELEASE-02-6R4-20261223"
    if "window_pin" in config:
        from release_window import verify
        expected_scope=verify(runtime,profile,slot)["scope"]
    check(not seal.exists() and runtime.name == evidence.name == permit["run"] == ticket["run"]
          and runtime.resolve() == runtime and ticket["tag"] == slot and policy["slot_run"] == config["run"]
          and operator["profile"] == profile and profile["binding"] == volume.binding
          and operator["owner"][name] == approval == ticket["files"][name] == digest(runtime/name)
          and ticket["permit"] == operator["permit"] == digest(runtime/"permit.json")
          and digest(runtime/"operator.json") == owner_pin == load(runtime/"activation.json")["sha256"]
          and permit["scope"] == expected_scope and permit["version"] == "BOOT-R2/1"
          and permit["instance"] == config["instance"] and not config["production"]
          and permit["task"] == policy["task"] == load(evidence/"before.json")["task_sha256"]
          and policy["expires"] <= operator["until"] <= (permit["expires"]-621355968000000000)//10000000
          and policy["ledger"] == permit["files"]["history.json"] == digest(runtime/"history.json")
          and policy["contract"] == permit["files"]["external-k2.json"] == digest(runtime/"external-k2.json"),
          "allocation authority")
    authorise(policy, volume, evidence.name, time.time())
    history = load(runtime/"history.json")
    check(history["unknown"] == [] and history["total"] == sum(history["charges"].values())
          and history["monitor"] == runtime.name and history["total"] == policy["prior"], "history")
    check(policy["quantity"] == load(evidence/(group+".scope"))["quantity"]
          and digest(runtime/"station-inputs.json") == profile["inputs_sha"]
          and config["approved"] == load(runtime/"station-inputs.json"), "approved")
    scope = demand(policy["inputs"], policy["quantity"])
    check(policy["inputs"] == sum(row["size"] for row in config["approved"].values()), "sources")
    meter = evidence/config["instance"]/"footprint.jsonl"
    work = Path(config["work"])
    check(volume.root.parent.parent == work and work.parent.name == evidence.name, "work")

    def validate():
        authorise(policy, volume, evidence.name, time.time())
        check(not seal.exists() and not (runtime/"withdraw").exists()
              and not (evidence/"withdraw").exists() and digest(runtime/name) == approval
              and digest(runtime/"history.json") == policy["ledger"]
              and digest(runtime/"permit.json") == ticket["permit"]
              and digest(runtime/"operator.json") == owner_pin == load(runtime/"activation.json")["sha256"], "withdrawn")
        check(digest(runtime/"external-k2.json") == policy["contract"]
              and digest(runtime/"station.json") == operator["owner"]["station.json"], "changed")
    _bind(volume, evidence, slot, work, scope, history, policy, meter, validate)


def attach_closed(config, volume):
    from service_window import validated
    from manual_limits import storage
    evidence = Path(config["log"])
    runtime = Path(__file__).resolve().parents[2]
    work = Path(config["work"])
    slot = config["slot"]
    history = load(runtime/"history.json")
    policy = dict(ledger=config["ledger"])
    scope = demand(1024**3, 20)
    meter = evidence/config["instance"]/"footprint.jsonl"

    def validate():
        window = validated(config)
        check(time.time() < window.expires and config["profile"] == "closed/1"
              and volume.purpose == "test" and config["binding"] == volume.binding
              and config["monitor"] == runtime.name == evidence.name
              and work == volume.root.parent.parent and work.parent.name == storage(evidence)["id"]
              and runtime.parent.name == "RELEASE-03" and not (runtime/"withdraw").exists()
              and history["total"] == history["previous"]+history["extra"]
              and digest(runtime/"history.json") == policy["ledger"]
              and load(evidence/(slot+".grant"))["ledger"] == policy["ledger"], "本轮容量凭据失效")

    validate()
    _bind(volume, evidence, slot, work, scope, history, policy, meter, validate)


def _bind(volume, evidence, slot, work, scope, history, policy, meter, validate):
    def enforce(db, reserved, extra, kind):
        try:
            validate()
            with meter.open("rb") as f:
                f.seek(max(0, f.seek(0, 2)-4096))
                sample = json.loads(f.read().splitlines()[-1])
            check(sample["tag"] == slot and 0 <= time.time()-sample["utc"] < 15
                  and sample["virtualFree"] >= MARGIN+scope["pg_including_wal"]
                  and 0 < sample["wal"] <= sample["pg"] <= scope["pg_including_wal"], "pg")
            actual = dict(pg_including_wal=sample["pg"], evidence=sample["evidence"], outside=0)
            # The Core is the only writer of reservations, under the volume advisory lock.
            rows = db.execute("""SELECT o.key,CASE WHEN o.position=-1 THEN 'assembled' ELSE 'parts' END,
                    o.bytes FROM studio.objects o JOIN studio.uploads u ON u.id=o.upload_id
                    WHERE u.volume_id=%s AND o.state='VALID' AND o.exited
                    UNION ALL SELECT id,'films',(entity->>'size')::bigint FROM studio.candidates
                    WHERE volume_id=%s AND entity IS NOT NULL AND reserved=0""",
                              (volume.volume_id,volume.volume_id)).fetchall()
            known = {uid.hex: (bucket,n) for uid,bucket,n in rows}
            check(len(known)==len(rows), "duplicate")
            for path in volume.root.iterdir():
                st = path.lstat()
                check(not st.st_file_attributes & 1024 and st.st_nlink == 1, "alias")
                category, n = known.get(path.name, ("outside",st.st_size))
                check(n == st.st_size, "changed")
                actual[category] = actual.get(category,0)+n
            # Exit, client, scratch and evidence envelopes remain booked in full.
            # Charge anything outside those caps conservatively.
            actual["outside"] += max(0, sample["archive"]-scope["saved"])
            scratch = sum(x.lstat().st_size for x in (work/"scratch").iterdir())
            actual["outside"] += max(0, scratch-scope["raw_cache"]-scope["intermediate"])
            # Other work directories are charged to the client temporary envelope.
            actual["outside"] += max(0, sample["work"]-scope["client_temp"]-scratch
                                     -sum(actual.get(k, 0) for k in ("parts","assembled","films")))
            free = {d:shutil.disk_usage(d+":/").free for d in "CDEF"}
            request = dict(reserved)
            request[kind] += extra
            result = charge(history["total"],scope,actual,request,free,limit=TEMPORARY)
            tx = db.execute("SELECT txid_current()").fetchone()[0]
            with (evidence/(slot+".allocations")).open("a",encoding="utf8") as f:
                print(json.dumps(dict(tx=tx,kind=kind,extra=extra,actual=actual,free=free,
                      reserved=reserved,issued=request,result=result,ledger=policy["ledger"])),file=f)
            require(result["ok"], "space")
        except (OSError, KeyError, ValueError, TypeError, IndexError):
            require(False, "space")
    object.__setattr__(volume, "allocation_gate", enforce)
