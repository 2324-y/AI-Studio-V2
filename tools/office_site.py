"""Single-peer isolated session. No issuing, trust changes or firewall administration."""
import ctypes
import hashlib
import json
from pathlib import Path
import socket
import struct
import sys
import time
from threading import Lock

from barlink_studio.host_checks import require
from barlink_studio.secure_listener import office_plan, check_peer


def approved_site(data, run, now):
    require(type(data) is dict and set(data) == {
        "address","network","peer","upstream","external","since","until","session",
        "exe","program","approval","interface","certificate","mode"
    } and data["session"] == run and data["mode"] == "isolated-peer/1", "缺少现场变更单")
    require(type(data["since"]) is int and type(data["until"]) is int
            and data["since"] <= now < data["until"] <= data["since"] + 3300,
            "已超出现场授权窗口")
    require(type(data["interface"]) is int and data["interface"] > 0
            and all(type(data[k]) is str and len(data[k]) == 64
                    and all(c in "0123456789abcdef" for c in data[k])
                    for k in ("program","certificate","approval")), "登记不全")
    plan = office_plan(data["address"], data["network"], data["upstream"], data["external"])
    check_peer(plan, data["peer"])
    return plan


def interface_present(site):
    # IPv4 only. Interface index and address must remain paired.
    import ipaddress
    table = ctypes.windll.iphlpapi.GetIpAddrTable
    size = ctypes.c_ulong()
    if table(None, ctypes.byref(size), False) != 122 or not 4 <= size.value <= 1048576:
        return False
    buf = ctypes.create_string_buffer(size.value)
    if table(buf, ctypes.byref(size), False):
        return False
    ip = socket.inet_aton(site["address"])
    mask = ipaddress.IPv4Network(site["network"]).netmask.packed
    count, = struct.unpack_from("<I",buf)
    return sum(struct.unpack_from("<4sI4s",buf,4+i*24) == (ip,site["interface"],mask)
               for i in range(count)) == 1


class Boundary:
    """Any stale policy observation, address drift or missed deadline latches closed."""
    def __init__(self, data, run, evidence, stamp, cert):
        self.plan = approved_site(data,run,time.time())
        self.data,self.base,self.stamp = data,Path(evidence),stamp
        exe = Path(sys.executable).resolve()
        require(str(exe).casefold() == data["exe"].casefold()
                and hashlib.sha256(exe.read_bytes()).hexdigest() == data["program"]
                and hashlib.sha256(Path(cert).read_bytes()).hexdigest() == data["certificate"],
                "监听程序或证书不符")
        self.deadline = time.monotonic()+data["until"]-time.time()
        self.next,self.dead,self.lock = 0,False,Lock()

    def live(self):
        with self.lock:
            if self.dead:
                return False
            try:
                now,tick = time.time(),time.monotonic()
                if not self.data["since"] <= now < self.data["until"] or tick >= self.deadline:
                    raise ValueError
                if tick >= self.next:
                    self.next = tick + .35
                    status = json.loads((self.base/"office-live.json").read_bytes())
                    if (not interface_present(self.data) or status["pin"] != self.stamp
                            or status["ok"] is not True or not 0 <= now-status["at"] < 15
                            or any((self.base/name).exists() for name in ("SEALED","withdraw","office-stop"))):
                        raise ValueError
                return True
            except Exception:
                self.dead=True
                return False
