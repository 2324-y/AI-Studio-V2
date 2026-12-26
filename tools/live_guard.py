"""Keep supervision, per-unit timeout and transactional render progress distinct."""
from datetime import datetime
import math
from threading import Lock
from time import monotonic, time_ns
from uuid import UUID, uuid4
import json
from barlink_studio.host_checks import require
from barlink_studio.execution import Execution, grant_valid


def bounded(value, high):
    require(type(value) is int and 1 <= value <= high, "运行上限超出授权")
    return value


def resource(sample):
    for k in ("cpu","freeF","gpuFreeMiB","availMiB","commitFreeMiB","tempC","encoder",
              "disk0ReadBps","disk0WriteBps","disk1ReadBps","disk1WriteBps"):
        require(type(sample[k]) in (float,int) and math.isfinite(sample[k]), "采样不完整")
    return (sample["volume"] and sample["cpu"] <= 90 and sample["freeF"] >= 10*1024**3
            and min(sample["availMiB"],sample["commitFreeMiB"]) >= 4096
            and sample["gpuFreeMiB"] >= 1536 and sample["tempC"] < 82 and sample["encoder"] == 0)


def last_sample(path):
    with path.open("rb") as stream:
        stream.seek(max(0, stream.seek(0,2)-16384))
        return json.loads(stream.read().splitlines()[-1])



def host_window(config):
    """Only a supervised, single-use, pinned isolation run may exceed the short profile."""
    require(config.get("profile") in (None,"station/1","closed/1","registered-acceptance/1"),"未知监管配置")
    if config.get("profile") in ("closed/1","registered-acceptance/1"):
        from service_window import validated
        window = validated(config)
        return window.expires-window.opens
    if 'run_cap' not in config:
        return 720
    from pathlib import Path
    from live_io import read, hashfile
    base=Path(config['log'])
    tag=config['slot']
    if 'window_pin' in config:
        from release_window import verify, pin
        runtime=base.parents[2]/'runtime'/'RELEASE-02'/base.name
        profile=read(runtime/'station.json')
        plan=verify(runtime,profile,tag)
        start=read(base/'Gate1.started')['at']/1e9
        require(plan['group']==config['group'] and config['run_cap']==profile['seconds']
                and profile['run']==config['run'] and profile['instance']==config['instance']
                and config['production'] is False and config['K2']=='pending'
                and config['monitor']==runtime.name and base.resolve()==base
                and pin(runtime/'activation.json')==config['window_pin']
                and time_ns()/1e9<config['end']<=start+profile['seconds']-plan['outer'],
                '连续期限或代际异常')
        return profile['seconds']
    label=config['group']
    require(base.resolve()==base and base.name==config['monitor'] and base.parent.name=='RELEASE-02'
            and base.parent.parent.name=='evidence' and label in ('A','B') and tag.isascii() and tag.isalnum()
            and config['production'] is False and config['K2']=='pending','隔离范围错误')
    runtime=base.parents[2]/'runtime'/base.parent.name/base.name
    auth=read(runtime/'permit.json')
    extra=read(runtime/'allocation.json')
    ticket=read(runtime/(tag+'.ticket'))
    require(ticket['permit']==hashfile(runtime/'permit.json')==extra['permit']
            and ticket['files']['allocation.json']==hashfile(runtime/'allocation.json')
            and extra['task']==auth['task'] and extra['budget']==auth['budget']==4200, '本轮额度绑定失败')
    cap=bounded(config['run_cap'],1800)
    issued=read(base/(label+'.started'))
    scope=read(base/(label+'.scope'))
    gate=read(base/(label+'.go'))
    require(auth['run']==base.name and auth['task']==scope['approval']==read(base/'before.json')['task_sha256']
            and auth['instance']==config['instance'] and extra['groups'][label]==tag and cap<=extra['ceiling']
            and extra['scope_digest'][label]==hashfile(base/(label+'.scope'))
            and read(base/'preflight.json')['permit']==hashfile(runtime/'permit.json')
            and read(base/(tag+'.cap'))['resident'] and read(base/(tag+'.cap'))['seconds']==cap
            and gate['tag']==issued['tag']==tag and gate['seconds']==issued['limit']==cap
            and scope['group']==label and config['approved']==read(runtime/(label+'-registry.json'))
            and scope['registry']==hashfile(runtime/(label+'-registry.json'))
            and config['cache_mib']==extra['cache_mib']==1344 and gate['safe'] is True,
            '窗口或输入未授权')
    require(0<config['end']-time_ns()/1e9 and config['end']<=issued['at']/1e9+cap-30,
            '未保留外层退出时间')
    return cap


