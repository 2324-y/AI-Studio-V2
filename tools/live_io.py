"""Per-run authority, exact-byte evidence writes and Windows process barriers."""
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import datetime
import hashlib
import json
import os
import re
import struct
import sys
import threading
import time
from uuid import UUID

from barlink_studio.host_checks import Boot, require
from barlink_studio.volume import Volume, plain, file_id, identify, fingerprint, read_pin

M = 1024**2
now = time.monotonic
TOOLS = Path(__file__).resolve().parent
guard = threading.RLock()


def read(path):
    return json.loads(path.read_bytes())


def sha(data):
    return hashlib.sha256(data).hexdigest()


def hashfile(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def J(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def write(path, raw):
    with path.open("xb") as out:
        require(out.write(raw) == len(raw), "证据写入不完整")
        out.flush()
        os.fsync(out.fileno())
    require(path.read_bytes() == raw, "证据回读失败")


def note(path, value):
    write(path, J(value).encode())


def add(path, data):
    with guard, path.open("ab") as out:
        raw = (J(dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(), **data))+"\n").encode()
        require(out.write(raw) == len(raw), "日志写入失败")
        out.flush()


def elapsed(start):
    return round(now()-start, 6)


def idle(tick):
    buf = c.create_string_buffer(48)
    require(c.windll.kernel32.QueryInformationJobObject(None, 1, buf, 48, None), "进程树查询失败")
    count, running, ended = struct.unpack_from("III", buf, 36)
    tick("barrier", total=count, active=running, ended=ended)
    require(count >= 1 and running == 1 and ended <= count-1, "进程树仍有占用")
    return count


class LabVolume(Volume):
    """Nested, non-production volume. Registration must name the exact directory and marker."""
    def verify(self):
        a = self.anchor
        require(self.purpose == "test" and self.root.is_absolute()
                and self.root.name == "Barlink-DEV03-"+self.volume_id.hex
                and self.root.parent.name == a["slot"]
                and self.root.parent.parent.name == "work"
                and self.root.parent.parent.parent.name == a["run"]
                and self.root.parents[4].name == "BarlinkLab"
                and self.root.parents[3].name == (
                    "RELEASE-03" if a.get("profile") == "closed/1" else "RELEASE-02")
                and self.root.parents[4].parent == Path(self.root.anchor)
                and all(p.resolve() == p and not p.is_junction() and not p.is_symlink()
                        for p in [self.root, *self.root.parents])
                and self.root.parent.stat().st_ino == a["home"]
                and file_id(plain(self.root.parent.parent, True)) == a["scratch"]
                and self.identity == identify(self.root.anchor)
                and fingerprint(self.identity) == self.device
                and file_id(plain(self.root, True)) == self.root_id, "隔离卷身份不符")
        marker = self.root / "test.id"
        require(file_id(plain(marker)) == a["mid"] and plain(marker).st_size <= 256
                and marker.read_bytes() == ("test:"+self.marker).encode(), "隔离卷标记不符")

    def create(self, key, read_block, size, checksum):
        identity = super().create(key, read_block, size, checksum)
        self.register_file(key, identity, size, checksum)
        return identity

    def register_file(self, key, ident, size, checksum):
        add(self.journal, dict(key=key.hex, id=ident, size=size, sha=checksum))


def bind(root, a, journal=None):
    fs = identify(root.anchor)
    require(fs == a["fs"] and fs["disk"] != identify(TOOLS.anchor)["disk"], "工程盘与媒体盘必须分开")
    vol = LabVolume(UUID(a["vid"]), root/a["slot"]/("Barlink-DEV03-"+a["vid"]),
                    fs, fingerprint(fs), a["rid"], a["marker"], "test")
    object.__setattr__(vol, "anchor", a)
    object.__setattr__(vol, "journal", journal)
    vol.verify()
    return vol


def precise_ns():
    value=c.c_ulonglong()
    c.windll.kernel32.GetSystemTimePreciseAsFileTime(c.byref(value))
    return (value.value-116444736000000000)*100


class Observer:
    def __init__(self, config):
        self.dir = Path(config["log"])
        self.tag = config["slot"]
        self.signature = config["lock"]
        self.kernel = config["kernel"]
        self.run = config["monitor"]
        self.meter = self.dir/(self.tag+".meter")
        self.health = self.dir/(self.tag+".health")
        self.limit = config["end"]
        self.control = Path(config["control"])
        self.pid = os.getpid()
        self.log_limit = config.get("log_mib",32)
        require(type(self.log_limit) is int and 1<=self.log_limit<=32, "运行日志额度无效")
        require(self.run == self.dir.name and re.fullmatch("[a-z]+[0-9]+", self.tag)
                and self.dir.resolve() == self.dir and self.control.resolve() == self.control
                and self.control.parent == self.dir, "监护目录未绑定")

    def live(self):
        try:
            # NTFS writes are finer than time.time() on CPython 3.12 Windows.
            sampled = self.meter.stat().st_mtime_ns
            checked = self.health.stat().st_mtime_ns
            withdrawn = (self.dir/"withdraw").exists()
            stamp = precise_ns()
            age, health = stamp - sampled, stamp - checked
            ok = (0 <= age < 3_000_000_000 and 0 <= health < 15_000_000_000
                  and not withdrawn and stamp < self.limit*1_000_000_000)
            if not ok:
                self.tick("monitor_rejected", meter_ns=age, health_ns=health,
                          withdrawn=withdrawn, expired=stamp >= self.limit*1_000_000_000)
            return ok
        except OSError:
            return False

    def boot(self):
        from datetime import datetime as DT, timezone, timedelta
        lock = read(self.dir/"lock.json")
        row = json.loads((self.dir/"trail.jsonl").read_bytes().splitlines()[-1])
        fact = row["point"]
        stamp = self.kernel
        require(self.live() and row["verdict"] == "ALLOW" and row["tag"] == self.tag
                and fact["run"] == self.run and fact["auth"] == lock["auth"]
                and row["hash"] == self.signature == hashfile(self.dir/"lock.json")
                and all(fact[k] == lock[k] for k in ("machine", "wmi", "ev"))
                and fact["ev"]["record"] == stamp["event"] and fact["ev"]["start"] == stamp["kernel"]
                and fact["wmi"] == stamp["dmtf"], "启动身份失效，请检查监护记录")
        wmi = DT.strptime(fact["wmi"][:21], "%Y%m%d%H%M%S.%f").replace(
            tzinfo=timezone(timedelta(minutes=int(fact["wmi"][21:]))))
        require(wmi == DT.fromisoformat(stamp["utc"]), "系统启动时钟不一致")
        return Boot(lock["machine"], stamp["event"], DT.fromisoformat(stamp["kernel"]),
                    wmi.astimezone(timezone.utc), fact["ev"]["digest"])

    def tick(self, event, **kw):
        log = self.control/"service.jsonl"
        record = dict(event=event, host_pid=self.pid, **safe_fields(kw))
        with guard:
            size = len(J(record).encode("utf8")) + 256
            require((log.stat().st_size if log.exists() else 0)+size <= self.log_limit*M,
                    "运行日志已达上限，停止接单并保留记录")
            add(log, record)


def safe_fields(data):
    if isinstance(data,dict):
        out={}
        for key,value in data.items():
            sensitive=key.lower().replace("-","_") in (
                "auth","password","cookie","authorization","csrf","x_csrf_token",
                "session","key_material","token","secret","pin","private_key")
            if key=="lease" and value is not None:
                sensitive=not (type(value) is dict and set(value)=={"task","attempt","instance","version"})
            out[key]="[redacted]" if sensitive else safe_fields(value)
        return out
    if isinstance(data,(tuple,list)):
        return [safe_fields(v) for v in data]
    return data
