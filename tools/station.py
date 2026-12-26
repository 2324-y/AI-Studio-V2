"""The operator's control loop. No knowledge of browser scripts, accounts or tasks."""
from pathlib import Path
import time
from uuid import uuid4
from barlink_studio.host_checks import require
from barlink_studio.volume import file_id, plain
from live_io import note, read, hashfile
from studio_admin import Administrator, rows


def fence_exit(config, volume, receipt, ready):
    """Run in the independent owner after the service Job is empty. Never reopen."""
    from urllib.parse import urlsplit
    from uuid import UUID
    from socket import create_connection
    from psycopg import connect
    from barlink_studio.accounts import Rejected
    from barlink_studio.capacity import Limits
    from barlink_studio.host_checks import inventory, verify_files
    from barlink_studio.infrastructure import DatabaseConfig
    from barlink_studio.manual import ManagedCore
    from barlink_studio.recovery import fence
    from barlink_studio.storage_db import host_lock

    require(receipt['closed'] and receipt['active']==0 and receipt['processes']>0
            and receipt['pid']==ready['pid'] and receipt['instance']==config['instance']
            and receipt['volume']==volume.binding and receipt['run']==config['run']
            and config['production'] is False and (volume.purpose=='test' or
            config.get("profile")=="registered-acceptance/1" and volume.authority().binding==volume.binding), '异常进程归属未核实')
    db_cfg = DatabaseConfig(config['instance'], config['port'], config['auth'])
    epoch = UUID(ready['epoch'])
    with host_lock(db_cfg, connect) as backend:
        old = ManagedCore(db_cfg, connect, epoch, backend)
        with old.transaction() as (db, _):
            current, live = db.execute("SELECT epoch,ready FROM studio.queue_runtime WHERE singleton").fetchone()
        if current == epoch:
            current = fence(old)
        else:
            require(not live and type(current) is UUID, '执行代际已改变，保持停止')
        core = ManagedCore(db_cfg, connect, current, backend)
        from live_cleanup import fenced_operations
        fenced_operations(core,volume,config["run"],epoch)
        with core.transaction() as (db,mode):
            require(db.execute("SELECT epoch,ready FROM studio.queue_runtime WHERE singleton")
                    .fetchone()==(current,False), '停单尚未持久化')
            try:
                old.gate(db,mode,admitting=True)
            except Rejected as exc:
                require(str(exc)=='closed','旧资格拒绝原因不符')
            else:
                raise RuntimeError('旧执行代际仍可用')
            limits=Limits(256*2**20,1024*2**20,10240*2**20,8*2**20)
            reserved,files,_,retired=inventory(db,volume,limits)
            held=db.execute("SELECT count(*) FROM studio.attempts WHERE NOT released").fetchone()[0]
        verify_files(volume,files)
        addr=urlsplit(ready['origin'])
        if config.get("office_group") or config.get("site"):
            site=read(Path(config["office_group"]["site"])) if config.get("office_group") else config["site"]
            require(addr.hostname==site["address"] and addr.port==site["external"]
                    and addr.scheme=="https","旧入口与登记不符")
            return dict(previous=str(epoch),epoch=str(current),ready=False,old_rejected=True,
                        listener_closed=None,held=held,reserved=reserved,files=len(files),
                        retired=len(retired),accounted=sum(r[2] for r in retired))
        require(addr.hostname=='127.0.0.1' and addr.scheme=='https' and addr.port, '监听归属不符')
        try:
            with create_connection((addr.hostname,addr.port),timeout=5):
                raise RuntimeError('旧监听仍在接单')
        except ConnectionRefusedError:
            pass
        return dict(previous=str(epoch),epoch=str(current),ready=False,old_rejected=True,
                    listener_closed=True,held=held,reserved=reserved,files=len(files),
                    retired=len(retired),accounted=sum(r[2] for r in retired))


