"""Private supervisor pipe entry. Starts one bounded, non-production Windows Core."""
from pathlib import Path
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import json
import os
import ssl
import sys
import threading
import traceback
import time
import struct
from uuid import UUID

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent/"src"), str(HERE)]
from barlink_studio.host_checks import require, Stopped
from barlink_studio.manual import Manual
from barlink_studio.infrastructure import DatabaseConfig, Incompatible
from barlink_studio.storage_db import host_lock
from barlink_studio.closure import Isolation
from barlink_studio.execution import ExitProof
from barlink_studio.delivery import Delivery
from barlink_studio.accounts import Accounts
from barlink_studio.capacity import Limits
from barlink_studio.media_probe import Probe
from barlink_studio.drafts import Drafts
from barlink_studio.admission import Admission
from barlink_studio.secure_listener import listen
from barlink_studio.dispatcher import serve, Lane
from barlink_studio.preview_cpu import cpu_preview
from barlink_studio.workbench import Workbench
from barlink_studio.delivery_api import DeliveryAPI
from barlink_studio.volume import read_pin, plain, file_id
from live_io import M, Observer, bind, note, read, idle, TOOLS
from live_sources import clocks, freeze
from live_plan import plan_one
from live_picture import engines, make_movie
from live_cleanup import collect, retire_cache, recover_cache


class Sessions:
    """Keep the advisory lock on a dedicated backend and serialize short transactions."""
    def __init__(self, connect, conf):
        self.connect, self.conf = connect, conf
        self.first, self.link = True, None
        self.lock = threading.Lock()

    @contextmanager
    def __call__(self, **kw):
        require(kw["user"] == "studio_auth" and kw["dbname"] == self.conf.instance
                and kw["port"] == self.conf.port, "数据库身份不符")
        if self.first:
            self.first = False
            with self.connect(**kw) as backend:
                yield backend
            return
        with self.lock:
            if self.link is None:
                self.link = self.connect(**kw)
            try:
                yield self.link
                self.link.commit()
            except BaseException:
                self.link.rollback()
                raise

    def close(self):
        if self.link:
            self.link.close()


def mesh():
    """Job kill-on-close contains the entire service, excluding browsers and DB owner."""
    k = c.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = w.HANDLE
    job = w.HANDLE(k.CreateJobObjectW(None, None))
    limit = c.create_string_buffer(144)
    struct.pack_into("I", limit, 16, 0x2200)
    struct.pack_into("Q", limit, 120, 1680*M)
    require(job and k.SetInformationJobObject(job, 9, limit, 144)
            and k.AssignProcessToJobObject(job, w.HANDLE(-1)), "无法绑定宿主进程树")
    return job


def workbench_factory(accounts, app, delivery, derive, expected=None):
    def factory(origin):
        require(expected is None or expected == origin, "工作台与 TCP 入口来源不一致")
        return Workbench(accounts,app,origin,preview=(delivery,derive)), DeliveryAPI(delivery,origin,16)
    return factory


@contextmanager
def registered_workbench(tls, accounts, drafts, delivery, derive, lane, log, boundary, accepting):
    """Admin adapter supplies a separately authorized office boundary. No implicit activation."""
    from office_group import Registered
    require(type(boundary) is Registered and callable(accepting)
            and type(drafts) is Drafts and drafts.volume is delivery.volume and delivery.volume.purpose == "media"
            and boundary.grant["epoch"] == str(delivery.core.epoch)
            and boundary.grant["run"] == str(delivery.run)
            and boundary.grant["binding"] == delivery.volume.binding, "正式库卷或代际不符")
    delivery.volume.verify()
    def may_submit():
        return boundary.admitted() and boundary.live() and accepting() is True
    app = Admission(delivery.core,drafts,accepting=may_submit,witness=log)
    factory = workbench_factory(accounts,app,delivery,derive,boundary.plan["origin"])
    with listen(tls,factory,lane,log,**boundary.arguments()) as (origin,worker):
        require(worker.is_alive() and origin == boundary.plan["origin"], "工作台实际来源不符")
        boundary.ready()
        yield origin, worker


