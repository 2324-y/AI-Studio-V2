"""Immutable inputs of one manually approved start. Included in the release map, no live defaults."""
from pathlib import Path
from datetime import datetime,timezone,timedelta
import json,re,time
CONFIG=Path(__file__).with_name("staff.json")
def unique(pairs):
    d=dict(pairs)
    if len(pairs)!=len(d):raise ValueError("重复的管理员配置键")
    return d
def config(path=CONFIG):
    if not __debug__ or path.resolve(strict=True)!=path or path.stat().st_nlink!=1:
        raise ValueError("登记文件路径不符")
    raw=path.read_bytes()
    d=json.loads(raw,object_pairs_hook=unique)
    if d.get("enabled") is not True:raise RuntimeError("正式接线副本已禁用，未完成独立批准")
    keys={'enabled','site','change','host','budget','reserve','since','until','boot_event','previous_event','prior','cache_mib','day'}
    if set(d)!=keys or not re.fullmatch('site-[0-9a-f]{16}-staff-[0-9a-f]{12}',d['site']) or not re.fullmatch('R03-[A-Z0-9-]{3,46}',d['change']):
        raise ValueError("新运行编号或授权标识错误")
    if not all(type(d[n])is int for n in ('host','budget','reserve','since','until','boot_event','previous_event','cache_mib')):
        raise ValueError("数值范围错误")
    if not (0<d['previous_event']<d['boot_event'] and d['cache_mib'] in (1344,4096) and
            d['reserve']>=300 and type(d['prior']) in (int,float) and 0<=d['prior'] and
            240<=d['host'] and d['host']*1000<0xffffffff and d['host']+90+120+90+60+d['reserve']+d['prior']<=d['budget']
            and d['since']+d['host']+90+120+90+60<d['until']):
        raise ValueError("启动身份或累计授权不足")
    day=lambda t:datetime.fromtimestamp(t,timezone(timedelta(hours=8))).strftime("%Y%m%d")
    if day(d['since'])!=day(d['until']) or d['day']!=day(d['since']):
        raise ValueError("授权不允许跨日")
    return d
def within(d,seconds):
    t=time.time()
    if not (type(seconds) is int and seconds>=0 and d['since']<=t<t+seconds+1<d['until']):
        raise RuntimeError('不在授权范围或退出期限不足')
