"""Offline staff grant adapter. Only protected, separately pinned owner decisions.
No trial can be upgraded. K2 policy decisions are outside the media evidence.
"""
from pathlib import Path
from math import isfinite
from hashlib import sha256
from barlink_studio.host_checks import require
from registered_accounts import STAFF, account_mode
from office_group import load_blob, unique, pin, routes
from service_window import Window
import json

DECISIONS = ("opening_approval", "k2_approval")
FORBIDDEN = {"trial","new_orders","allowed_inputs","single_trial","video_limits","pause_encoder",
             "deny_output","pool_pin","group"}

def protected(path, expected):
    raw = load_blob(Path(path))
    require(pin(expected) and sha256(raw).hexdigest()==expected, "批准文件与管理员固定摘要不符")
    return json.loads(raw,object_pairs_hook=unique)

def verify_report(base, digest):
    """Read the endorsed, bounded original. Evidence is never a production permit."""
    evidence = protected(base/'technical.json',digest)
    require(evidence.get('server')=='MATCH' and evidence.get('production') is False
            and evidence.get('K2')=='pending' and type(evidence.get('frames')) is int
            and evidence['frames']>0 and evidence.get('decoded')==evidence['frames'],
            "独立复核依据缺失或无法与受限实测对齐")
    return evidence


def decisions(paths, pins, run, binding, release, site_pin, valid_at, end):
    require(len(set(pins.values()))==2 and set(pins)==set(paths)==set(DECISIONS)
            and pin(site_pin) and pin(release), "开放和质检决策须独立登记")
    result={}
    for name in DECISIONS:
        item = protected(paths[name],pins[name])
        require(item["kind"]==name and item["scope"]==STAFF and item["decision"]=="APPROVED"
                and type(item["id"]) is str and item["id"].strip() and item["run"]==run
                and item["binding"]==binding and item["release"]==release and item["site_pin"]==site_pin
                and type(item["since"]) is int and type(item["until"]) is int
                and item["since"]<=valid_at<end<=item["until"], "营业或外部质检批准超期、错绑")
        if name=="k2_approval":
            require(item["standard"]=="external-k2/1" and pin(item["evidence_sha256"]), "未绑定独立质检依据")
        result[name]=item
    require(result[DECISIONS[0]]["id"]!=result[DECISIONS[1]]["id"], "重复批准记录")
    return result


def bounds(limits, start, cap, spent):
    require(type(start) in (int,float) and isfinite(start) and all(type(limits[k]) is int
            for k in ('host','since','until','budget','reserve')) and type(spent) in (int,float)
            and isfinite(spent) and type(cap) is int and 0<=spent and limits["reserve"]>=300
            and cap==limits['host'] and 240<=cap and cap*1000<0xffffffff
            and limits["since"]<=start and start+cap<limits["until"]
            and spent+cap+limits["reserve"]<=limits["budget"], "营业时限或余额不符，禁止回落试验短档")
    return Window(start,start+cap-168,start+cap-48,120)

def office(site, slot, run, binding, pinned, observed, now):
    cfg=protected(site,pinned)
    plan,peers,allow=routes(cfg)
    require(cfg['access']==STAFF and cfg['enabled'] is True and cfg["peers"]==list(peers)
            and cfg['approved_peers']==list(peers) and "approved_peer" not in cfg
            and cfg['since']<=now<cfg['until'] and peers, "未核准办公来源")
    require(observed['site_pin']==pinned and observed['checked'] is True and not observed['conflicts']
            and observed['rule_store_match'] is True and observed['firewall_enforced'] is True
            and 0<=now-observed['at']<12 and observed['rule_id']==allow['name']
            and observed['effective_rule']==allow, "办公策略或采样不符")
    if cfg["profile"]=="Public":
        from office_group import deny_rule
        require(observed['block_id']==cfg['deny_name'] and observed['effective_block']==deny_rule(cfg,allow),
                "公用网卡缺少互补阻断证明")
    return dict(site=str(site),grant=dict(change=cfg['change'],run=run,slot=slot,separate=True,
        scope='office-peers/1',action='start',site_pin=pinned,binding=binding,since=cfg['since'],
        until=cfg['until'],rule_id=allow['name'],block_id=observed.get('block_id')))


