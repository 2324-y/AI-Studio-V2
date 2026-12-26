"""R3 preparation. Pure plans and validation of separately supplied trusted observations.
No creation, secret reads, provisioning, service control or network activation."""
import re
import hashlib
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID
from barlink_studio.host_checks import require
from barlink_studio.storage_db import TENTH
from barlink_studio.volume import Volume, fingerprint
from capacity_preview import _measure, integer, MARGIN
from service_window import Window
from office_group import pin, routes

IMAGE = "sha256:81e77a4833487b8132fe4b00bedd39dc3f74b8641e387f19312a48f7de218c2e"
ROLES = ("studio_auth", "studio_reader", "studio_migrate")
ACTIONS = {"预检":"check", "状态":"status", "启动":"start", "停止":"stop", "恢复":"recover"}


def principal_map(config):
    roles = config["principal_pins"]
    require(set(roles)=={"admin","runtime"} and all(pin(p) for p in roles.values())
            and len(set(roles.values()))==2, "管理员和业务身份必须分别核准")
    refs = {r:"vault://"+config["namespace"]+"/"+r for r in ROLES}
    require(refs==config["refs"],"禁止明文、旧实例或共用凭据")
    return {"runtime": {"studio_auth":refs["studio_auth"]},
            "audit": {"studio_reader":refs["studio_reader"]},
            "install": {"studio_migrate":refs["studio_migrate"]}}


def pg16(config):
    # Infrastructure namespace and the DatabaseConfig.instance field are distinct.
    tag = config["namespace"]
    name = config["database"]
    require(re.fullmatch("blv2-prod-[a-f0-9]{16}",tag) and re.fullmatch("bl01_[a-f0-9]{24}",name)
            and config["image"]==IMAGE and pin(config["context_pin"]), "实例或镜像登记错误")
    return dict(name=tag+"-pg", network=tag+"-internal", internal=True, published_ports=[],
                volume=tag+"-data", target="/var/lib/postgresql/data", database=name,
                cluster_name=name, major=16, schema=10, schema_hash=TENTH, image=IMAGE,
                user="postgres", readonly_root=True, pull="never", restart="no", drop=["ALL"],
                no_new_privileges=True, memory_mib=512, memory_swap_mib=512, cpu="0.5",
                pids=72, shm_mib=32, stop_signal="SIGINT", sql_transport="private-loopback/1",
                credential_refs=principal_map(config))


def inspect_pg(config, snapshot, prior, *, initial):
    spec=pg16(config)
    require(type(initial) is bool and snapshot["engine_ready"] is True and
            snapshot["context_pin"]==config["context_pin"] and snapshot["image"]==IMAGE,
            "PG16 后端未核实")
    for field in ("name","database","volume","network"):
        require(spec[field] not in prior[field], "不得接管隔离资源")
    if initial:
        require(snapshot["collisions"]==[] and snapshot["new_volume"] is True
                and snapshot["new_network"] is True, "实例须从独立空卷登记")
    else:
        require(snapshot["deployment"]==spec and snapshot["identity"]==config["pg_identity"]
                and pin(snapshot["identity"]) and snapshot["schema_hash"]==TENTH
                and snapshot["role_isolation"] is True and snapshot["ready"] is True,
                "数据库版本、资源身份或角色不符")
    return spec


def registered_volume(config, forbidden):
    """Build a native descriptor only. The caller still calls verify and bound at the live fence."""
    m=config["media"]
    key=UUID(m["id"])
    root=Path(m["root"])
    require(key.int and str(key)==m["id"] and root.is_absolute() and root.parent==Path(root.anchor)
            and root.anchor.upper()=="F:\\" and fingerprint(m["fs"])==m["device"]
            and all(type(i) is int and i>=0 for i in (m["fs"]["disk"],config["system_disk"],config["workspace_disk"]))
            and root.name=="Barlink-Media-"+key.hex and m["purpose"]=="media"
            and pin(m["binding"]) and m["marker"] and m["root_id"]
            and m["fs"]["disk"]!=config["system_disk"]
            and m["fs"]["disk"]!=config["workspace_disk"], "正式媒体卷错误")
    vol=Volume(key,root,m["fs"],m["device"],m["root_id"],m["marker"],"media")
    require(vol.binding==m["binding"] and vol.binding not in forbidden["bindings"]
            and m["id"] not in forbidden["volume_ids"] and m["root_id"] not in forbidden["roots"],
            "媒体卷身份不符或复用了旧卷")
    return vol


