"""One Windows job per trusted process entry, nested under the independent host monitor.

The trusted child reads a private stdin packet before it imports an engine, opens a
database or starts children. The parent withholds that packet until job assignment.
"""

import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
import os
import struct
import subprocess
import time


@dataclass(frozen=True)
class Exit:
    pid: int
    code: int
    forced: bool
    active: int
    processes: int
    peak: int

    def clean(self):
        return self.code == 0 and not self.forced and not self.active and self.processes > 0


def _call(name, result, *args):
    function = getattr(c.WinDLL("kernel32", use_last_error=True), name)
    function.restype, function.argtypes = result, list(args)

    def checked(*values):
        value = function(*values)
        if not value:
            raise c.WinError(c.get_last_error())
        return value
    return checked


def run(command, packet, env, *, cwd, seconds, memory_mib):
    """No shell, automatic restart, inherited credentials, or ambient environment."""
    if (os.name != "nt" or c.sizeof(c.c_void_p) != 8 or type(packet) is not bytes
            or not packet or type(seconds) is not int or not 0 < seconds <= 90
            or type(memory_mib) is not int or not 0 < memory_mib <= 2048
            or not command or not os.path.isabs(command[0])
            or list(command[1:4]) != ["-I", "-B", "-S"]
            or not env or any(key.upper().startswith("PG") for key in env)):
        raise ValueError("进程边界未配置")
    h, d, p = w.HANDLE, w.DWORD, c.c_void_p
    close = _call("CloseHandle", int, h)
    query = _call("QueryInformationJobObject", int, h, d, p, d, p)
    kill = _call("TerminateJobObject", int, h, d)
    job = _call("CreateJobObjectW", h, p, p)(None, None)
    child = None
    forced = False
    try:
        limits = c.create_string_buffer(144)
        struct.pack_into("I", limits, 16, 0x2200)
        struct.pack_into("Q", limits, 120, memory_mib * 1024**2)
        _call("SetInformationJobObject", int, h, d, p, d)(job, 9, limits, 144)
        child = subprocess.Popen(command, cwd=cwd, env=env, close_fds=True,
                                 creationflags=subprocess.DETACHED_PROCESS,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        handle = _call("OpenProcess", h, d, w.BOOL, d)(0x1101, False, child.pid)
        try:
            _call("AssignProcessToJobObject", int, h, h)(job, handle)
            member = w.BOOL()
            _call("IsProcessInJob", int, h, h, p)(handle, job, c.byref(member))
            if not member.value or child.poll() is not None:
                raise RuntimeError("进程树未受控")
        finally:
            close(handle)
        try:
            output, errors = child.communicate(packet, timeout=seconds)
        except subprocess.TimeoutExpired:
            forced = True
            kill(job, 124)
            output, errors = child.communicate(timeout=3)
        totals = c.create_string_buffer(48)
        end = time.monotonic() + 2
        while True:
            query(job, 1, totals, 48, None)
            processes, active = struct.unpack_from("II", totals, 36)
            if not active:
                break
            if time.monotonic() >= end:
                raise RuntimeError("进程树尚未释放")
            forced = True
            kill(job, 125)
            time.sleep(.02)
        query(job, 9, limits, 144, None)
        peak, = struct.unpack_from("Q", limits, 136)
        return Exit(child.pid, child.returncode, forced, active, processes, peak), output, errors
    finally:
        close(job)
        if child is not None and child.poll() is None:
            child.kill()
            child.wait(timeout=3)
