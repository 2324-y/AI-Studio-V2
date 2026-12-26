"""Manual console. No account, SQL, browser, fixture or engine entry points."""
from pathlib import Path
import hashlib
import json
import re
import time
from uuid import UUID


def check(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    check(path.resolve()==path and path.stat().st_size<=32768,"配置位置或长度异常")
    def fields(items):
        result=dict(items)
        check(len(items)==len(result),"配置字段重复")
        return result
    return json.loads(path.read_bytes(),object_pairs_hook=fields)


def profile(path):
    if not path.is_file():
        raise ValueError("缺少本机配置，请核对安装目录")
    raw=load(path)
    fixed=dict(version="station/1",production=False,K2="pending",role="studio_auth",
               endpoint="127.0.0.1",office=False,cache_mib=1344,channels=1)
    # A true boolean or a loose address never grants an office listener.
    if isinstance(raw,dict) and type(raw.get("office")) is str and re.fullmatch("[0-9a-f]{64}",raw["office"]):
        fixed["office"]=raw["office"]
    dynamic={"instance","binding","run","volume","log_mib","seconds","driver_sha","inputs_sha","resource"}
    check(type(raw) is dict and set(raw)==set(fixed)|dynamic and all(
        type(raw[k]) is type(v) and raw[k]==v for k,v in fixed.items()),"隔离选项、职权或配置版本不符")
    check(re.fullmatch(r"bl01_[a-f0-9]{24}",raw["instance"]) and
          all(re.fullmatch("[0-9a-f]{64}",raw[k]) for k in ("binding","driver_sha","inputs_sha")) and
          all(str(UUID(raw[k]))==raw[k] for k in ("volume","run")),"实例或登记身份不完整")
    ceiling=720
    if type(raw["seconds"]) is int and raw["seconds"]>720:
        from release_window import verify
        check(path.name=="station.json" and (path.parent/"activation.json").is_file(),"长批未获许可")
        ceiling=verify(path.parent,raw)["host"]
    check(type(raw["seconds"]) is int and 180<=raw["seconds"]<=ceiling and type(raw["log_mib"]) is int
          and 1<=raw["log_mib"]<=32,"运行时限或日志额度无效")
    return raw


def tree_digest(driver):
    check(driver.is_dir() and driver.resolve()==driver and driver.name=="site-packages","数据驱动目录错误")
    h=hashlib.sha256()
    for p in sorted(driver.rglob("*")):
        check(p.resolve()==p and not p.is_symlink(),"数据驱动存在重定向")
        if p.is_file():
            h.update(p.relative_to(driver).as_posix().encode()+b"\0"+hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def provision(cfg, instance, run, port, volume, credential, driver, inputs):
    check(instance==cfg["instance"] and run==cfg["run"] and type(port) is int
          and 1024<=port<=65535,"数据库未绑定")
    check(volume.purpose=="test" and str(volume.volume_id)==cfg["volume"]
          and volume.binding==cfg["binding"],"媒体卷与登记不符")
    volume.verify()
    check(tree_digest(driver)==cfg["driver_sha"],"数据驱动版本不符")
    check(inputs.resolve()==inputs and inputs.is_file(),"授权清单路径异常")
    # Use exactly the snapshot whose digest was verified, even across credential lookup.
    with inputs.open("rb") as stream:
        raw=stream.read(32769)
    check(len(raw)<=32768 and hashlib.sha256(raw).hexdigest()==cfg["inputs_sha"],"授权清单不符")
    def unique(items):
        check(len(dict(items))==len(items),"授权清单有重复标识")
        return dict(items)
    approved=json.loads(raw,object_pairs_hook=unique)
    check(type(approved) is dict and len(approved)<=120 and all(
          re.fullmatch("[0-9a-f]{64}",key) and type(row) is dict and
          row.get("role") in ("VISUAL","NARRATION") and type(row.get("size")) is int
          and 0<row["size"]<=256*2**20 for key,row in approved.items()),"授权输入身份或范围不符")
    root=Path(cfg["resource"])
    check(root.is_absolute() and root.resolve()==root and root.is_dir(),"离线资源未登记")
    value=credential(instance,cfg["role"])
    check(type(value) is str and value,"数据库角色凭据不可用")
    return dict(instance=instance,port=port,auth=value,run=run,approved=approved,
                driver=str(driver),resources=str(root),profile=cfg["version"],log_mib=cfg["log_mib"],
                cache_mib=cfg["cache_mib"],render_lease=50,production=False,K2="pending")


def status(base):
    active=[p for p in base.glob("pg*.ready") if not p.with_suffix(".closed").exists()]
    if not active:
        if (base/"SEALED").exists():
            return "已停止，本轮授权已封存",None
        slots=list(base.glob("pg*.cap"))
        pending=[x for x in slots if not x.with_suffix(".charge").exists()]
        if pending:
            if (len(pending)==1 and not pending[0].with_suffix(".closed").exists()
                    and 0<=time.time()-pending[0].stat().st_mtime<load(pending[0])["seconds"]):
                return "检查中，尚未接单",None
            return "异常，退出账不全，保持停单",None
        states=[load(p) for p in base.glob("service-*/exit.json") if (p.parent/"ready.json").exists()]
        last=max(states,key=lambda r:r["observed"],default=None)
        if last and last["code"]:
            return ("待恢复，请核对异常后使用恢复V2" if last["closed"] and last["active"]==0
                    else "异常，尚未确认退出，保持停单"),None
        if slots:
            slot=max(slots,key=lambda p:int(p.stem[2:]))
            if load(slot.with_suffix(".charge"))["exit"]:
                return "异常，上次作业未完成，请核对首证",None
        return ("已停止" if states else "未启动"),None
    check(len(active)==1,"多份运行记录，请保持停单")
    path,=active
    info=load(path)
    local = re.fullmatch(r"https://127\.0\.0\.1:[0-9]+",info["origin"])
    if not local:
        site = load(base/"office-origin.json")
        check(site["run"] == base.name and site["origin"] == info["origin"]
              and re.fullmatch(r"https://[0-9.]+:18443",info["origin"]), "现场来源不符")
    check(re.fullmatch("pg[0-9]+",path.stem) and re.fullmatch("service-[0-9a-f]{32}",info["control"]),
          "就绪身份异常")
    service=base/info["control"]
    check(load(service/"ready.json")=={k:info[k] for k in ("pid","epoch","origin")},"代际不符")
    if (service/"exit.json").exists():
        return "子树已退出，等待外层核对",None
    if path.with_suffix(".request").exists():
        return "排空中，已请求停止",path
    now=time.time()
    fresh=all(0<=now-path.with_suffix(s).stat().st_mtime<t for s,t in [(".meter",3),(".health",15)])
    return ("接单中 "+info["origin"]+"/video-editing" if fresh else "监护中断，保持停单"),path


def manual(action, base, config_path, launch):
    import msvcrt
    check(action in ("start","recover","stop","status"),"操作不明确")
    if action=="status":
        print(status(base)[0],flush=True)
        return 0
    if action=="stop":
        message,path=status(base)
        if not path:
            print(message,flush=True)
            return 3
        request=path.with_suffix(".request")
        if not request.exists():
            with request.open("xb") as f:
                f.write(json.dumps(load(path)).encode())
        print("已请求停止，等待排空与核销。",flush=True)
        for _ in range(500):
            if path.with_suffix(".charge").exists():
                result=load(path.with_suffix(".receipt"))
                check(result["closed"] and result["active"]==0 and result["code"]==0
                      and not load(path.with_suffix(".charge"))["exit"],"退出未核实，请保持停单")
                print("服务已停止，执行树已释放。",flush=True)
                return 0
            time.sleep(.3)
        raise ValueError("停机超时，请保持停单并核实")
    cfg=profile(config_path)
    with (base/"operator.lock").open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            print("已启动或正在恢复，拒绝重复启动。",flush=True)
            return 4
        if any(not p.with_suffix(".closed").exists() or not p.with_suffix(".charge").exists()
               for p in base.glob("*.cap")):
            print("已有作业或未完成收口，拒绝重复启动。",flush=True)
            return 4
        states=[load(p) for p in base.glob("service-*/exit.json") if (p.parent/"ready.json").is_file()]
        last=max(states,key=lambda r:r["observed"],default=None)
        check(bool(last and last["code"])==(action=="recover"),"上次异常退出请使用恢复V2，正常停机请使用启动V2")
        return launch(cfg,action)
