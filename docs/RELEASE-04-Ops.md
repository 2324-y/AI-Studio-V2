# RELEASE-04 运维源码及模板

本页留存管理员交接与控制逻辑，供源码审阅。模板经过脱敏，缺少受保护的现场组件，无法独立开通服务。没有有效的站点、许可、审批或默认身份。

| 模块 | 封存范围 |
|---|---|
| `tools/registered_service.py`、`tools/registered_accounts.py` | 运行资格、卷授权、提交与账号边界，保留通用受限和员工模式 |
| `tools/staff_grant.py`、`tools/staff_history.py` | 独立审批及同库跨代核验，数据由受保护的现场提供 |
| `tools/operations/staff_profile.py` | 手动启动的配置完整性与时限检查，无配置即拒绝 |
| `tools/operations/staff_shift.py` | 单窗口监护、作业树上限、退出与撤场核验、重叠计费检查 |
| `tools/operations/故障采集.py` | 只读采集已知字段，不导出日志正文、业务内容或口令，不能据此判定安全退出 |
| 本页模板 | 保留管理员命令分派及控制器的互斥、状态、请求停止、运行、复启、手动恢复和核账实现 |

## 操作边界

管理员登记和采样须使用新授权。状态命令核对代际、进程、窗口和监护时效。停止请求必须匹配当前运行身份，停收停派后只允许当前目标受控收尾，其余按取消契约处理。正常复启与异常恢复分开，退出证据必须完整。缺证时保留现场，禁止通过删除锁、租约或文件恢复。原成片期限不随重启刷新，已结算成片不再开放。

本次封存仅完成禁用入口和受影响路径离线验证。命令启动所需的本机身份核验、可信锁、专属数据库、媒体卷映射、监护器、凭据提供器、授权材料和防火墙操作都保留在工程外。控制器依赖现场装配的 basic、site_authority、cold_review、site_business、启动器和监护脚本等。固定目录、卷位和前序站点已改为未绑定占位符。原入口与下方模板不可直接用于营业。

## 管理员 PowerShell 模板

```powershell
[CmdletBinding()]
param([Parameter(Mandatory,Position=0)][ValidateSet('登记','预检','状态','停止','采样','启动','恢复','复启','采集')][string]$步骤,[string]$确认现场='')
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
$X='RUNTIME_ROOT_REPLACE\SITE_REPLACE'
$E='EVIDENCE_ROOT_REPLACE\SITE_REPLACE'
$py='PYTHON_REPLACE'
$pin='PIN_REPLACE'
if($pin -cnotmatch '^[0-9a-f]{64}$' -or $X.EndsWith('SITE_'+'REPLACE')){throw '仅为未装配模板，禁止用于现场。'}
if(!([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw '限管理员'}
function Get-Stamp([string]$f){(Get-FileHash -LiteralPath $f -Algorithm SHA256).Hash.ToLowerInvariant()}
if((Get-Stamp "$X\admin\pins.json") -cne $pin){throw '交接摘要不一致'}
$card=Get-Content -LiteralPath "$X\admin\pins.json" -Raw -Encoding UTF8|ConvertFrom-Json
if((Get-Stamp $py) -cne $card.python -or (Get-Stamp "$X\release.json") -cne $card.release){throw '解释器或版本不符'}
if($步骤 -eq '采集'){
 $tool=Join-Path $PSScriptRoot '故障采集.py'
 if((Get-Stamp $tool) -cne 'cf1e53574170bff2806b1f2133df2afd694e298c3e7266ff4ed320b42377b449'){throw '采集脚本不符'}
 $result=& $py -I -B -S -X utf8 $tool $E
 if($LASTEXITCODE -ne 0 -or !$result){throw '无法核实，保留现场，勿重启'}
 if(($result|ConvertFrom-Json).format -cne 'admin-observe/1'){throw '快照格式异常'}
 $result
 return
}
$release=Get-Content -LiteralPath "$X\release.json" -Raw -Encoding UTF8|ConvertFrom-Json
foreach($p in $release.files.psobject.Properties){
 if((Get-Stamp (Join-Path $X $p.Name)) -cne $p.Value){throw '封存文件有变化'}
}
if((Get-Stamp "$X\staff.json") -cne $card.settings){throw '营业配置摘要不符'}
$policy=Get-Content -LiteralPath "$X\staff.json" -Raw -Encoding UTF8|ConvertFrom-Json
if($policy.enabled -ne $true -or $policy.site -cne $card.new){throw '未核准营业配置'}
$vars=@('PSModulePath','STUDIO_HANDOFF_SHA256','PYTHONPATH','PGHOST','PGPORT','PGUSER','PGDATABASE')
$previous=@{}
foreach($k in $vars){$previous[$k]=[Environment]::GetEnvironmentVariable($k,'Process')}
Push-Location -LiteralPath $X
try{
 $env:PSModulePath='NATIVE_MODULES_REPLACE'
 $env:STUDIO_HANDOFF_SHA256=$pin
 if($步骤 -eq '登记'){
   if((Test-Path "$E\permit.json") -or (Test-Path "$E\measure1.cap") -or (Test-Path "$E\withdraw")){throw '登记已开始或已撤销，不可重跑'}
   & $py -I -B -S -X utf8 "$X\admin\register.py" $policy.change
 }else{
   $ops=@{'预检'='check';'状态'='status';'停止'='stop';'采样'='init';'启动'='start';'恢复'='recover';'复启'='start'}
   $arglist=@($ops[$步骤])
   if($步骤 -in '采样'){$arglist+='120'}
   if($步骤 -in '启动','恢复','复启'){
     if(!$确认现场 -or $确认现场 -cne $policy.change){throw '须经明确办公网授权并提供本次变更号。'}
     $arglist+=[string]$policy.host
     $arglist+=$确认现场
   }
   & $py -I -B -S -X utf8 "$X\control.py" @arglist
 }
 if($LASTEXITCODE){throw "未通过，退出码 $LASTEXITCODE。请保留证据，禁止重试。"}
}finally{
 Pop-Location
 foreach($k in $vars){[Environment]::SetEnvironmentVariable($k,$previous[$k],'Process')}
}
```

