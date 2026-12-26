"""CPU-only K2 media ports for a supervised local child.

Input paths are already pinned by the executor. No seek or frame interpolation.
The caller owns deadlines, the Job Object, output reservations and final disposal.
"""
from contextlib import contextmanager
from fractions import Fraction
import hashlib
import queue
import re
import subprocess
import threading
import zlib

from .candidate_qc import run
from .cut_contract import fingerprint, require, sha
from .volume import file_id, plain, read_pin


def _notes(pipe, out, stop):
    # Bound metadata storage independently of stderr volume. Never persist source paths.
    unit = None
    seq = 0
    try:
        for line in pipe:
            if b"Parsed_showinfo_" not in line:
                continue
            base = re.search(rb"config in time_base:\s*(\d+)/(\d+)", line)
            if base:
                require(unit is None, "decoder_reset")
                unit = Fraction(int(base[1]), int(base[2]))
            item = re.search(rb"\bn:\s*(\d+)\s+pts:\s*(-?\d+)\s+.*?checksum:([0-9A-Fa-f]{8})\b", line)
            if item:
                require(unit and int(item[1]) == seq < stop, "decoder_order")
                out.put((seq, int(item[2]), unit, int(item[3], 16)))
                seq += 1
    except Exception:
        out.put(False)
        for _ in pipe:
            pass
    finally:
        out.put(None)


@contextmanager
def decode_source(ff, path, clock, size, stop, current, *, threads=1):
    """Read original ordinal zero through stop. Pair showinfo with the actual stdout raster."""
    require(current() is True and type(stop) is int and 0 < stop <= len(clock.pts) <= 50000,
            "source_range")
    require(type(threads) is int and 1 <= threads <= 4, "decoder_threads")
    args = clock.stream_args(path, size, 0, stop)
    args[args.index("-threads")+1] = str(threads)
    args[args.index("-v")+1] = "info"
    args[args.index("-vf")+1] += ",format=yuv420p,showinfo"
    cmd = [ff, "-hide_banner", "-nostats", "-copyts", *args]
    length = size[0]*size[1]*3//2
    notes = queue.SimpleQueue()
    with read_pin(path, False), path.open("rb") as src:
        identity = file_id(plain(path))
        digest = hashlib.file_digest(src, "sha256").hexdigest()
        require(digest == clock.sha256, "source_identity")
        with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW) as proc:
            reader = threading.Thread(target=_notes, args=(proc.stderr, notes, stop), daemon=True)
            reader.start()

            def frames():
                for _ in range(stop):
                    require(current() is True, "stale")
                    image = proc.stdout.read(length)
                    item = notes.get(timeout=6)
                    require(item and len(image) == length, "decode_short")
                    n, pts, unit, checksum = item
                    require(unit == clock.unit and zlib.adler32(image, 0) == checksum, "raster_binding")
                    yield n, pts, image

            try:
                yield clock, digest, frames()
                require(not proc.stdout.read(1) and proc.wait(timeout=8) == 0, "decode_tail")
                reader.join(2)
                require(not reader.is_alive() and notes.get(timeout=1) is None, "decoder_notes")
                require(identity == file_id(plain(path)) and current() is True, "stale")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=4)
                reader.join(2)


