"""Release isolation only. Default profiles and production obtain no extra time."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
from operator_console import check, load
import hashlib
import math
import time

ZONE = timezone(timedelta(hours=8))
POOL = "247cc4561ac4fa69daae7bdf620a035a4b8e3b20293893f0712a595bc988948f"


def plan(group):
    check(group in ("Mix","A","B"), "不存在该组")
    day,host,total,voices,items,size = {
        "Mix": (23,720,1200,3,6,None),
        "A": (24,2400,3150,1,101,965112607),
        "B": (24,3000,3750,20,120,969262243),
    }[group]
    def at(h,m=0):
        return int(datetime(2026,12,day,h,m,tzinfo=ZONE).timestamp())
    return dict(group=group,scope=f"RELEASE-02-6R5-202612{day}-{group}",host=host,total=total,
                regular=total-300,side=None if day==23 else 450,opens=at(9),stop=at(18),
                expires=at(18,15),reserve=300,outer=30,drain=120,compute=90,unit=120,
                targets=3 if day==23 else 20,voices=voices,items=items,size=size,pool=POOL)


def admit(p, now, spent, side, seconds, resident, cleanup=False):
    check(p==plan(p["group"]) and type(seconds) is int and 15<=seconds<=(p["host"] if resident else 120)
          and (not resident or not cleanup) and 0<=side<=spent and p["opens"]<=now, "授权范围或已用额度异常")
    remaining = dict(budget=(p["total"] if cleanup else p["regular"])-spent,
                     business=(p["expires"] if cleanup else p["stop"])-now,
                     authorization=p["expires"]-now-(0 if cleanup else p["reserve"]))
    if p["side"] is not None and not (resident or cleanup):
        remaining["side"]=p["side"]-side
    earliest=min(remaining,key=remaining.get)
    check(remaining[earliest]>seconds+1,"不足以完成作业和收尾 "+earliest)
    return dict(remaining=remaining,first=earliest,slot=seconds,dispatch=seconds-150 if resident else None)


class Lease:
    """A stalled stage cannot be kept alive by polling, replays or a time adjustment."""
    def __init__(self, identity, start, wall, seconds):
        self.identity=identity
        self.last,self.wall=start,wall
        self.end=start+seconds
        self.progress=start+120
        self.seen=set()
        self.dead=False

    def observe(self, identity, tick, utc, active, token=None):
        try:
            check(not self.dead and active is True and identity==self.identity, "失权或代际改变")
            check(self.last<=tick and self.wall<=utc and math.isfinite(utc), "时钟回退")
            check(tick<self.end and tick<self.progress, "已到绝对期限或无进展")
            self.last,self.wall=tick,utc
            if token and token not in self.seen:
                self.seen.add(token)
                self.progress=min(self.end,tick+120)
            return min(self.end,self.progress)-tick
        except Exception:
            self.dead=True
            raise


def pin(path):
    check(path.resolve()==path and path.is_file() and path.stat().st_nlink==1,"登记对象无效")
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def registered(root):
    info=load(root/"instance.json")
    p=plan(info["group"])
    check(info["version"]=="isolated/5" and info["scope"]==p["scope"] and info["run"]==root.name
          and info["purpose"]=="test" and info["production"] is False and info["office"] is False,
          "实验登记不符")
    return p


def binding(root,cfg,policy):
    p=registered(root)
    e=root.parents[2]/"evidence"/"RELEASE-02"/root.name
    group=p["group"]
    permit=load(root/"permit.json")
    scope=load(e/(group+".scope"))
    registry=load(root/"station-inputs.json")
    seq=scope["sequence"]
    check(scope["pool"]==POOL and scope["group"]==group and scope["quantity"]==p["targets"]
          and scope["total"]==sum(r["size"] for r in registry.values()) and scope["total"]==(p["size"] or scope["total"])
          and scope["registry"]==cfg["inputs_sha"]==pin(root/"station-inputs.json")
          and scope["sources"]==list(registry) and len(registry)==len(seq)==p["items"]==len(set(seq))
          and seq[:p["voices"]]==list(range(-1,-1-p["voices"],-1))
          and all(v["role"]==("NARRATION" if n<0 else "VISUAL") for v,n in zip(registry.values(),seq))
          and cfg["seconds"]<=p["host"] and (group=="Mix" or cfg["seconds"]==p["host"]),
          "目标、旁白或素材摘要异常")
    check(permit["scope"]==p["scope"] and permit["budget"]==p["total"] and permit["ceiling"]==p["regular"]
          and permit["task"]==scope["approval"] and permit["files"]["authority.json"]==pin(root/"authority.json")
          and permit["files"]["instance.json"]==pin(root/"instance.json") and policy["until"]==p["expires"]
          and load(e/"fixture.json")["uid"]==cfg["run"], "授权范围异常")
    return dict(group=group,monitor=root.name,generation=cfg["run"],instance=cfg["instance"],
                volume=cfg["volume"],binding=cfg["binding"],version=policy["code"],boot=pin(root/"permit.json"),
                proof=pin(e/"lock.json"),scope=pin(e/(group+".scope")),ledger=pin(root/"history.json"),
                owner=pin(root/"operator.json"),grant=pin(root/"authority.json"),expiry=p["expires"],
                save=load(e/"root-id.json")[2],pg=pin(e/"fixture.json"),slot="pg2")


def verify(root,cfg,slot=None):
    e=root.parents[2]/"evidence"/"RELEASE-02"/root.name
    p=registered(root)
    authentication(root)
    grant=load(root/"authority.json")
    policy=load(root/"operator.json")
    seal=load(root/"activation.json")
    now=time.time()
    check(grant["plan"]==p and grant["run"]==root.name and grant["code"]==policy["code"]
          and p["opens"]<=grant["issued"]<=now<p["stop"] and cfg==policy["profile"]
          and grant["ledger"]==pin(root/"history.json") and grant["manifest"]==pin(e/(p["group"]+".scope"))
          and not any(f.exists() for f in (e/"SEALED",e/"withdraw",root/"withdraw"))
          and seal["binding"]==binding(root,cfg,policy), "授权缺失、过期或已撤销")
    if slot is not None:
        started=load(e/"Gate1.started")
        ticket=load(root/(slot+".ticket"))
        check(slot==started["tag"]==seal["binding"]["slot"] and started["limit"]==cfg["seconds"]
              and ticket["files"]["activation.json"]==pin(root/"activation.json")
              and ticket["files"]["authority.json"]==pin(root/"authority.json")
              and ticket["lock"]==seal["binding"]["proof"] and ticket["tag"]==slot
              and ticket["permit"]==seal["binding"]["boot"] and load(e/(slot+".cap"))["resident"]
              and 0<=now-started["at"]/1e9<cfg["seconds"],"票据重用或宿主到期")
    return p

def authentication(root):
    """User DPAPI, no exported key. The local administrator issues once per private run."""
    import ctypes
    from ctypes import wintypes as w
    class Blob(ctypes.Structure):
        _fields_=[("length",w.DWORD),("address",ctypes.c_void_p)]
    raw=(root/"authority.bin").read_bytes()
    buf=ctypes.create_string_buffer(raw)
    data=Blob(len(raw),ctypes.cast(buf,ctypes.c_void_p))
    out=Blob()
    check(ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(data),None,None,None,None,1,
          ctypes.byref(out)),"无法核对本机授权")
    try:
        check(ctypes.string_at(out.address,out.length)==bytes.fromhex(pin(root/"authority.json")),
              "授权摘要不符")
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(out.address))