def admission(boot, registration, evidence_dir, authority_pins, *, now, start, cap, spent, run, binding, observed, slot):
    # The administrator's protected handoff, never a parameter from the workbench.
    from barlink_studio.volume import fingerprint
    site = evidence_dir/'public'/'office.json'
    plan = registration['plan']
    require(boot['access']==registration['access']==STAFF and
            boot['files']['release.json']==plan['release'] and boot['instance']==plan['database']
            and boot['version']=='BOOT-R2/1' and boot['scope']=='registered-acceptance/1'
            and boot['production'] is False and boot['K2']=='pending'
            and plan['media']['binding']==binding and plan['channels']==1 and plan['tree_mib']==2048
            and plan['cache_mib']==boot['cache_mib'] and plan['render_lease']==50
            and not any(set(m) & FORBIDDEN for m in (boot,registration,plan)),
            "营业范围不匹配，不得继承试剪授权")
    limits = boot['staff_limits']
    window = bounds(limits, start, cap, spent)
    require(limits['since']*10**7+621355968000000000==boot['issued'] and
            limits['until']*10**7+621355968000000000==boot['expires']
            and start<=now<window.cutoff and boot['staff_pins']==authority_pins
            and set(authority_pins)==set(DECISIONS)|{'site','technical'}, "营业基线不符")
    pins={k:authority_pins[k] for k in DECISIONS}
    docs={k:evidence_dir/(k+'.json') for k in DECISIONS}
    owner=decisions(docs,pins,run,binding,plan['release'],authority_pins['site'],start,start+cap)
    require(owner['k2_approval']['evidence_sha256']==authority_pins['technical']
            and all(owner[k]['change']==boot['change'] for k in DECISIONS)
            and limits_match(owner['opening_approval'],limits), "批准范围、时长或原独立复核记录不符")
    verify_report(evidence_dir,authority_pins['technical'])
    cfg=protected(site,authority_pins['site'])
    require(cfg['change']==boot['change'] and cfg['session']==boot['run']==evidence_dir.name
            and cfg['since']<=start<window.expires<cfg['until'], "办公网许可不足")
    group=office(site,slot,run,binding,authority_pins['site'],observed,now)
    return window,group,owner

def issue_slot(gr, registration, group, approvals, permit, window, authority, activation_pin, terms_pin):
    # Immutable grant contents only. The existing controller still owns the one-use slot, clock and Job.
    from barlink_studio.volume import fingerprint
    require(gr['action'] in ('start','recover') and gr['end']==window.expires
            and gr['cutoff']==window.cutoff and gr['start']==window.opens and gr['seconds']==permit['staff_limits']['host']
            and gr['binding']==registration['plan']['media']['binding'] and gr['release']==registration['plan']['release']
            and gr['slot']==group['grant']['slot'] and gr['monitor']==permit['run'] and gr['run']==group['grant']['run']
            and gr['scope']==permit['scope'] and gr['instance']==permit['instance'] and not (set(gr)&FORBIDDEN)
            and all(pin(p) for p in (activation_pin,terms_pin,gr['lock'],gr['ledger'])),
            "签发请求与启动窗口、身份或卷不符")
    gate=dict(gr,format='registered-slot/2',access=STAFF,registration=fingerprint(registration),
              office=fingerprint(group),activation=activation_pin,deadline_pin=terms_pin,**approvals)
    account_mode(registration,gate,authority)
    return gate


