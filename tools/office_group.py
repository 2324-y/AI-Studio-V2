"""Pinned office entry. No issuing, network mutation, key loading or fallback to test mode."""
from hashlib import sha256
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
from threading import Lock
import time

from barlink_studio.host_checks import require
from barlink_studio.secure_listener import checked_peers, office_plan
from office_site import interface_present


def unique(items):
    result = dict(items)
    require(len(items) == len(result), "重复配置字段")
    return result


def load_blob(path, limit=65536):
    path = Path(path)
    require(path.is_absolute() and path.resolve(strict=True) == path and path.is_file()
            and path.stat().st_nlink == 1, "非独立的本机文件")
    with path.open("rb") as f:
        data = f.read(limit+1)
    require(0 < len(data) <= limit, "登记文件长度异常")
    return data


def read_feed(feed, *, pause=time.sleep, tick=time.monotonic):
    # os.replace may transiently deny a Windows reader during rename. No fallback,
    # renewal, prior value, or retry of the transaction guarded by the observation.
    require(feed.name.endswith((".registered-live.json",".office-live.json")) or
            feed.name=="office-live.json","非监护文件")
    deadline=tick()+.09
    for i in range(6):
        try:
            require(feed.is_absolute() and feed.parent.resolve(strict=True)==feed.parent,"监护目录重定向")
            # Python's Windows CRT may map sharing violations to EACCES without
            # winerror. Take the read handle before evaluating replaceable metadata.
            with feed.open("rb") as stream:
                stat=os.fstat(stream.fileno())
                require(feed.resolve(strict=True)==feed and not feed.lstat().st_file_attributes & 1024
                        and stat.st_nlink==1 and os.path.samestat(stat,feed.stat()), "监护文件身份异常")
                data=stream.read(65537)
                require(0<len(data)<=65536, "监护记录长度异常")
        except PermissionError as exc:
            handled=(getattr(exc,"winerror",None) in (5,32,33)
                     or (getattr(exc,"winerror",None) is None and exc.errno==13))
            if i==5 or not handled or tick()+.01>=deadline:
                raise
            pause(.01)
            continue
        require(tick()<=deadline or i==0,"快照换代超时")
        return json.loads(data,object_pairs_hook=unique)


def digest(data):
    return sha256(data).hexdigest()


