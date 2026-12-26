import sys,os,json,http.client,time,re
from pathlib import Path
from uuid import UUID
import ctypes
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from barlink_studio.volume import Volume,identify,plain,file_id,fingerprint,read_pin
from barlink_studio.workers.cleanup import clean_one
assert __debug__ and not ctypes.windll.shell32.IsUserAnAdmin()
assert not any(k.upper().startswith('PG') for k in os.environ)
assert not {'barlink_studio.accounts','psycopg','barlink_studio.core'}&sys.modules.keys()
msg=sys.stdin.buffer.read(4097);assert len(msg)<=4096
d=json.loads(msg)
if d.get("purpose")=="media":
    root=Path(d["root"])
    key=UUID(d["volume"])
    base=Path(d["media"])
    assert 0<d["count"]<=60 and root.is_absolute() and root.parent==Path(root.anchor)
    assert root.name=="Barlink-Cache-"+key.hex and base.parent==root.parent
    assert base.name=="Barlink-Media-"+key.hex and file_id(plain(root,True))==d["scratch"]
    fs=identify(root.anchor)
    assert fs==d["fs"]
    vol=Volume(key,base,fs,fingerprint(fs),d["id"],d["marker"],"media")
    vol.verify()
    assert vol.binding==d["binding"] and file_id(plain(base/"media.id"))==d["mid"]
else:
    assert "purpose" not in d
    assert re.fullmatch('Barlink-DEV03-[a-f0-9]{32}',d['directory'])
    assert re.fullmatch(r'[a-z]+[0-9]+',d['slot']) and 0<d['count']<=60
    root=Path(d["root"])
    assert root.is_absolute() and root.name=="work" and root.parents[2].name=="BarlinkLab" and root.resolve()==root
    home=root/d['slot']
    assert home.stat().st_ino==d['home'] and home.resolve()==home and not home.is_junction()
    base=home/d['directory']
    class TestVolume(Volume):
     def verify(self):
        assert self.root==base and self.root.parent==home and home.stat().st_ino==d["home"] and base.resolve()==base and self.identity==d["fs"]
        assert self.identity==identify(root.anchor) and file_id(plain(base,True))==self.root_id
        assert file_id(plain(base/'test.id'))==d['mid'] and (base/'test.id').read_bytes()==('test:'+self.marker).encode()
        assert file_id(plain(root,True))==d['scratch']
    fs=identify(root.anchor)
    vol=TestVolume(UUID(d['volume']),base,fs,fingerprint(fs),d['id'],d['marker'],'test')
events=[]
def call(op,data):
 body=json.dumps(dict(worker=d['worker'],op=op,data=data)).encode()
 assert len(body)<=4096
 c=http.client.HTTPConnection('127.0.0.1',d['port'],timeout=4)
 try:
    c.request('POST','/janitor',body,{'Authorization':d['secret']})
    r=c.getresponse();reply=json.loads(r.read(4097))
    events.append(dict(op=op,at=time.time(),status=r.status))
    assert r.status==200
    return reply
 finally:c.close()
with read_pin(root,True):
 result=[]
 for n in range(d['count']):
    vol.verify()
    if vol.purpose=="media":
        assert file_id(plain(root,True))==d["scratch"] and file_id(plain(base/"media.id"))==d["mid"]
    row=clean_one(vol,call)
    if row=={"waiting":True} and row["waiting"] is True:
        break
    assert row==dict(state='DELETED')
    result.append(row)
assert 'psycopg'not in sys.modules
print(json.dumps(dict(pid=os.getpid(),events=events,result=result,waiting=len(result)<d["count"],credentialsAbsent=True)))