def reconcile(master, authority, gate, registration, paid, config):
    # Validate the immutable decision hashes against the BOOT anchor and the same raw owner records.
    from barlink_studio.volume import fingerprint
    require(registered(master,authority,gate,registration,config), "试验参数不可作为正式营业授权")
    b=Path(config['log'])
    pins=master['staff_pins']
    require(set(pins)==set(DECISIONS)|{'site','technical'} and pin(pins['technical'])
            and pins['site']==config['office_group']['grant']['site_pin']
            and config['office_group']['site']==str(b/'public'/'office.json')
            and gate['office']==fingerprint(config['office_group']), "办公网或独立验收基线不符")
    verify_report(b,pins['technical'])
    signoff=decisions({k:b/(k+'.json') for k in DECISIONS},{k:pins[k] for k in DECISIONS},
                      gate['run'],gate['binding'],gate['release'],pins['site'],gate['start'],gate['start']+gate['seconds'])
    limits=master['staff_limits']
    require(all(signoff[k]==authority[k]==gate[k] and signoff[k]['change']==master['change'] for k in DECISIONS)
            and limits_match(signoff['opening_approval'],limits) and signoff['k2_approval']['evidence_sha256']==pins['technical']
            and all(limits[k]==authority[k] for k in ('since','until','host','budget','reserve'))
            and config['cache_mib']==master['cache_mib']==registration['plan']['cache_mib'],
            "营业授权与实际执行不符")
    window=bounds(limits,gate['start'],paid['cap'],paid['spent'])
    require(window.expires==gate['end'] and window.cutoff==gate['cutoff'] and gate['seconds']==limits['host'],
            "运行时限不匹配")
    return True


def registered(master,authority,gate,data,config):
    return (all(x.get('access')==STAFF for x in (master,authority,gate,data))
            and not any(FORBIDDEN.intersection(x) for x in (master,authority,gate,data,config,data['plan'])))


def limits_match(decision, actual):
    fixed=decision['limits']
    return (set(fixed)==set(actual)=={'host','since','until','budget','reserve'}
            and all(fixed[k]==actual[k] for k in ('host','until','budget','reserve'))
            and type(fixed['since']) is int and fixed['since']<=actual['since'])


def endorsement(base, pins, reg, boot, uid, limits, change):
    """Registration uses only the owner's independent pins from the protected handoff."""
    require(set(pins)==set(DECISIONS)|{'technical','site'} and all(pin(v)for v in pins.values()),
            "缺少独立的现场、质检或开放批准")
    require(reg['access']==STAFF and boot['files']['release.json']==reg['plan']['release']
            and boot['change']==change and boot['instance']==reg['plan']['database']
            and not (FORBIDDEN.intersection(reg) or FORBIDDEN.intersection(boot)),
            "拒绝从试验登记升级")
    verify_report(base,pins['technical'])
    site=protected(base/'public/office.json',pins['site'])
    routes(site)
    require(site['access']==STAFF and site['session']==base.name==boot['run'] and
            site['change']==change and site['enabled'] is True and site['peers']==site['approved_peers'],
            "工作台和登记范围不一致")
    documents=decisions({n:base/(n+'.json') for n in DECISIONS}, {k:pins[k]for k in DECISIONS},
                        uid,reg['plan']['media']['binding'],reg['plan']['release'],pins['site'],
                        limits['since'],limits['until'])
    require(all(v['change']==change for v in documents.values())
            and limits_match(documents['opening_approval'], limits)
            and documents['k2_approval']['evidence_sha256']==pins['technical'],
            "同版本质检、现场开放或运行时限缺失")
    return dict(boot,access=STAFF,staff_limits=limits,staff_pins=pins)


def bind_execution(gr,registration,base,master,pins,now,cap,spent,obs,authorization,model):
    from barlink_studio.volume import fingerprint
    window,group,owner=admission(master,registration,base,pins,now=now,start=gr['start'],cap=cap,
        spent=spent,run=gr['run'],binding=gr['binding'],observed=obs,slot=gr['slot'])
    limits=master['staff_limits']
    require(pin(authorization) and pin(model), "启动锁或模型身份缺失")
    draft=dict(gr,registration=fingerprint(registration),office=fingerprint(group),
               authorization=authorization,model_pin=model)
    extra=dict(version='BOOT-R2/1',production=False,K2='pending',change=master['change'],
               access=STAFF,**limits,**owner,**{k:draft[k] for k in
               ('scope','instance','registration','office','monitor','release','slot','run','binding')})
    terms=dict(measured=gr['start'],slot=gr['slot'],action=gr['action'],spent=spent,
               cap=cap,release=gr['release'],until=limits['until'])
    return draft,group,extra,terms,owner,window