def verify_ingress(report, writes, frame_bytes):
    """Check FFmpeg's independent demuxed raw frames, including PTS and exact length."""
    lines = report.decode("ascii").splitlines()
    for prefix, expected in (("#format:", "frame checksums"), ("#version:", "2"),
                             ("#hash:", "SHA256"), ("#media_type", "0: video"),
                             ("#codec_id", "0: rawvideo"), ("#dimensions", "0: 1080x1920")):
        require([s for s in lines if s.startswith(prefix)] == [prefix + " " + expected],
                "encoder_header")
    require(frame_bytes == 1080*1920*3//2, "encoder_size")
    require([s for s in lines if s.startswith("#tb ")] == ["#tb 0: 1/30"], "encoder_clock")
    rows = [s.split(",") for s in lines if s and not s.startswith("#")]
    require(rows and len(rows) == len(writes), "encoder_count")
    for n, (fields, digest) in enumerate(zip(rows, writes, strict=True)):
        require(len(fields) == 6 and tuple(map(int, fields[:5])) == (0, n, n, 1, frame_bytes)
                and fields[5].strip() == digest, "encoder_ingress")
    return sha(report)


def encode_video(ff, path, size, render):
    """Only the verifier may write this pipe. Return nothing until the child succeeds."""
    require(size == (1080, 1920), "encoder_size")
    args = [ff, "-nostdin", "-hide_banner", "-v", "error", "-xerror", "-n",
            "-f", "rawvideo", "-pixel_format", "yuv420p", "-video_size", "1080x1920",
            "-framerate", "30", "-i", "pipe:0", "-map", "0:v:0", "-c:v", "copy",
            "-hash", "sha256", "-f", "framehash", "pipe:1",
            "-map", "0:v:0", "-map_metadata", "-1", "-vf", "setsar=1", "-fps_mode", "passthrough",
            "-c:v", "libx264", "-preset", "veryfast", "-threads:v", "3", "-crf", "16",
            "-pix_fmt", "yuv420p", "-video_track_timescale", "90000", "-movflags", "+faststart",
            "-f", "mp4", path]
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW) as proc:
        # Both pipes must be drained concurrently even when the video exceeds one pipe buffer.
        reads = []
        def drain(pipe, limit):
            buf = bytearray()
            while data := pipe.read(8192):
                buf.extend(data[:max(0, limit+1-len(buf))])
            reads.append((pipe, bytes(buf)))
        watchers = [threading.Thread(target=drain, args=(p, limit), daemon=True)
                    for p, limit in ((proc.stdout, 512*1024), (proc.stderr, 4096))]
        for thread in watchers:
            thread.start()
        try:
            trace = render(proc.stdin)
            proc.stdin.close()
            require(proc.wait(timeout=15) == 0, "encoder_exit")
            for thread in watchers:
                thread.join(2)
            result = dict(reads)
            require(len(result) == 2 and not result[proc.stderr], "encoder_error")
            report = result[proc.stdout]
            require(len(report) <= 512*1024, "encoder_report")
            proof = verify_ingress(report, trace.writes, size[0]*size[1]*3//2)
            return trace, proof, report
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=4)
            for thread in watchers:
                thread.join(2)


def stream_identity(fp, path, expected_sha, count):
    """Bind decoder configuration, every video packet in decode order and presentation time."""
    import json
    with read_pin(path, False), path.open("rb") as src:
        entity = file_id(plain(path))
        require(hashlib.file_digest(src, "sha256").hexdigest() == expected_sha, "substitution")
        raw = run([fp, "-v", "error", "-protocol_whitelist", "file", "-format_whitelist", "mov",
                   "-select_streams", "v", "-show_packets", "-show_streams", "-show_data_hash", "sha256",
                   "-show_entries", "stream=codec_name,extradata_hash,time_base:packet=pts,dts,duration,size,data_hash",
                   "-of", "json", path])
        require(entity == file_id(plain(path)), "substitution")
    doc = json.loads(raw)
    stream, = doc["streams"]
    packets = doc["packets"]
    require(stream["codec_name"] == "h264" and stream["time_base"] == "1/90000"
            and re.fullmatch(r"SHA256:[0-9a-f]{64}", stream["extradata_hash"])
            and 0 < count == len(packets) <= 1800, "video_stream")
    rows = [(p["pts"], p["dts"], p["duration"], int(p["size"]), p["data_hash"]) for p in packets]
    require(sorted(p[0] for p in rows) == [i*3000 for i in range(count)]
            and all(dts == rows[0][1]+i*3000 and duration == 3000 and size > 0
                    and re.fullmatch(r"SHA256:[0-9a-f]{64}", digest)
                    for i, (_, dts, duration, size, digest) in enumerate(rows)), "video_packets")
    return fingerprint([stream["extradata_hash"], rows])