def pin(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def routes(site):
    """Derive both layers from the same source; a subnet alone never grants a connection."""
    require(site["version"] == "office-peers/1" and type(site["enabled"]) is bool and type(site["peers"]) is list
            and type(site["interface"]) is int and site["interface"] > 0, "来源登记无效")
    net = ipaddress.IPv4Network(site["network"])
    require(any(net.subnet_of(ipaddress.IPv4Network(n))
                for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")), "非办公私网")
    plan = office_plan(site["address"], site["network"], site["upstream"], site["external"])
    peers = tuple(sorted(checked_peers(plan, tuple(site["peers"]))))
    require(site["origin"] == plan["origin"] and plan["upstream"][0] == "127.0.0.1",
            "登记来源与 TLS 入口不符")
    require(pin(site["program"]) and pin(site["leaf_der"]) and pin(site["issuer_der"])
            and pin(site["cert_file"]) and re.fullmatch("BLV2-[A-Za-z0-9-]{8,64}",site["rule_name"]),
            "程序、规则或证书标识缺失")
    profile = site.get("profile","Private")
    require(profile in ("Private","Public"), "网络配置文件未登记")
    if profile == "Public":
        # Active staff must also bind these exact peers to admin-pinned approvals.
        narrow=(site.get("peer_exception")=="restricted-single/1"
                and len(peers)==1 and site.get("approved_peer")==peers[0])
        staff=(site.get("peer_exception")=="staff-explicit/1"
               and site.get("approved_peers")==list(peers)
               and site.get("peers")==list(peers) and len(peers)>0
               and site.get("access")=="registered-staff/1"
               and site.get("approved_peer") is None)
        require((narrow or staff) and site["rule_name"]=="BLV2-"+site["change"]+"-Allow"
                and site.get("deny_name")=="BLV2-"+site["change"]+"-Block"
                and site.get("adapter"), "公用网卡必须逐地址核准")
    rule = dict(name=site["rule_name"], protocol="TCP", direction="Inbound", action="Allow",
                profile=profile, enabled=True, edge="Block", interface=site["interface"],
                local=site["address"], port=site["external"], remote=list(peers),
                exe=site["exe"], program=site["program"], store="PersistentStore")
    return plan, peers, rule


def complement(hosts):
    numbers=sorted(int(ipaddress.IPv4Address(s)) for s in hosts)
    require(numbers and len(numbers)==len(set(numbers)) and 1<numbers[0] and numbers[-1]<2**32-2,
            "地址重复或不可用")
    out=[]
    left=0
    for stop in numbers+[1<<32]:
        if left<stop:
            a,b=map(ipaddress.IPv4Address,(left,stop-1))
            out.append(str(a) if a==b else f"{a}-{b}")
        left=stop+1
    return sorted(out)


def deny_rule(site, allowed):
    require(allowed==routes(site)[2] and allowed["profile"]=="Public", "非授权的额外规则")
    remote = complement(allowed["remote"])
    return dict(allowed,name=site["deny_name"],action="Block",remote=remote)


def checked_rule(expected, observed):
    # Store adapter supplies single-host IPv4s, never a CIDR, LocalSubnet or wildcard.
    observed = dict(observed)
    require(type(observed["remote"]) is list, "缺少有效来源")
    observed["remote"] = sorted(observed["remote"])
    require(type(observed["interface"]) is int and type(observed["port"]) is int
            and observed["enabled"] is True and observed == expected, "防火墙与应用层来源不一致")


def rollback_plan(site, creation, inventory, change, pin_from_owner, listener_count):
    """Pure ownership check. No administrative operations."""
    require(type(listener_count) is int and listener_count == 0 and pin(pin_from_owner)
            and digest(creation) == pin_from_owner, "先核实退出和原始变更回执")
    receipt = json.loads(creation, object_pairs_hook=unique)
    require(receipt["change"] == change and receipt["created_here"] is True and receipt["id"]
            and receipt["previously_absent"] is True and len(inventory) == 1,
            "规则非本次创建或归属不清")
    require(site["change"] == change, "变更归属不一致")
    rule = routes(site)[2]
    checked_rule(rule, receipt["rule"])
    current, = inventory
    require(current["id"] == receipt["id"], "禁止按名称撤回其他规则")
    checked_rule(rule, current["rule"])
    return dict(store=rule["store"], object_id=receipt["id"], execute=False)


def listeners(plan):
    # GetExtendedTcpTable, AF_INET / TCP_TABLE_OWNER_PID_ALL. Never dial a port.
    import ctypes as c
    import socket
    import struct
    wanted = {plan["front"][1],plan["upstream"][1]}
    api = c.WinDLL("iphlpapi").GetExtendedTcpTable
    size = c.c_ulong()
    require(api(None,c.byref(size),0,2,5,0)==122 and 4<=size.value<2**22, "TCP 表不可用")
    size.value += 65536
    blob = c.create_string_buffer(size.value)
    require(api(blob,c.byref(size),0,2,5,0)==0, "TCP 表读取失败")
    count, = struct.unpack_from("<I",blob)
    require(4+24*count<=size.value<=len(blob), "TCP 表长度异常")
    result = []
    for j in range(count):
        state,ip,port,_,_,pid = struct.unpack_from("<6I",blob,4+24*j)
        port = socket.ntohs(port & 65535)
        if state==2 and port in wanted:
            result.append([socket.inet_ntoa(struct.pack("<I",ip)),port,pid])
    return sorted(result)


def observations(site, expected, obs, grant, now):
    require(obs["checked"] is True and obs["conflicts"] == [] and obs["site_pin"] == grant["site_pin"]
            and all(obs[k] == grant[k] for k in ("run","slot","epoch","change","rule_id"))
            and type(obs["at"]) in (int,float) and 0 <= now-obs["at"] < 15
            and obs["at"] >= grant["since"] and
            ((expected["profile"]=="Private" and obs["private_interface"] is True) or
             (expected["profile"]=="Public" and obs.get("network_category")=="Public"
              and obs.get("adapter")==site["adapter"] and obs.get("rule_store_match") is True
              and obs.get("firewall_enforced") is True and grant.get("block_id")
              and grant["block_id"]!=grant["rule_id"] and obs.get("block_id")==grant["block_id"])),
            "监管样本过期、越界或规则冲突")
    require(expected==routes(site)[2], "现场规则不属于当前变更")
    if expected["profile"]=="Public":
        checked_rule(deny_rule(site,expected),obs["effective_block"])
    checked_rule(expected, obs["effective_rule"])
    cert = obs["certificate"]
    require(cert["chain_ok"] is True and cert["key_match"] is True and cert["server_auth"] is True
            and cert["ips"] == [site["address"]] and cert["leaf_der"] == site["leaf_der"]
            and cert["issuer_der"] == site["issuer_der"] and cert["file_sha"] == site["cert_file"]
            and cert["before"] <= now < grant["until"] < cert["after"], "证书范围或期限错误")


class Registered:
    """The caller supplies the independently verified allocation, not request JSON."""
    def __init__(self, runtime_site, cert, evidence, grant, monitor):
        self.grant = dict(grant)
        raw = load_blob(runtime_site)
        site = self.site = json.loads(raw,object_pairs_hook=unique)
        require(grant["scope"] == "office-peers/1" and grant["action"] == "start"
                and grant["site_pin"] == digest(raw) and grant["rule_id"] and grant["change"]
                and all(grant[k] for k in ("epoch","slot","run"))
                and site["enabled"] is True and site["change"] == grant["change"]
                and type(grant["since"]) is int and type(grant["until"]) is int
                and grant["since"] <= time.time() < grant["until"], "缺少独立办公网许可")
        self.plan, self.peers, self.rule = routes(site)
        exe = Path(sys.executable).resolve(strict=True)
        require(str(exe).casefold() == site["exe"].casefold() and digest(exe.read_bytes()) == site["program"]
                and digest(load_blob(cert)) == site["cert_file"], "监听身份不符")
        self.root = Path(evidence)
        self.file = runtime_site
        self.monitor = monitor
        self.limit = time.monotonic()+grant["until"]-time.time()
        self.lock = Lock()
        self.dead = False
        self.next = 0
        self.bound = False

    def live(self):
        with self.lock:
            if self.dead:
                return False
            try:
                g = self.grant
                now,tick = time.time(), time.monotonic()
                require(g["since"] <= now < g["until"] and tick < self.limit and self.monitor() is True,
                        "办公许可失效")
                if tick >= self.next:
                    require(not any((self.root/v).exists() for v in ("SEALED","withdraw","office-stop"))
                            and interface_present(self.site) and digest(load_blob(self.file)) == g["site_pin"],
                            "网卡或现场变更")
                    feed = self.root.parent/(g["slot"]+".office-live.json") if g.get("separate") else self.root/"office-live.json"
                    obs = read_feed(feed)
                    now=time.time()
                    require(now<g["until"] and time.monotonic()<self.limit,"办公授权已结束")
                    observations(self.site, self.rule, obs, g, now)
                    require(obs["owner_pid"] == os.getpid(), "宿主身份变化")
                    if self.bound:
                        require(listeners(self.plan) == sorted(self.expected_listeners()), "监听漂移")
                    self.next = min(tick+.35,tick+15-(now-obs["at"]))
                return True
            except Exception:
                self.dead = True
                return False

    def expected_listeners(self):
        return [[*self.plan[k],os.getpid()] for k in ("front","upstream")]

    def ready(self):
        # A pre-bind check must not stand in for evidence of both active listeners.
        with self.lock:
            require(listeners(self.plan) == sorted(self.expected_listeners()), "监听不属于本进程")
            self.bound = True
            self.next = 0
        require(self.live(),"未取得双监听归属，拒绝就绪")

    def arguments(self):
        require(self.live(), "办公入口未获准")
        require(not listeners(self.plan),"预期端口已被占用")
        return dict(office=self.plan, access=(self.peers,self.live), admitted=self.admitted)

    def admitted(self):
        with self.lock:
            return self.bound and not self.dead
