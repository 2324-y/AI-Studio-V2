"""A caller with a supervised CPU slot supplies the pinned local executable."""
import hashlib
import os
from pathlib import Path
import subprocess
import threading
import time


def cpu_preview(executable, digest):
    path = Path(executable)

    def render(source, check):
        end = time.monotonic()+18
        with path.open("rb") as binary:
            if not path.is_absolute() or hashlib.file_digest(binary, "sha256").hexdigest() != digest:
                raise ValueError("encoder")
        args = [path, "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "pipe",
                "-threads", "1", "-f", "mov", "-i", "pipe:0", "-map", "0:v:0", "-map", "0:a:0",
                "-map_metadata", "-1", "-filter_threads", "1", "-vf",
                "scale=540:960:flags=bicubic,setsar=1,drawbox=14:18:32:6:white@0.8:t=fill,"
                "drawbox=14:25:16:4:0x42ceb3:t=fill", "-c:v", "libx264", "-threads", "1",
                "-preset", "veryfast", "-crf", "23", "-maxrate", "1400k", "-bufsize", "1400k", "-pix_fmt", "yuv420p", "-bf", "0",
                "-g", "30", "-c:a", "aac", "-ar", "48000", "-b:a", "128k", "-movflags",
                "+frag_keyframe+delay_moov+default_base_moof", "-use_editlist", "1", "-f", "mp4", "pipe:1"]
        output = bytearray()
        errors = []
        check()
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env={k: v for k,v in os.environ.items() if k.upper() in
                                   {"WINDIR","SYSTEMROOT","TEMP","TMP"}},
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as p:
            def push():
                try:
                    with p.stdin:
                        if isinstance(source, bytes):
                            p.stdin.write(source)
                        else:
                            while block := source.read(256*1024):
                                p.stdin.write(block)
                except OSError as exc:
                    errors.append(exc)

            def pull():
                try:
                    with p.stdout:
                        while block := p.stdout.read(65536):
                            if len(output)+len(block) > 12*1024**2:
                                raise ValueError("limit")
                            output.extend(block)
                except (OSError, ValueError) as exc:
                    errors.append(exc)

            workers = [threading.Thread(target=f) for f in (pull, push)]
            try:
                for thread in workers:
                    thread.start()
                while p.poll() is None:
                    if errors or time.monotonic() >= end:
                        raise TimeoutError()
                    check()
                    try:
                        p.wait(.18)
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if p.poll() is None:
                    p.kill()
                p.wait(2)
                for thread in workers:
                    if thread.ident:
                        thread.join(1)
            if errors or p.returncode or any(t.is_alive() for t in workers) or time.monotonic() > end:
                raise ValueError("preview")
        return output
    return render