def operate(command, config, obs):
    require(command in ("启动V2", "恢复V2") and not sys.flags.optimize
            and sys.flags.isolated and sys.dont_write_bytecode and sys.flags.no_site
            and not c.windll.shell32.IsUserAnAdmin() and not any(k.upper().startswith("PG") for k in os.environ)
            and config["production"] is False and config["K2"] == "pending",
            "当前仅允许标准用户隔离启动")
    registered=config.get("profile")=="registered-acceptance/1"
    require(registered==("office_group" in config) and registered==("registration" in config),
            "封闭入口不接收办公网配置")
    job = mesh()
    note(obs.control/"tree.json", dict(pid=os.getpid(), value=job.value))
    for _ in range(120):
        if (obs.control/"attached").is_file():
            break
        time.sleep(.025)
    require(read(obs.control/"attached")["pid"] == os.getpid(), "外层监护未接管")
    boot = obs.boot()
    root = Path(config["work"])
    session=None
    if registered:
        from registered_service import bind_host
        from service_window import day_requested,interrupted_stop
        for _ in range(100):
            if (obs.dir/(obs.tag+".registered-live.json")).is_file():
                break
            time.sleep(.03)
        volume,session=bind_host(config,obs)
    else:
        volume = bind(root, config["volume"], obs.dir/(config["volume"]["slot"]+".registered"))
    volume.verify()
    if config.get("profile") == "station/1":
        from release_pool import attach
        attach(config, volume)
    if config.get("profile") == "closed/1":
        from service_window import validated, day_requested, interrupted_stop
        session = validated(config)
        from release_pool import attach_closed
        attach_closed(config, volume)
        require(config["binding"] == volume.binding and volume.purpose == "test"
                and config["volume"]["profile"] == "closed/1", "本次封闭验收介质不符")
    scratch = volume.authority().cache if registered else root/"scratch"
    require(file_id(plain(scratch, True)) == config["scratch"] and
            (not list(scratch.iterdir()) or command == "恢复V2" and config.get("previous")),
            "缓存目录未核销，保持停单")
    require(volume.free() >= (10240+6144+512)*M, "媒体卷余量不足")
    driver = Path(config["driver"])
    require(driver.resolve() == driver and driver.name == "site-packages"
            and (driver == HERE.parents[1]/"station-lib"/"site-packages" if session else
                 driver.is_relative_to(HERE.parents[1]/"runtime")), "数据驱动目录不可用")
    sys.path.append(str(driver))
    import psycopg
    require(Path(psycopg.__file__).parent.parent == driver, "数据库驱动身份不符")
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(config["cert"], config["key"])
    engine = engines(config["bindings"])
    conf = DatabaseConfig(config["instance"],config["port"],config.pop("auth"))
    sessions = Sessions(psycopg.connect, conf)
    limits = Limits(256*M,1024*M,10240*M,8*M)
    from live_cleanup import fenced_operations
    def closed_handlers(core,epoch):
        require(not any(t.name in ("studio-client","studio-https","studio-loopback") for t in threading.enumerate()),
                "旧 HTTP/TLS 处理器仍在运行")
        fenced_operations(core,volume,config["run"],epoch)
    host = Manual(conf, sessions, volume, limits, boot, obs.boot, keep_queue=session is not None,
                  after_close=closed_handlers)
    class BoundedLane(Lane):
        @contextmanager
        def take(self, seconds, *, cleanup=False):
            with super().take(seconds,cleanup=cleanup):
                # The resident process can outlive a compute unit, its engines cannot.
                timer = threading.Timer(seconds, os._exit, args=(124,))
                timer.daemon = True
                timer.name = "studio-limit"
                timer.start()
                try:
                    yield
                finally:
                    timer.cancel()
                    timer.join()

    from live_guard import Supervision
    monitor=Supervision(obs,boot,volume,config)
    lane = BoundedLane(monitor)
    log = obs.tick
    ready_latch = threading.Event()
    def accepting():
        return (ready_latch.is_set() and session.phase(time.time()) == "ACCEPT" and not (obs.control/"stop").exists()
                and not (obs.dir/(obs.tag+".request")).exists() and monitor())

    class Checked(Probe):
        def inspect(self, path, role, suffix, seconds):
            with lane.take(58), read_pin(path,False):
                return super().inspect(path,role,suffix,seconds)

        def call(self, name, args, budget=262144):
            if name == "ffmpeg":
                log("decode_limit", seconds=self._deadline(name,args))
            return super().call(name,args,budget)

    def safe():
        require(idle(log) and monitor(), "未确认进程树退出")
        volume.verify()
        require(file_id(plain(scratch, True)) == config["scratch"] and not list(scratch.iterdir()),
                "缓存仍有占用")
        return Isolation(True,True,True,True,True)

    prior = config.get("previous")
    def observe_exit():
        nonlocal prior
        proofs = {}
        if prior is not None:
            require(command == "恢复V2" and prior["instance"] == conf.instance and prior["active"] == 0
                    and prior["run"] == config["run"] and prior["pid"] != obs.pid
                    and prior["closed"] and prior["volume"] == volume.binding
                    and prior["observed"] >= prior["opened"] and prior["processes"] > 0,
                    "旧进程树释放证据不符")
            lease = prior["lease"]
            if lease:
                with host.core.transaction() as (db, _):
                    row = db.execute("""SELECT task_id,version,instance FROM studio.attempts
                        WHERE id=%s AND NOT released""",(UUID(lease["attempt"]),)).fetchone()
                require(row and str(row[0]) == lease["task"] and row[1] == lease["version"]
                        and str(row[2]) == lease["instance"], "旧领取资格不符")
                attempt = UUID(lease["attempt"])
                proofs[attempt] = ExitProof(attempt, lease["version"], True, True, True)
            if list(scratch.iterdir()):
                recover_cache(host.core,volume,scratch,config["scratch"],obs,prior,lane)
            # The child and all its HTTP handlers belong to the same witnessed Job.
            controls=[p.parent for p in obs.dir.glob("service-*/exit.json") if read(p)==prior]
            require(len(controls)==1 and idle(log), "旧宿主退出记录不唯一")
            ready=read(controls[0]/"ready.json")
            require(ready["pid"]==prior["pid"] and prior["closed"] is True and
                    ready["epoch"]!=str(host.core.epoch), "无法证明旧传输处理者已失权")
            closed_handlers(host.core,UUID(ready["epoch"]))
            prior = None
        return safe(), proofs

    def probe_event(name,rc,size):
        log("probe",tool=name,rc=rc,bytes=size)

    tools=config["tools"]
    probe=Checked(tools,probe_event,video_threads=4)
    render=cpu_preview(*tools["ffmpeg"])
    def derive(source,check):
        with lane.take(24):
            return render(source,check)

    def ticket(grant, instance=None):
        row = None if grant is None else dict(attempt=grant["attempt"],version=grant["version"],
                  task=grant["task"],instance=str(instance))
        log("holding", lease=row, epoch=str(host.core.epoch))

    action = "recover" if command == "恢复V2" else "start"
    try:
        def reject_closed(core):
            from live_reject import measure_failed
            require(prior and prior['instance']==conf.instance and prior['run']==config['run'] and idle(log),
                    '隔离实例或执行身份不符')
            if registered:
                from live_reject import recover_registered
                recover_registered(core,volume,prior,obs,probe,limits)
            measure_failed(core,volume,prior,obs,lane,tools['ffmpeg'][0])
        prior_stop = interrupted_stop(obs.dir, prior) if session else False
        with host.open(action,observe_exit,allow_normal=True,before_inventory=reject_closed,
                       previous_stop=prior_stop) as (core, result):
            try:
                with host_lock(conf,psycopg.connect):
                    raise Stopped("重复启动未被阻止")
            except Incompatible as exc:
                require(str(exc)=="host_busy","互斥核验失败")
            if registered:
                object.__setattr__(volume,"_writer_epoch",core.epoch)
            delivery=Delivery(core,volume,UUID(config["run"]))
            with core.transaction() as (db,mode):
                delivery.gate(db,mode,normal=True)
                require(not db.execute("SELECT 1 FROM studio.attempts WHERE NOT released").fetchone(),
                        "仍有未释放的执行资格")
                films = db.execute("""SELECT p.id,p.expiry,p.entity FROM studio.publications p
                    WHERE delivered IS NULL ORDER BY p.id""").fetchall()
            log("checked",films=[(str(k),t.isoformat(),e["sha"])for k,t,e in films],
                epoch=str(core.epoch),boot=str(host.identity()),mode=result["mode"],mutex=True)
            if config.get('verify_old'):
                from live_reject import stale_return
                stale_return(core,config['previous'],log)
            desk = config.get("site")
            boundary = None
            site_args = {}
            draft_class = Drafts
            if desk is not None:
                from office_site import Boundary
                from barlink_studio.volume import Refused
                require(config.get("profile")=="station/1" and config.get("relay") is False
                        and command=="启动V2" and volume.purpose=="test", "试剪入口不符合授权")
                boundary = Boundary(desk,obs.run,obs.dir,config["site_pin"],config["cert"])
                require(boundary.live(), "未核实临时规则或网卡")
                site_args = dict(office=boundary.plan,access=(desk["peer"],boundary.live))
                note(obs.dir/"office-origin.json",dict(run=obs.run,origin=boundary.plan["origin"]))

                class ScopedDrafts(Drafts):
                    def reserve(self, token, draft, request, role, suffix, size, checksum, replaces=None):
                        record = config["approved"].get(checksum) if type(checksum) is str else None
                        if not record or (role,size)!=(record["role"],record["size"]):
                            raise Refused("denied")
                        return super().reserve(token,draft,request,role,suffix,size,checksum,replaces)
                draft_class = ScopedDrafts
            drafts=draft_class(conf,sessions,volume,limits,probe)
            if registered:
                from office_group import Registered
                from registered_accounts import RegisteredAccounts
                if config["registration"].get("access")=="restricted":
                    from registered_service import Restrict
                    drafts.submission_guard = Restrict(config, volume)
                office=config["office_group"]
                grant=office["grant"]
                require("epoch" not in grant and grant["slot"]==obs.tag and grant["run"]==config["run"]
                        and grant["binding"]==volume.binding and grant["until"]>=session.expires,
                        "办公许可与本次运行不符")
                note(obs.control/"office-bind.json",dict(epoch=str(core.epoch),pid=os.getpid(),slot=obs.tag))
                if grant.get("separate"):
                    for _ in range(100):
                        if (obs.dir/(obs.tag+".office-live.json")).is_file():
                            break
                        time.sleep(.03)
                boundary=Registered(Path(office["site"]),Path(config["cert"]),obs.control,
                    dict(grant,epoch=str(core.epoch)),monitor)
                accounts=RegisteredAccounts(conf,sessions,delivery,
                    config["registration"].get("access","restricted"),accepting)
            else:
                app=Admission(core,drafts,single_trial=desk is not None,
                              accepting=accepting if session else None,witness=log if session else None)
                accounts=Accounts(conf,sessions)
                factory=workbench_factory(accounts,app,delivery,derive,boundary.plan["origin"] if boundary else None)

            def process(bid):
                if session and not accepting():
                    require(monitor(), "运行监护失效")
                    log("drained_before_claim")
                    return
                from live_batch import process_batch
                process_batch(delivery,bid,probe,limits,config,lane,ticket,log,engine,root if registered else obs.dir,scratch,clean,safety=safe,
                              may_begin=accepting if session else None)

            def clean(rows,count):
                return collect(delivery,limits,rows,count,log,obs.control)

            relay=config.get("relay",False)
            require(type(relay) is bool and (not relay or config.get("profile")=="station/1"),
                    "回环入口配置未核实")
            listener=(registered_workbench(tls,accounts,drafts,delivery,derive,lane,log,boundary,accepting)
                      if registered else listen(tls,factory,lane,log,rehearse=relay,**site_args))
            with listener as (origin,worker):
                def stopping():
                    requested=(not worker.is_alive() or (obs.control/"stop").exists()
                               or (boundary is not None and not boundary.live()))
                    if session and not accepting():
                        requested=True
                    if requested:
                        if session:
                            ready_latch.clear()
                            log("admission_closed", epoch=str(core.epoch), mono_ns=time.monotonic_ns())
                        if not session:
                            lane.stopping.set()
                        log("drain_requested",active=lane.deadline is not None)
                    return requested
                require(worker.is_alive() and obs.live(), "工作台未就绪")
                log("ready",origin=origin,command=command,message=("办公工作台已就绪" if registered and accounts.staff else
                    "受限联调已就绪" if registered else "隔离工作台已就绪"))
                note(obs.control/"ready.json",dict(origin=origin,pid=obs.pid,epoch=str(core.epoch)))
                if session:
                    first = time.monotonic_ns()
                    if getattr(drafts,"submission_guard",None) is not None:
                        drafts.submission_guard.ready = first
                    log("session_ready", run=config["run"], epoch=str(core.epoch),
                        owner=config["monitor"], slot=obs.tag, mono_ns=first,
                        wall_ns=time.time_ns(), cutoff=session.cutoff, end=session.expires)
                    ready_latch.set()
                serve(delivery,lane,process,clean,safe,stopping,log,finish_active=session is not None)
                if session:
                    log("dispatch_closed",epoch=str(core.epoch),mono_ns=time.monotonic_ns())
                require(worker.is_alive() and obs.live() and ((obs.control/"stop").exists() or
                        session and ((obs.dir/(obs.tag+".request")).exists() or time.time()>=session.cutoff)),
                        "监护已失效，请执行恢复")
            if session:
                host.day_end = day_requested(obs.dir, obs.tag, obs.control)
                log("stop_kind", day_end=host.day_end, mono_ns=time.monotonic_ns())
        log("stopped",mono_ns=time.monotonic_ns(),message="已停单，进程、文件和容量核对完成")
    finally:
        sessions.close()


def main():
    command, = sys.argv[1:]
    if command == "停止V2":
        folder=Path(sys.stdin.readline().strip())
        require(folder.is_absolute() and folder.resolve()==folder and (folder/"ready.json").is_file()
                and folder.name.startswith("service-"), "没有对应的就绪宿主")
        note(folder/"stop",dict(pid=read(folder/"ready.json")["pid"]))
        print("已申请停止，等待进程树退出和对账")
        return
    config=json.loads(sys.stdin.buffer.read(262145))
    obs=Observer(config)
    try:
        operate(command,config,obs)
    except BaseException as exc:
        message=str(exc) if type(exc) is Stopped else "运行异常，已停单，请检查诊断后执行恢复"
        obs.tick("blocked",message=message,kind=type(exc).__name__,code=getattr(exc,"sqlstate",None),
                 stack=[[Path(f.filename).name,f.lineno]for f in traceback.extract_tb(exc.__traceback__)],
                 cause=type(exc.__context__).__name__)
        print(message,file=sys.stderr)
        sys.exit(78)


if __name__ == "__main__":
    main()