def capacity(ledger, config, binding, *, now, extra=0, kind="inputs", reserved=None):
    """Single filesystem accounting. One approved ledger, never the trial pool by default."""
    from datetime import datetime
    policy=config["pool_bytes"]
    snap=datetime.fromisoformat(ledger["asof"])
    require(integer(policy) and policy>0 and ledger["binding"]==binding==config["media"]["binding"]
            and snap.utcoffset() is not None and 0<=now-snap.timestamp()<15 and ledger["unknown"]==[]
            and ledger["inputs"]==2**30 and ledger["targets"]==20, "容量依据不完整")
    require(integer(extra) and kind in ("inputs","films"), "增量无效")
    reserve=ledger["reserved"]
    if reserved is not None:
        require(reserve=={"uploads":reserved["inputs"],"candidates":reserved["films"]},
                "须使用当前卷锁内的预留")
    require(set(reserve)=={"uploads","candidates"} and all(integer(n) for n in reserve.values()),
            "原始预留依据无效")
    current=dict(reserve)
    current["uploads" if kind=="inputs" else "candidates"]+=extra
    result=_measure(dict(ledger,reserved=current),limit=policy,cache_mib=config.get("cache_mib",1344))
    require(result["status"]=="PASS" and min(result["margin"].values())>=0
            and result["db_margin"]>=0 and min(ledger["volumes"].values())>=MARGIN, "容量不足")
    return result


def attach_capacity(volume, config, read_current, authorized, record):
    """For capacity.pool under its own transaction and volume lock. No parallel ledger."""
    require(type(volume) is Volume and volume.purpose=="media" and volume.binding==config["media"]["binding"]
            and getattr(volume,"allocation_gate",None) is None, "拒绝重复绑定")
    def allocate(db, reserved, extra, kind):
        require(authorized() is True, "运行授权已撤销")
        volume.bound(db)
        ledger=read_current(db,volume)
        measured=capacity(ledger,config,volume.binding,now=time.time(),extra=extra,kind=kind,reserved=reserved)
        require(record(db,measured) is True and authorized() is True,"容量留证未确认")
    object.__setattr__(volume,"allocation_gate",allocate)


@dataclass(frozen=True)
class Operation:
    action: str
    window: Window | None
    stop_admission: bool
    offline_recovery: bool
    start_authorized: bool = False


def proposed_action(command, config, grant, state, *, now):
    """Bind the original Chinese verbs to decisions, never issue or consume a permit here."""
    verb=ACTIONS[command]
    require(config["profile"]=="registered-plan/1" and config["enabled"] is False
            and config["production"] is False and config["K2"]=="pending", "只接受离线规划")
    require(state["admin"]==config["principal_pins"]["admin"] and pin(state["admin"])
            and state["deployment"]==config["namespace"], "管理员或目标不符")
    # Status and stop must remain available even when no new launch is admissible.
    if verb in ("status","check","stop"):
        if verb=="stop":
            require(state["active"] is True and state["expected_epoch"]==state["epoch"]
                    and state["epoch"] and state["expected_pid"]==state["pid"]
                    and type(state["pid"]) is int and state["pid"]>0, "停机目标未核实")
        return Operation(verb,None,verb=="stop",False)
    require(state["active"] is False and state["exclusive"] is True and state["tree_zero"] is True
            and state["abnormal"] is (verb=="recover") and state["reconciled"] is True
            and state["unresolved_publish"]==0 and state["old_grants"]==0, "先对账旧执行与发布边界")
    require(grant["action"]==verb and grant["used"] is False and grant["revoked"] is False
            and grant["deployment"]==config["namespace"] and grant["binding"]==config["media"]["binding"]
            and grant["boot"]==state["boot"] and pin(grant["boot"])
            and grant["version"]=="BOOT-R2/1" and grant["epoch"]!=state["epoch"]
            and grant["epoch"] and state["runtime"]==config["principal_pins"]["runtime"]
            and grant["release"]==state["release"]==config["release"] and pin(grant["release"]),
            "启动身份不符")
    cap=grant["seconds"]
    require(type(cap) is int and 240<=cap and cap*1000<0xffffffff
            and type(grant["reserve"]) is int and grant["reserve"]>=300
            and integer(grant["spent"]) and integer(grant["budget"])
            and grant["spent"]+cap+grant["reserve"]<=grant["budget"]
            and grant["since"]<=now and now+cap<grant["until"],"授权不足")
    # Same safety deductions as the accepted manual limits, with no automatic calendar.
    return Operation(verb,Window(now,now+cap-168,now+cap-48,120),False,verb=="recover")