def run_configured(root, volume, credential, certificate, safe, *, params, monitoring, recover):
    """Provisioned administrator path. Identity and window are supplied by the live owner."""
    from operator_console import profile, provision

    require(root.is_absolute() and root.resolve()==root and type(recover) is bool
            and set(params)=={"instance","port","run","slot"}
            and set(monitoring)=={"monitor","log","work","lock","kernel","tools","bindings","end"},
            "运行配置或监护参数缺失")
    safe()
    cfg=profile(root/"station.json")
    end=monitoring["end"]
    require(0<end-time.time()<=cfg["seconds"], "管理员窗口超时")
    config=provision(cfg,params["instance"],params["run"],params["port"],volume,credential,
                     root/"station-lib"/"site-packages",root/"station-inputs.json")
    from station_policy import validate
    authority=validate(root,cfg,params["slot"])
    require(authority["profile"]==cfg and config["approved"],"未绑定本次授权素材")
    if authority["transport"]=="office-single":
        require(not recover and params["slot"]=="pg2" and volume.purpose=="test",
                "恢复禁止开放，须另行核实现场")
        config.update(site=read(root/"office-site.json"),site_pin=cfg["office"])
    if "shared.json" in authority["owner"]:
        config.update(pool_pin=authority["owner"]["shared.json"],group="Mix")
        if "authority.json" in authority["owner"]:
            from release_window import verify
            p=verify(root,cfg,params["slot"])
            config.update(group=p["group"],run_cap=cfg["seconds"],window_pin=hashfile(root/"activation.json"))
    config.update(monitoring,slot=params["slot"],recover=recover,
                  relay=authority["transport"]=="loopback-pair")

    def draining(stage,where):
        safe()
        volume.verify()
        require(stage=="drain","未知停机阶段")
        note(where/"draining.json",dict(volume=volume.binding,objects=len(list(volume.root.iterdir())),
                                         at=time.time_ns()))

    return operate(config,volume,time.perf_counter()+end-time.time(),safe,certificate,draining)


def previous(base, recover):
    exits = [read(path) for path in base.glob('service-*/exit.json') if (path.parent/'ready.json').exists()]
    result = max(exits, key=lambda x: x['observed'], default=None)
    require(bool(result and result['code']) == recover, '异常退出后请使用恢复V2，正常停机请使用启动V2')
    return result if recover else None


def operate(config, volume, end, safe, certificate, checkpoint, observer=None, *, principal=None):
    root = Path(config['work'])
    base = Path(config['log'])
    tag = config['slot']
    recover = config.pop('recover')
    volume.verify()
    prior = previous(base, recover)
    where = base / ('service-' + uuid4().hex)
    where.mkdir()
    registered=config.get("profile")=="registered-acceptance/1"
    if registered:
        from registered_service import scoped_window
        auth=volume.authority()
        require(config["scratch"]==auth.cache_id and config["binding"]==volume.binding and
                config["run"]==str(auth.run) and config["instance"]==auth.database and
                observer is None, "运行登记或缓存不匹配")
        config.update(control=str(where))
        scoped_window(config)
    else:
        config.update(control=str(where), scratch=read(base/'scratch.json')['id'],
                      volume=dict(volume.anchor, run=config['monitor'], home=volume.root.parent.stat().st_ino,
                                  scratch=file_id(plain(root, True))))
    persistent = config.get("profile") in ("closed/1","registered-acceptance/1")
    if persistent and not registered:
        from manual_limits import storage
        key = storage(base)
        require(root.parent.name == key["id"] and key["binding"] == volume.binding
                and key["instance"] == config["instance"], "媒体目录登记不一致")
        config["volume"].update(profile="closed/1", run=key["id"])
    host = Administrator(config, volume.binding, end, safe, principal=principal)
    try:
        with certificate(tag) as (cert, pin):
            if config.get("profile")=="station/1" or persistent:
                with (base/(tag+'.public')).open('xb') as out:
                    out.write(Path(cert['cert']).read_bytes())
            data = host.恢复V2(cert, prior) if recover else host.启动V2(cert)
        ready = dict(control=where.name, origin=data['origin'], epoch=data['epoch'], pid=host.proc.pid)
        note(base/(tag+'.ready'),ready)
        if observer:
            observer(host, volume, dict(origin=data['origin'], pin=pin), checkpoint)
        if not host.crashed:
            stop = base/(tag+'.request')
            reserve=120 if 'run_cap' in config or persistent else 88
            if persistent:
                from service_window import validated
                window=validated(config)
                reserve=max(reserve, window.expires-window.cutoff)
            while time.perf_counter() < end-reserve:
                safe()
                require(host.proc.poll() is None, '宿主提前退出，请检查记录并执行恢复')
                if stop.exists() and stop.stat().st_size:
                    require(read(stop)==ready,'停止请求与实例不符')
                    break
                time.sleep(.15)
            host.request_stop()
            checkpoint('drain',where)
    finally:
        try:
            receipt = host.停止V2()
        finally:
            if host.exit:
                note(base/(tag+'.receipt'),host.exit)
                if host.exit['code'] and (where/'ready.json').is_file():
                    report = fence_exit(config, volume, host.exit, read(where/'ready.json'))
                    note(base/(tag+'.fenced'),report)
    require(receipt and receipt['closed'] and not receipt['active'],'上次进程尚未退出')
    if not host.crashed:
        volume.verify()
        require(rows(where/'service.jsonl')[-1]['event']=='stopped','停单未完成')
    return receipt
