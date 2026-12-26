"""Isolated administrator control. No upload, Worker, SQL or business-state access."""
import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import time

import json
from barlink_studio.host_checks import require
from live_io import J, read, note
from live_guard import host_window

HERE = Path(__file__).resolve().parent
ENTRY = HERE / "studio_host.py"
now = time.perf_counter
H, D, P = w.HANDLE, w.DWORD, c.c_void_p


def api(name, result, *args):
    fn = getattr(c.WinDLL("kernel32", use_last_error=True), name)
    fn.argtypes, fn.restype = args, result
    return fn


def ok(value):
    if not value:
        raise c.WinError(c.get_last_error())


def close(handle):
    return api("CloseHandle", w.BOOL, H)(handle)


def rows(file):
    return list(map(json.loads,file.read_bytes().splitlines())) if file.is_file() else []
def active(handle):
    buf=c.create_string_buffer(48)
    ok(api('QueryInformationJobObject',int,H,D,P,D,P)(handle,1,buf,48,None))
    return struct.unpack_from('III',buf,36)
def invoke(command):
    return [sys._base_executable,'-I','-B','-S','-X','utf8',ENTRY,command]
def env():
    return {k:v for k,v in os.environ.items() if k.upper() in (
        'SYSTEMROOT','WINDIR','SYSTEMDRIVE','USERPROFILE','PROCESSOR_ARCHITECTURE','TEMP','TMP','TMPDIR',
        'MKL_NUM_THREADS','OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','NUMEXPR_NUM_THREADS','CUDA_CACHE_DISABLE',
        'CUDA_VISIBLE_DEVICES','HF_HUB_OFFLINE','OPENCV_OPENCL_RUNTIME')}


class Administrator:
    """Authority supplies a short-lived private pipe configuration and monitors this parent."""
    def __init__(self, config, binding, end, safe, *, principal=None):
        self.principal = principal
        self.where = Path(config["control"])
        require(not sys.flags.optimize and sys.flags.isolated and not c.windll.shell32.IsUserAnAdmin()
                and config["production"] is False and config["K2"] == "pending"
                and 0 < end-now() <= host_window(config) and self.where.resolve()==self.where
                and self.where.parent==Path(config["log"]) and not any(self.where.iterdir())
                and re.fullmatch("service-[0-9a-f]{32}", self.where.name),
                "请核对标准用户、隔离授权、监护窗口及本次独占控制目录")
        self.config = config.copy()
        self.binding = binding
        self.end, self.safe = end, safe
        self.job = self.proc = None
        self.crashed = False
        self.exit = None

    def 启动V2(self, cert):
        return self._launch(cert, None)

    def 恢复V2(self, cert, previous):
        require(previous and previous["code"] and previous["closed"] and previous["active"]==0
                and previous["instance"]==self.config["instance"] and previous["volume"]==self.binding
                and previous["run"]==self.config["run"] and previous["observed"]<=time.time_ns(),
                "上次退出、实例或卷的证明不符，保持停单")
        return self._launch(cert, previous)

    def watch(self,check,limit=660):
        start=now()
        while now()<self.end-12 and now()-start<limit:
            self.safe()
            require(self.proc.poll() is None, "宿主已停止，请查看本次诊断")
            if check():return
            time.sleep(.14)
        raise RuntimeError('phase_deadline')
    def _launch(self, cert, previous):
        self.safe()
        require(not self.proc and set(cert)=={"cert","key"}, "启动状态或证书参数错误")
        mode='恢复V2' if previous else '启动V2'
        self.init=time.time_ns()
        if self.config.get("profile")=="registered-acceptance/1":
            require(callable(self.principal), "正式运行身份未配置")
            p=self.proc=self.principal(self.config,invoke(mode),HERE,env())
        else:
            require(self.principal is None, "封闭模式不接受外部身份")
            p=self.proc=subprocess.Popen(invoke(mode),cwd=HERE,env=env(),stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                   stderr=subprocess.PIPE,creationflags=subprocess.DETACHED_PROCESS)
        payload = J(dict(self.config,**cert,previous=previous)).encode()
        self.config.pop("auth", None)
        require(len(payload) <= 262144 and p.stdin.write(payload)==len(payload), "启动参数写入失败")
        p.stdin.close()
        self.watch(lambda:(self.where/'tree.json').exists(),6)
        handle=read(self.where/'tree.json')
        assert handle['pid']==p.pid
        job=H()
        if self.principal:
            # Use the actual launch handle, never reopen a recycled PID.
            obtain=H()
            ok(api("DuplicateHandle",int,H,H,H,P,D,w.BOOL,D)(
                H(-1),p._handle,H(-1),c.byref(obtain),0,False,2))
        else:
            obtain=api('OpenProcess',H,D,w.BOOL,D)(0x1040,False,p.pid)
        ok(obtain)
        try:
            ok(api('DuplicateHandle',int,H,H,H,P,D,w.BOOL,D)(obtain,H(handle['value']),H(-1),c.byref(job),0,False,2))
            self.job=job
            member=w.BOOL()
            ok(api('IsProcessInJob',int,H,H,P)(obtain,job,c.byref(member)))
            assert member.value and active(job)[1]==1
        finally:ok(close(obtain))
        note(self.where/'attached',dict(pid=p.pid))
        self.watch(lambda:(self.where/'ready.json').exists(),21)
        data=read(self.where/'ready.json')
        require(data["pid"]==p.pid and data["epoch"], "宿主未就绪")
        self.epoch = data["epoch"]
        return data

    def request_stop(self):
        if self.proc and self.proc.poll() is None and not self.crashed and (self.where/'ready.json').exists():
            signal=self.where/'stop'
            if not signal.exists():
                stopped=subprocess.run(invoke('停止V2'),input=str(self.where).encode(),capture_output=True,
                          cwd=HERE,env=env(),creationflags=subprocess.CREATE_NO_WINDOW,timeout=5)
                assert not stopped.returncode
            require(read(signal)==dict(pid=self.proc.pid),'停止信号与宿主不匹配')

    def 停止V2(self):
        if self.exit is not None:
            return self.exit
        p=self.proc
        if p is None:return
        try:
            self.request_stop()
            p.wait(timeout=max(.5,min(85,self.end-now()-4)))
        finally:
            if self.job:
                if active(self.job)[1]:
                    ok(api('TerminateJobObject',int,H,D)(self.job,126))
                    for _ in range(100):
                        if active(self.job)[1]==0:break
                        time.sleep(.025)
                count,n,abnormal=active(self.job)
                assert n==0
                ok(close(self.job))
                self.job=None
            else:count,n,abnormal=0,None,None
        out,err=p.stdout.read(),p.stderr.read()
        events=rows(self.where/'service.jsonl')
        leases=[r['lease'] for r in events if r['event']=='holding']
        data=dict(pid=p.pid,instance=self.config['instance'],volume=self.binding,run=self.config['run'],
             code=p.returncode,closed=n==0,active=n,observed=time.time_ns(),opened=self.init,processes=count,
             lease=leases[-1] if leases else None,forced=self.crashed,stderr=len(err),stdout=len(out),
             stack=re.findall(r'([a-z_0-9]+.py)", line (\d+)',err.decode('utf8','replace'))[-9:])
        note(self.where/'exit.json',data)
        self.exit=data
        data_ok = not p.returncode and n==0 and events and events[-1]['event']=='stopped'
        if not self.crashed:
            require(data_ok, "宿主异常退出，保持停单，请核对退出证据并执行恢复")
        return data