def deployment(config,site):
    require(set(config)=={"profile","enabled","production","K2","namespace","database","release",
            "image","context_pin","principal_pins","refs","pg_identity","media","system_disk",
            "workspace_disk","pool_bytes","tree_mib","cache_mib","channels","render_lease"},
            "未知配置，不能混入旧测试开关、账号或素材登记")
    require(config["profile"]=="registered-plan/1" and config["enabled"] is site["enabled"] is False
            and config["production"] is False and config["K2"]=="pending"
            and type(config["channels"]) is int and config["channels"]==1
            and config["tree_mib"]==2048 and config["cache_mib"]==1344
            and config["render_lease"]==50 and pin(config["release"]) and integer(config["pool_bytes"])
            and config["pool_bytes"]>0,"只允许禁用配置并保留资源上限")
    require(pin(config["pg_identity"]) and pin(config["media"]["binding"])
            and config["media"]["purpose"]=="media","缺少正式登记标识")
    plan,peers,rule=routes(site)
    return dict(sql=pg16(config),interfaces=plan,peers=peers,desired_rule=rule,launch_authorized=False)

def preflight(config,site,state,forbidden,readings,command,grant,*,now):
    """Join independent observations for an existing registered instance. No IO or start."""
    operation=proposed_action(command,config,grant,state,now=now)
    if operation.action in ("stop","status"):
        return dict(operation=operation,launch_authorized=False)
    plan=deployment(config,site)
    vol=registered_volume(config,forbidden)
    pg=inspect_pg(config,readings["postgres"],forbidden,initial=False)
    require(pg==plan["sql"] and readings["volume_identity"]==vol.identity
            and readings["volume_binding"]==vol.binding and readings["root_id"]==vol.root_id
            and readings["db_volume_binding"]==vol.binding and readings["marker_valid"] is True,
            "现场库卷与登记不一致")
    require(state["release"]==config["release"] and state["boot"]==readings["boot"]
            and pin(state["boot"]) and state["runtime"]==config["principal_pins"]["runtime"]
            and readings["old_processes"]==[] and readings["unresolved"]==[]
            and 0<=now-readings["at"]<15, "旧实例、身份或现场时效不符")
    report=capacity(readings["ledger"],config,vol.binding,now=now,reserved=readings["reserved"])
    return dict(operation=operation,plan=plan,capacity=report,launch_authorized=False)


ACCEPTANCE="registered-acceptance/1"


def approved_volume(plan,forbidden,paths,run,owners,active,read_current,record,*,directory=False):
    """Join the native media descriptor to private registry and cache identities."""
    from barlink_studio.volume import MediaAuthority
    vol=registered_volume(plan,forbidden)
    permitted=frozenset(UUID(v) for v in owners)
    require(len(permitted)==len(owners) and callable(read_current) and callable(record),
            "受限验收账号或容量记录未核实")
    authority=MediaAuthority(plan["database"],UUID(run),vol.binding,paths["marker_id"],
        Path(paths["cache"]),paths["cache_id"],Path(paths["journal"]),paths["journal_id"],
        plan["release"],active,permitted,directory)
    object.__setattr__(vol,"_media",authority)
    vol.authority()
    attach_capacity(vol,plan,read_current,active,record)
    return vol