class Supervision:
    """Only the independent watcher can provide fresh samples. Never refresh its deadlines here."""
    def __init__(self, observer, boot, volume, config=None):
        self.obs, self.identity, self.vol = observer, boot, volume
        self.lock = Lock()
        self.closed = False
        self.checked = None
        permit = json.loads((observer.dir/"lock.json").read_bytes())
        self.expires = (permit["expires"]-621355968000000000)*100
        remaining = min(observer.limit, self.expires/1e9)-time_ns()/1e9
        require(0 < remaining <= host_window(config or {}), "超出本次隔离运行窗口")
        self.end = monotonic()+remaining
        self.wall = time_ns()
        self.session = config if config and config.get("profile") in ("closed/1","registered-acceptance/1") else None
        self.activation = None
        if config and "window_pin" in config:
            self.activation = (observer.dir.parents[2]/"runtime"/"RELEASE-02"/observer.dir.name,config["window_pin"])

    def __call__(self):
        with self.lock:
            if self.closed:
                return False
            try:
                require(monotonic()<self.end and time_ns()<self.expires and self.obs.live(), "监管已过期")
                if self.checked is None or monotonic()-self.checked >= .6:
                    current=time_ns()
                    require(current>=self.wall,"时钟回退")
                    self.wall=current
                    if self.session is not None:
                        from service_window import validated
                        validated(self.session)
                    if self.activation:
                        from release_window import pin
                        root,expected=self.activation
                        require(pin(root/"activation.json")==expected and not (root/"withdraw").exists()
                                and not (self.obs.dir/"withdraw").exists(),"启动许可撤销")
                    meter = last_sample(self.obs.meter)
                    health = last_sample(self.obs.health)
                    require(resource(meter) and all(health[k] for k in
                        ("ordinary","v1AgentOff","tasksDisabled","ports","d1Known","matched","healthy"))
                        and self.obs.boot()==self.identity, "身份或资源不一致")
                    self.vol.verify()
                    require(self.obs.live() and monotonic()<self.end and time_ns()<self.expires, "复核超时")
                    self.checked=monotonic()
                return True
            except Exception:
                self.closed=True
                self.obs.tick("supervision_stopped")
                return False


class RenderWindow:
    """A local deadline may advance only after Core acknowledges new verified frames."""
    def __init__(self, grant, started, alive, clock=monotonic):
        self.grant=grant
        self.clock=clock
        self.end=started+grant["window_ms"]/1000
        self.alive=alive
        self.value=0
        self.until=datetime.fromisoformat(grant["until"])
        self.limit=datetime.fromisoformat(grant["budget"])
        self.dead=False

    def valid(self):
        if not self.dead and (self.clock()>=self.end or not self.alive()):
            self.dead=True
        return not self.dead

    def accept(self, value, start, ack):
        grant=self.grant
        until=datetime.fromisoformat(ack["until"])
        require(self.valid() and 0<value<100 and value>self.value and start<=self.clock()
                and ack["attempt"]==grant["attempt"] and ack["batch"]==grant["batch"]
                and 0<ack["window_ms"]<=grant["window_ms"] and self.until<=until<=self.limit,
                "进度回执或租约窗口无效")
        self.value=value
        self.until=until
        self.end=start+ack["window_ms"]/1000
        require(self.valid(),"回执到达时租约已到期")

    def progress(self, feed, total, core, instance, limits, log):
        n=len(feed.actual)
        value=80*n//total
        if value<=self.value or (n%48 and n!=total):
            return
        require(self.valid() and not feed.failed and n==len(feed.writes)==len(feed.reads)
                and n<=total and len(feed.chain)==64, "编码进展无证据")
        grant=self.grant
        task,attempt=UUID(grant["task"]),UUID(grant["attempt"])
        evidence=uuid4()
        op=uuid4()
        def verify(db,k,a,v,kind,percent,proof):
            return ((task,attempt,grant["version"],"progress",value,evidence)==(k,a,v,kind,percent,proof)
                    and self.clock()<self.end and grant_valid(db,a))
        req={k:grant[k] for k in ("task","attempt","lease","version")}
        log("render_progress",op=str(op),attempt=str(attempt),frames=n,chain=feed.chain,
            evidence=str(evidence),progress=value)
        require(self.valid(),"进度请求超过执行窗口")
        start=self.clock()
        ack=Execution(core,limits,verify).request(instance,"render","progress",
            dict(req,request=str(op),progress=value,evidence=str(evidence)))
        previous=self.until.isoformat()
        self.accept(value,start,ack)
        log("renewed",op=str(op),attempt=str(attempt),progress=value,previous=previous,
            until=ack["until"],window=ack["window_ms"],ceiling=grant["budget"])


def require_returned(folder, read, key):
    for f in folder.glob('target-*/cache-lease.json'):
        lease=read(f)
        if key in lease['keys']:
            returned=f.with_name("cache-return.json")
            require(returned.is_file() and returned.resolve()==returned and
                    read(returned)==lease,"缓存租约仍在使用")


def same_prefix(old,new):
    n=min(len(old),len(new))
    require(n>0 and old[:n]==new[:n],"重读源帧与原时钟或内容不一致")
    return n