## 控制器源码模板

```python
"""Closed session owner. Requires an interactive local administrator; no background recovery."""
from pathlib import Path
import sys
X=Path(__file__).resolve().parent
sys.path.insert(0,str(X))
from basic import *
import msvcrt
from contextlib import contextmanager
from datetime import datetime as DT,timezone,timedelta
from operator_console import tree_digest
from capacity_preview import demand
from site_authority import STAFF_SETTINGS as cfg
from site_authority import current_cost,descriptor,PROFILE,DATABASE,MAX,measure,site_roots,APPROVAL,history_roots
BJ=timezone(timedelta(hours=8))
deadline=rules.until if rules else None
def path(tag,ext):return E/(tag+'.'+ext)
def sumspent():
 return current_cost(E)
def in_flight():
 return [p.stem for p in E.glob('*.cap') if not p.with_suffix('.charge').exists()]
def checked(p):
 assert p.resolve()==p and p.is_file() and p.stat().st_nlink==1
 return hashfile(p)
def check_files(static=False):
 seal=read(X/'release.json')
 assert seal['name']==X.name and not seal['production'] and seal['K2']=='pending'
 for n,h in seal['files'].items():
    assert checked(X/n)==h, n
 assert all(checked(X/k)==v for k,v in read(E/'entry.json')['pins'].items())
 assert checked(E/'guard.ps1')==seal['guard']
 assert set(p.relative_to(X).as_posix() for p in X.rglob('*') if p.is_file())==set(seal['files'])|{'release.json'}|set(read(E/'entry.json')['pins'])
 assert not any(p.is_junction() or p.is_symlink() for p in X.rglob('*'))
 info=read(X/'components.json')
 for row in info['external']:
    p=Path(row['path'])
    assert p.resolve()==p and hashfile(p)==row['sha'],p.name
 assert tree_digest(X/'station-lib/site-packages')==seal['driver']
 assert not (E/'withdraw').exists() and not (X/'withdraw').exists()
 if static:return seal
 assert rules is not None and policy(E,X)==rules
 assert checked(E/'permit.json')==read(E/'owner.json')['permit']
 permit=read(E/'permit.json')
 assert permit['files']['release.json']==checked(X/'release.json')
 assert permit['expires']==621355968000000000+deadline*10**7 and permit['instance']==(E/'instance-id').read_text()
 assert permit['py']==checked(Path(sys.executable))
 return permit
@contextmanager
def exclusive():
 with (E/'owner.lock').open('r+b') as f:
    msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
    try:yield
    finally:
        f.seek(0)
        msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
def previous():
 receipts=[read(p)for p in E.glob('service-*/exit.json') if (p.parent/'ready.json').exists()]
 return max(receipts,key=lambda r:r['observed'],default=None)
def controls():
 pending=in_flight()
 if len(pending)!=1:return None
 t,=pending
 if not path(t,'ready').is_file():return None
 row=read(path(t,'ready'))
 folder=E/row['control']
 assert folder.parent==E and folder.resolve()==folder and re.fullmatch('service-[0-9a-f]{32}',folder.name)
 assert read(folder/'ready.json')=={k:row[k]for k in ('origin','pid','epoch')}
 return t,row,folder
def status(stop=False):
 context=controls()
 print('独立营业候选 · 按批准范围核验 · 不授予发布资格',flush=True)
 print('本次预算已结算',round(sumspent(),3),'秒，另保留批准的安全收尾额度；活动代号',in_flight())
 if context is None:
    if stop:raise RuntimeError('未核实就绪宿主，禁止发出停止指令')
    current=previous()
    print('未确认可接单，上次退出状态',current['code']if current else '尚无')
    return
 tag,row,folder=context
 if (folder/'exit.json').exists():
    print('宿主已退出，核账中')
    return
 sig=path(tag,'request')
 if stop:
    if not sig.exists():note(sig,row)
    assert read(sig)==row
    print('已申请日终停止。仅当前一条可收尾，其余安全取消，等待释放与核账')
    return
 from live_io import precise_ns
 def age(p):
    stamp=p.stat().st_mtime_ns
    return (precise_ns()-stamp)/1e9
 alive=(0<=age(path(tag,'meter'))<3 and 0<=age(path(tag,'health'))<15)
 active=None;queue=set();reason=None;cache_stop=None
 log=folder/'service.jsonl'
 assert log.stat().st_size<=16*M
 for line in log.read_bytes().splitlines(keepends=True):
    if not line.endswith(b'\n'):continue
    rec=json.loads(line)
    event=rec['event']
    if event=='cache_rejected':cache_stop=(rec['number'],rec['required'],rec['capacity'])
    if event=='queue_initial':queue.update(rec['waiting'])
    if event=='committed_batch':queue.add(rec['batch'])
    if event=='dispatch':active=rec['batch'];queue.discard(active)
    if event=='batch_released':queue.discard(rec['batch']);active=None
    if event in ('blocked','supervision_stopped','drain_requested','stopped','admission_closed'):reason=event
 from office_group import read_feed
 try:
    office=read_feed(E/(tag+'.office-live.json'))
    live=read_feed(E/(tag+'.registered-live.json'))
    clock=time.time()
    alive=(alive and not (E/'office-stop').exists() and
           office['site_pin']==hashfile(E/'public/office.json') and office['checked'] is True
           and office['slot']==live['slot']==tag and office['epoch']==row['epoch']
           and office['owner_pid']==live['pid']==row['pid'] and live['active'] is True
           and live['healthy'] is True and live['permit']==hashfile(path(tag,'grant'))
           and 0<=clock-office['at']<14 and 0<=clock-live['at']<15)
 except Exception:
    alive=False
 left=read(path(tag,'grant'))['cutoff']-time.time()
 print('运行号',tag,'PID',row['pid'],'代际',row['epoch'],'工作台',row['origin']+'/video-editing')
 print('接单观察', '正常' if alive and not reason and left>0 and not sig.exists()and not (E/'withdraw').exists() else '已停或待核实',
       '停止原因',reason or ('已申请'if sig.exists()else '无已知异常'),'接单余秒',round(max(0,left)))
 print('最近事件推算待派发',len(queue),'当前批次',active,'F盘物理余量 MiB',shutil.disk_usage(site_roots(E)[1]).free//M)
 if cache_stop:
    print('最近一次原帧超额拒绝，目标号、所需帧、可用帧',*cache_stop)
 print('原帧文件缓存上限 MiB',cfg['cache_mib'])
 latest=path(tag,'allocations')
 if latest.exists():print('最近分配后共享池余量 MiB',json.loads(latest.read_bytes().splitlines()[-1])['result']['spare']//M)

def capacity():
 data,vol=descriptor(E,X)
 used=measure((E,X,*history_roots(E,X),*site_roots(E)[:2]))+512*M  # PG maximum, as in ledger()
 assert data["plan"]["cache_mib"]==cfg["cache_mib"]
 next_order=sum(demand(1024*M,20,cache_mib=cfg["cache_mib"]).values())
 free={k:shutil.disk_usage(k+':/').free for k in ('SYSTEM_DRIVE_REPLACE', 'DATA_DRIVE_REPLACE', 'WORK_DRIVE_REPLACE', 'MEDIA_DRIVE_REPLACE')}
 assert min(free.values())>10240*M and free['MEDIA_DRIVE_REPLACE']>10240*M+next_order
 assert min(free['DATA_DRIVE_REPLACE'],free['WORK_DRIVE_REPLACE'])>11264*M and used+next_order<=MAX
 print('扣除全额承诺后专属池余量 MiB',(MAX-used-next_order)//M,flush=True)
 return dict(used=used,reserved=next_order,limit=MAX,free=free)
def check_instance(action,reg):
 data,vol=descriptor(E,X)
 from cold_review import check_origin
 prior=E.parent/'PREVIOUS_SITE_REPLACE'
 check_origin(prior)
 assert all(checked(prior/k)==v for k,v in read(E/'takeover.json')['files'].items())
 from site_authority import previous_cold
 previous_cold(E)
 info=read(E/'fixture.json')
 pin=read(E/'own-id')
 assert pin['name']==reg['instance']==DATABASE and pin['id']==info['id'] and pin['base']==info['base']
 assert info['volume']==vol.binding and info['uid']==data['run']
 sealed=read(E/'persistent.json')
 assert all(checked(E/k)==value for k,value in sealed['files'].items())
 assert sealed['binding']==vol.binding and sealed['id']==X.name
 rec=previous()
 if rec:
    assert rec['closed'] and not rec['active'] and rec['instance']==DATABASE and rec['volume']==vol.binding
    assert rec['run']==info['uid'] and rec['processes']>0
 if action in ('start','recover'):
    assert bool(rec and rec['code'])==(action=='recover'),'正常运行和故障恢复必须区分'
 return dict(run=info['uid'],binding=vol.binding)
def invoke(action,cap,shift=None):
 assert c.windll.shell32.IsUserAnAdmin() and not in_flight(),'需管理员且无在途作业'
 assert action in ('init','start','recover')
 if action in ('init',):assert not list(E.glob('pg*.receipt')) and not (E/('consumed-'+action)).exists()
 resident=action in ('start','recover')
 assert (240<=cap<=rules.host if resident else 90<=cap<=120)
 permit=check_files()
 assert volume() and site_config['purpose']=='media'
 if resident:assert cap==cfg['host']==rules.host and permit['access']=='registered-staff/1'
 binding=check_instance(action,permit)
 if action=='init':assert not (E/'lock.json').exists()
 else:assert (E/'preflight.json').exists()
 pool=capacity()
 if resident:
    from site_business import await_policy
    assert shift and read(E/"public/policy.json")["window"]==shift
    decision=await_policy(E)
    assert decision["window"]==shift
    add(E/'admission-samples.jsonl',decision)
 spent=sumspent()
 permitted=rules.available(time.time(),spent,cap,resident)
 kind='init' if action=='init'else 'pg'
 tag=kind+str(time.time_ns())
 assert not os.path.lexists(root/tag) and not list(E.glob(tag+'.*'))
 assert time.time()*10**7+621355968000000000>=permit['issued']
 slot=path(tag,'cap')
 proof=path(tag,'deadline')
 print('运行代号',tag,action,'上限',cap,'秒',flush=True)
 tick=now();stamp=time.time()
 rc=-1
 note(E/('consumed-'+(tag if resident else action)),dict(slot=tag,permit=hashfile(E/'permit.json')))
 note(slot,dict(seconds=cap,resident=resident,action=action))
 try:
    grant=None
    if resident:
        window_now=rules.available(stamp,spent,cap,resident)
        expire=window_now.expires
        assert expire>stamp+120
        gr=dict(binding,window=shift,action=action,scope=PROFILE,slot=tag,start=stamp,seconds=cap,end=expire,
               cutoff=window_now.cutoff,monitor=X.name,instance=permit['instance'],
               driver=read(X/'release.json')['driver'],release=hashfile(X/'release.json'),
               lock=hashfile(E/'lock.json'),ledger=hashfile(E/'budget.json'),nonce=secrets.token_hex(16))
        from site_business import grant_scope
        grant_scope(gr,E,X,cap,spent)
        note(path(tag,'grant'),gr)
        grant=hashfile(path(tag,'grant'))
    if kind=='pg':write(path(tag,'own'),permit['instance'].encode())
    note(proof,dict(grant=grant,measured=stamp,slot=tag,action=action,until=deadline,spent=spent,
           cap=cap,pool=pool,release=hashfile(X/'release.json')))
    out=subprocess.run([sys.executable,'-I','-B','-S','-X','utf8',X/'start.py','supervise.py',
          hashfile(X/'supervise.py'),tag,hashfile(E/'permit.json'),hashfile(proof)],cwd=X,
          capture_output=True,timeout=cap+7,creationflags=subprocess.CREATE_NO_WINDOW)
    write(path(tag,'owner-output'),out.stdout+out.stderr)
    assert out.returncode==0, 'controller failed'
    outer=read(path(tag,'outer.json'))
    assert not out.returncode and not outer['forced'] and outer['active']==0 and outer['exit']==0 and outer['peak_bytes']<=2048*M
    assert read(path(tag,'closed')) and read(path(tag,'stats')) and 'OK' in path(tag,'log').read_text()
    if action=='init':
        assert len(read(E/(tag+'-cases.json')))==22
        note(E/'preflight.json',dict(init=tag,permit=hashfile(E/'permit.json'),lock=hashfile(E/'lock.json')))
    if kind=='pg':
        sealed=json.loads((E/permit['instance']/'sealed.jsonl').read_bytes().splitlines()[-1])
        assert sealed['state']=='stopped' and sealed['tag']==tag
    rc=0
    print('已结束，作业树活动进程为零，峰值 MiB',outer['peak_MiB'])
 finally:
    note(path(tag,'charge'),dict(seconds=round(now()-tick,3),exit=rc,start=stamp,observed=time.time()))
if __name__=='__main__':
 try:
    action=sys.argv[1]
    if action in ('status','stop'):
        assert len(sys.argv)==2
        status(action=='stop')
    elif action=='check':
        assert len(sys.argv)==2
        check_files(static=True)
        print('候选及依赖静态核对通过。此操作不启动数据库或监听。')
        if not (E/'permit.json').is_file():
            print('未登记本轮独立许可，保持停单。')
            raise SystemExit(23)
        rules=policy(E,X)
        deadline=rules.until
        reg=check_files()
        assert rules.since<=time.time()<deadline
        capacity()
        assert not in_flight()
        if (E/'own-id').exists():check_instance('audit',reg)
        print('离线身份与文件自检通过，未签发运行许可。启动仍需实时核对 BOOT、PG 和监护状态。')
    else:
        with exclusive():
            cap=int(sys.argv[2])
            if action=='init':
                assert len(sys.argv)==3
                invoke(action,cap)
            else:
                from staff_shift import window as live_window
                assert action in ('start','recover') and len(sys.argv)==4
                assert sys.argv[3]==APPROVAL and c.windll.shell32.IsUserAnAdmin() and not in_flight()
                assert cap==cfg['host']==rules.host
                permit=check_files()
                assert volume() and site_config['purpose']=='media'
                assert (E/'preflight.json').is_file() and read(E/'preflight.json')['permit']==hashfile(E/'permit.json')
                check_instance(action,permit)
                capacity()
                with live_window(E,X,permit,rules,cap,sumspent()) as session:
                    invoke(action,cap,session)
                print('宿主、监护和本次临时规则已收口。')
 except Exception as error:
    if sys.argv[1:2] not in (['status'],['check']):add(E/'control-errors.jsonl',err(error))
    print('未确认安全状态，保持停单。请检查本次证据区 control-errors.jsonl、对应运行日志、环境身份与余量。')
    raise SystemExit(24)
```