def scoped_window(config,clock=time.time):
    """Only a supervisor-authenticated, separately authorized restricted deployment.
    The disabled proposal is never an activation document or a credential.
    """
    import json
    from service_window import digest
    from office_group import unique
    data=config["registration"]
    plan=data["plan"]
    require(config["profile"]==ACCEPTANCE and config["production"] is False
        and config["K2"]=="pending" and config["approved"] is None and config.get("relay") is False
        and config.get("site") is None and not set(config).intersection(("run_cap","pool_pin",
        "window_pin","video_limits","pause_encoder","deny_output","single_trial","group")),
        "运行模式包含未知试验开关")
    base=Path(config["log"])
    slot=config["slot"]
    require(base.name==config["monitor"] and base.is_absolute() and base.resolve()==base
        and base.parent.name=="RELEASE-03" and re.fullmatch("pg[0-9]+",slot)
        and not any((base/f).exists() for f in ("withdraw","SEALED",slot+".charge",slot+".receipt")),
        "启动凭证已撤回或已结束")
    def load(name,expected):
        p=base/name
        raw=p.read_bytes()
        require(len(raw)<=262144 and digest(p)==expected==hashlib.sha256(raw).hexdigest(),
                "准入配置摘要不一致")
        return json.loads(raw,object_pairs_hook=unique)
    gate=load(slot+".grant",config["permit"])
    from staff_grant import STAFF,reconcile
    staff=data.get('access')==STAFF
    if staff:
        require(gate.get("format")=="registered-slot/2" and gate.get("access")==STAFF,
                "营业入口不接受历史槽位")
    anchor=load("lock.json",config["lock"])
    permit=load("acceptance.json",gate["authorization"])
    if gate.get("format")=="registered-slot/2":
        # The frozen BOOT precedes SQL enrollment. Bind the generated identities
        # and the paid slot independently, without hashing a circular document.
        master = load("permit.json", digest(base/"permit.json"))
        authority = load(slot+".activation",gate["activation"])
        term = load(slot+".terms",gate["deadline_pin"])
        paid = load(slot+".deadline",digest(base/(slot+".deadline")))
        require(master==permit and master["run"]==config["monitor"] and
                master["files"]["release.json"]==plan["release"] and
                master["instance"]==plan["database"] and
                gate["activation"]==digest(base/(slot+".activation")) and
                authority["change"]==master["change"] and authority["slot"]==slot and
                paid["grant"]==config["permit"] and
                term=={k:paid[k] for k in ("measured","slot","action","spent","cap","release","until")} and
                term["until"]==authority["until"] and
                authority["since"]*10**7+621355968000000000==master["issued"] and
                authority["until"]*10**7+621355968000000000==master["expires"] and
                ((staff and reconcile(master,authority,gate,data,paid,config)) or
                 (not staff and authority["host"]==1800 and authority["budget"]==5600 and
                  authority["reserve"]==300 and authority["access"]==data["access"]=="restricted")) and
                authority["scope"]==master["scope"] and authority["version"]==master["version"] and
                authority["instance"]==master["instance"] and
                authority["K2"]==master["K2"]=="pending" and
                authority["production"] is master["production"] is False,
                "启动、计时与本次独立激活未共同绑定")
        permit=authority
    else:
        paid=load(slot+".deadline",gate["deadline_pin"])
    require(gate["scope"]==ACCEPTANCE and gate["action"] in ("start","recover")
        and gate["lock"]==config["lock"] and gate["registration"]==fingerprint(data)
        and all(gate[k]==config[k] for k in ("instance","run","binding","slot","monitor","end","model_pin"))
        and gate["instance"]==plan["database"] and gate["binding"]==plan["media"]["binding"]
        and gate["release"]==plan["release"]==digest(Path(__file__).resolve().parents[2]/"release.json")
        and gate["office"]==fingerprint(config["office_group"])
        and anchor["run"]==config["monitor"] and anchor["auth"]==gate["authorization"]
        and permit["scope"]==ACCEPTANCE and permit["version"]=="BOOT-R2/1"
        and permit["production"] is False and permit["K2"]=="pending"
        and all(permit[v]==gate[v] for v in ("registration","office","monitor","instance","binding","run","release"))
        and plan["profile"]=="registered-plan/1" and plan["production"] is False and plan["enabled"] is False
        and plan["K2"]=="pending" and plan["channels"]==1 and plan["tree_mib"]==2048
        and plan["render_lease"]==config["render_lease"]==50
        and plan["cache_mib"]==config["cache_mib"]==(master["cache_mib"] if staff else 1344),"未核实独立准入许可或登记身份")
    from registered_accounts import account_mode
    account_mode(data,gate,permit)
    cap=gate["seconds"]
    start=gate["start"]
    require(type(cap) is int and 240<=cap<=permit["host"] and cap*1000<0xffffffff
        and paid["slot"]==slot and paid["cap"]==cap and paid["measured"]==start
        and paid["action"]==gate["action"] and paid["release"]==plan["release"]
        and 0<=paid["spent"] and permit["reserve"]>=300
        and paid["spent"]+cap+permit["reserve"]<=permit["budget"]
        and start>=(anchor["issued"]-621355968000000000)/10**7
        and permit["since"]<=start<=clock()<gate["end"]==start+cap-48
        and gate["cutoff"]==gate["end"]-120 and start+cap<permit["until"]
        and permit["until"]<=(anchor["expires"]-621355968000000000)/10**7,
        "营业授权、排空或作业额度不一致")
    return Window(start,gate["cutoff"],gate["end"],120)


