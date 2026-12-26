"""本机只读快照。仅白名单元数据，结果不证明进程退出、可接单或有恢复资格。"""
import sys,json,hashlib,re,time,stat,os
from pathlib import Path
def safe(p,folder=False):
    s=p.lstat()
    if (getattr(s,'st_file_attributes',0)&1024 or p.resolve(strict=True)!=p
        or not (stat.S_ISDIR(s.st_mode) if folder else stat.S_ISREG(s.st_mode) and s.st_nlink==1)):
        raise ValueError('identity')
    return s
def snapshot(root):
    safe(root,True)
    report={'format':'admin-observe/1','at_ns':time.time_ns(),'authority':'NONE','slots':[]}
    caps=sorted(p for p in root.glob('pg*.cap') if re.fullmatch(r'pg[0-9]{1,24}\.cap',p.name))
    report['total']=len(caps)
    report['active_unverified']=sum(not p.with_suffix('.charge').exists() for p in caps)
    for cap in caps[-4:]:
        tag=cap.stem
        row={'slot':tag,'observations':{}}
        report['slots'].append(row)
        for ext in ('cap','ready','meter','health','request','charge','office-live.json','registered-live.json'):
            p=root/(tag+'.'+ext)
            try:
                s=safe(p)
                info={'mtime_ns':s.st_mtime_ns,'bytes':s.st_size}
                if s.st_size<=131072:
                    data=p.read_bytes()
                    b=safe(p)
                    if (s.st_ino,s.st_mtime_ns,s.st_size)!=(b.st_ino,b.st_mtime_ns,b.st_size) or len(data)!=s.st_size:
                        raise ValueError('changed')
                    info['sha256']=hashlib.sha256(data).hexdigest()
                    if ext in ('ready','charge','office-live.json','registered-live.json'):
                        fields=json.loads(data)
                        for k in ('pid','epoch','code','active','healthy','checked','seconds','peak','processes','closed'):
                            v=fields.get(k)
                            if type(v) in (int,bool,float) and -1e16<v<1e16:info[k]=v
                else:info['detail']='SIZE_LIMIT'
            except FileNotFoundError:info='ABSENT'
            except (OSError,ValueError,AttributeError,RecursionError):info='UNKNOWN'
            row['observations'][ext]=info
    return report
if __name__=='__main__':
    if len(sys.argv)!=2:sys.exit(2)
    try:print(json.dumps(snapshot(Path(sys.argv[1])),sort_keys=True,allow_nan=False))
    except Exception:print('UNKNOWN',file=sys.stderr);sys.exit(3)
