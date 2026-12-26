"""Manual lifetime and registered physical storage, independent of supervisor generation."""
from dataclasses import dataclass
import hashlib
import json
import math
import re
from pathlib import Path
from service_window import Window

EPOCH = 621355968000000000

def require(flag):
    if not flag:
        raise ValueError("缺少本轮独立授权、身份不符或实际余量不足")

def digest(f):
    require(f.is_file() and f.stat().st_nlink==1 and f.resolve()==f)
    return hashlib.sha256(f.read_bytes()).hexdigest()

@dataclass(frozen=True)
class Limits:
    not_before:int
    until:int
    host:int
    ceiling:int
    closing:int
    scope:str
    previous:str

    def __post_init__(self):
        require(all(type(i) is int and i>0 for i in (self.not_before,self.until,self.host,self.ceiling,self.closing)))
        require(240<=self.host<=self.ceiling-self.closing and self.closing>=300)
        require(self.not_before+self.host<self.until and self.until<10**10)
        require(self.host*1000<0xffffffff)
        require(self.scope=='RELEASE-03-MANUAL-CLOSED/1')
        require(type(self.previous)is str and len(self.previous)==64 and bytes.fromhex(self.previous).hex()==self.previous)

    def available(self,stamp,used,cap,resident):
        require(all(type(i)in (int,float)and math.isfinite(i)for i in (stamp,used)))
        require(type(cap)is int and type(resident)is bool and self.not_before<=stamp and stamp+cap<self.until)
        require(0<=used and cap+used+self.closing<=self.ceiling)
        require(240<=cap<=self.host if resident else 90<=cap<=120)
        if resident:
            # This is the safety reserve inside the grant. There is no calendar close.
            return Window(stamp,stamp+cap-48-120,stamp+cap-48,120)

def policy(base,runtime):
    run=runtime.name
    f=base/'manual-limits.json'
    token=runtime/'permit.json'
    owner=json.loads((base/'owner.json').read_bytes())
    require(owner['permit']==digest(token))
    reg=json.loads(token.read_bytes())
    require(reg['version']=='BOOT-R2/1' and reg['run']==run==base.name)
    require(reg['files']['manual-limits.json']==digest(f))
    require(reg['files']['release.json']==digest(runtime/'release.json'))
    rule=Limits(**json.loads(f.read_bytes()))
    require(reg['scope']==rule.scope and reg['expires']==rule.until*10**7+EPOCH)
    require(rule.not_before*10**7+EPOCH<=reg['issued']<reg['expires'])
    require(reg['instance']==(base/'instance-id').read_text())
    if 'fresh.json' in reg['files']:
        for name in ('guard.ps1','anchor.json','disk.json','fresh.json'):
            require(reg['files'][name]==digest(base/name))
        require(rule.previous==reg['files']['fresh.json'])
        request=base/'authorization-request.json'
        require(reg['request']==digest(request) and reg['measurement']==digest(base/'measure1.pair'))
        proposal=json.loads(request.read_bytes())
        require(proposal['candidate']==reg['files']['release.json'] and
                (proposal['host'],proposal['ceiling'],proposal['until'])==(rule.host,rule.ceiling,rule.until))
        require(json.loads((base/'fresh.json').read_bytes())==dict(schema='fresh-local.1',run=run,
                instance=reg['instance'],request=reg['request'],purpose='test',production=False))
        require(not any((base/n).exists() for n in ('previous-stop.json','previous-state.json','withdraw')))
        if (base/'persistent.json').exists():
            require(storage(base)['id']==run)
        return rule
    require(rule.previous==digest(base/'previous-stop.json'))
    stop=json.loads((base/'previous-stop.json').read_bytes())
    require(stop['instance']==reg['instance'] and stop['closed'] is True and stop['code']==stop['active']==0 and stop['lease'] is None and stop.get('forced') is False)
    require(stop['volume']==json.loads((base/'persistent.json').read_bytes())['binding'])
    require(stop["run"]==json.loads((base/"fixture.json").read_bytes())["uid"])
    for name in ("storage.json", "persistent.json", "anchor.json", "previous-state.json",
                 "guard.ps1", "disk.json"):
        require(reg["files"][name]==digest(base/name))
    storage(base)
    return rule


def storage(base):
    key = json.loads((base/"storage.json").read_bytes())
    require(set(key)=={"id", "binding", "instance"})
    require(re.fullmatch(r"run-[0-9]{8}-[0-9]{6}-[a-f0-9]{8}", key["id"]) is not None)
    require(key["instance"]==(base/"instance-id").read_text())
    require(key["binding"]==json.loads((base/"persistent.json").read_bytes())["binding"])
    return key


def compare_boundary(prior, current):
    # Ignore the observer's varying wall clock, transaction snapshot string and local sample stamp.
    for key in ("usage", "records"):
        require(prior[key] == current[key])
    before, after = prior["facts"], current["facts"]
    fields = ("frontier", "films", "receipts", "batches", "registration", "occupied",
              "sent", "deleted", "retired", "reserved", "transfers", "epoch", "held")
    def canonical(row):
        return json.dumps(row, sort_keys=True, allow_nan=False)

    def shape(value):
        if type(value) is list:
            return sorted(canonical(v) for v in value)
        return canonical(value)

    require(all(shape(before[k]) == shape(after[k]) for k in fields))
    require(after["held"] == after["reserved"] == 0 and current["usage"]["ready"] is False)