def bind_host(config,observer):
    import os
    from live_io import read,add
    from barlink_studio.volume import file_id,plain
    data=config["registration"]
    plan=data["plan"]
    window=scoped_window(config)
    expected=pg16(plan)
    require(config["run"]==str(UUID(config["run"])) and pin(plan["pg_identity"])
        and config["binding"]==plan["media"]["binding"] and config["scratch"]==data["paths"]["cache_id"]
        and file_id(plain(Path(config["asr_work"]),True))==data["paths"]["asr_id"]
        and Path(config["asr_work"])==Path(config["work"])/config["slot"]
        and Path(config["work"]).resolve()==Path(config["work"]), "缓存或实例不匹配")
    def snapshot():
        from office_group import read_feed
        obs=read_feed(observer.dir/(observer.tag+".registered-live.json"))
        instant=time.time()
        require(0<=instant-obs["at"]<15 and obs["slot"]==config["slot"]
                and obs["permit"]==config["permit"] and obs["pid"]==os.getpid()
                and obs["boot"]==config["lock"] and obs["binding"]==config["binding"]
                and obs["runtime"]==plan["principal_pins"]["runtime"]
                and obs["identity"]==plan["pg_identity"] and obs["database"]==expected["database"]
                and obs["port"]==config["port"] and obs["role"]=="studio_auth"
                and obs["exclusive"] is True and obs["active"] is True and obs["healthy"] is True,
                "缺少当前监管、角色、端口或库卷见证")
        return obs
    def active():
        return (observer.live() and time.time()<window.expires and snapshot()["active"] is True)
    def measure(db,vol):
        ledger=dict(snapshot()["ledger"])
        # Same connection and advisory volume lock as capacity.pool. Recheck
        # both reservations instead of relying on an asynchronous observer.
        a,b=db.execute("""SELECT
            (SELECT coalesce(sum(reserved),0) FROM studio.uploads WHERE volume_id=%s),
            (SELECT coalesce(sum(reserved),0) FROM studio.candidates WHERE volume_id=%s)""",
            (vol.volume_id,vol.volume_id)).fetchone()
        return dict(ledger,reserved=dict(uploads=int(a),candidates=int(b)))
    def record(db,measured):
        add(observer.control/"admission.jsonl",measured)
        return True
    vol=approved_volume(plan,data["forbidden"],data["paths"],config["run"],data["owners"],active,measure,record,
        directory=data.get("access")=="registered-staff/1")
    return vol,window


class Restrict:
    """Confirmed two-person trial. Only new admissions use this callback."""
    def __init__(self, config, volume):
        data = config["registration"]
        self.users = data["owners"]
        self.media = data["allowed_inputs"]
        self.ready = None
        self.submit = data["new_orders"]
        self.volume = volume
        require(len(set(self.users)) == len(self.users) == 2
                and sorted(v[0] for v in self.media.values()) == ["NARRATION"]+["VISUAL"]*3
                and all(pin(k) and integer(v[1]) for k,v in self.media.items())
                and type(self.submit) is bool, "受限验收范围无效")
        object.__setattr__(volume,"restricted_inputs",self.media if self.submit else {})

    def __call__(self, db, owner, draft, number, snapshot):
        if not (self.submit and self.ready and number in (1,2)
                and str(owner)==self.users[number-1] and len(snapshot["targets"])==1
                and (number==1 or time.monotonic_ns()-self.ready>720_000_000_000)):
            return False
        versions=[v["version"] for v in snapshot["assets"]]
        if len(versions)!=4 or len(set(versions))!=4:
            return False
        rows = db.execute("""SELECT id,expected,role,total FROM studio.uploads
            WHERE draft_id=%s AND owner_id=%s AND volume_id=%s AND state='VALID'""",
            (draft,owner,self.volume.volume_id)).fetchall()
        return (len(rows)==4 and set(versions)=={str(u) for u,*_ in rows}
                and {d:[r,s] for _,d,r,s in rows}==self.media)
