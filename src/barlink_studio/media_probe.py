"""Local-only track validation. Never use a display name or user-supplied URL."""

import hashlib
import json
import subprocess
import threading
from contextvars import ContextVar


_FULL_CHECK = ContextVar("full_visual_check", default=None)
from fractions import Fraction
from pathlib import Path

from .volume import Refused, plain, require


class Probe:
    def __init__(self, binaries, observer=None, *, video_threads=1):
        require(type(video_threads) is int and 1 <= video_threads <= 4, "limits")
        self.video_threads = video_threads
        self.paths = {}
        self.observe = observer
        for name in ("ffmpeg", "ffprobe"):
            path, expected = binaries[name]
            file = Path(path)
            require(file.is_absolute() and file.name == name + ".exe" and
                    plain(file).st_size <= 256 * 1024**2, "tool")
            with file.open("rb") as fp:
                require(hashlib.file_digest(fp, "sha256").hexdigest() == expected, "tool")
            self.paths[name] = (file, plain(file))

    def _mp4_seconds(self, path):
        """Only the current fully probed HEVC track can claim the UHD window."""
        return 25 if _FULL_CHECK.get() == path else 10

    @staticmethod
    def uhd(track):
        w, h = track["width"], track["height"]
        return (type(w) is int and type(h) is int and min(w, h) >= 2160
                and max(w, h) >= 3840 and track["codec_name"] == "hevc")

    def _deadline(self, name, args):
        if (name == "ffmpeg" and self.video_threads == 4 and "-noautorotate" in args
                and "-format_whitelist" in args and args[args.index("-format_whitelist")+1] == "mov"
                and args[-3:] == ["-f", "null", "-"]):
            limit = self._mp4_seconds(Path(args[args.index("-i")+1]))
            require(type(limit) is int and 1 <= limit <= 25, "limits")
            return limit
        return 10

    def call(self, name, args, budget=262144):
        timeout = self._deadline(name, args)
        executable, info = self.paths[name]
        now = plain(executable)
        require((now.st_ino, now.st_size, now.st_mtime_ns) ==
                (info.st_ino, info.st_size, info.st_mtime_ns), "tool")
        proc = subprocess.Popen([str(executable), "-v", "error", "-max_alloc", "67108864", *args],
                                shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
        data = bytearray()
        errors = []

        def drain(stream, diagnostic):
            try:
                while block := stream.read1(65536):
                    if diagnostic or len(data) + len(block) > budget:
                        errors.append(True)
                        proc.kill()
                        break
                    data.extend(block)
            except OSError:
                errors.append(True)

        readers = [threading.Thread(target=drain, args=(s, i)) for i, s in
                   enumerate((proc.stdout, proc.stderr))]
        for thread in readers:
            thread.start()
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            proc.wait(timeout=3)
            errors.append(True)
        finally:
            for thread in readers:
                thread.join(3)
            proc.stdout.close()
            proc.stderr.close()
            if self.observe:
                self.observe(name, proc.returncode, len(data))
        if timed_out and self.observe:
            self.observe("timeout", proc.returncode, len(data))
        require(not errors and proc.returncode == 0 and not any(t.is_alive() for t in readers), "decode")
        return bytes(data)

    def inspect(self, path, role, suffix, seconds):
        try:
            return self._tracks(path, role, suffix, seconds)
        except (ValueError, TypeError, KeyError, ZeroDivisionError, OverflowError):
            raise Refused("timeline") from None

    def _tracks(self, path, role, suffix, seconds):
        require(path.is_absolute() and plain(path).st_size > 0, "format")
        container = {"wav": "wav", "flac": "flac", "mp3": "mp3", "mp4": "mov", "mov": "mov",
                     "png": "png_pipe", "jpg": "jpeg_pipe", "jpeg": "jpeg_pipe"}
        require(suffix in container, "format")
        self_contained = ["-protocol_whitelist", "file", "-format_whitelist", container[suffix],
                          "-threads", "1", "-i", str(path)]
        probe = json.loads(self.call("ffprobe", [*self_contained, "-show_entries",
            "format=format_name:stream=index,codec_name,codec_type,sample_rate,duration_ts,"
            "time_base,width,height:stream_disposition=attached_pic", "-of", "json"]))
        require(container[suffix] in probe["format"]["format_name"].split(","), "format")
        streams = probe["streams"]
        moving = [s for s in streams if s["codec_type"] == "video" and
                  s["disposition"]["attached_pic"] != 1]
        audio = [s for s in streams if s["codec_type"] == "audio"]
        cmd = ["-nostdin", "-xerror", *self_contained]
        if role == "VISUAL":
            require(moving and suffix in {"mp4", "mov", "png", "jpg", "jpeg"}, "format")
            v = moving[0]
            require(0 < v["width"] * v["height"] <= 33554432, "format")
            if suffix == "mov":
                require(len(moving) == 1 and v["codec_name"] == "hevc" and
                        (v["width"], v["height"]) == (1920, 1080), "format")
            if suffix in {"mp4", "mov"}:
                require(int(v["duration_ts"]) > 0, "timeline")
                # Operator setting for a single decoder, never taken from a request.
                if self.video_threads > 1:
                    cmd[cmd.index("-threads")+1] = str(self.video_threads)
                    # Null output tests every coded frame. Rotation is applied by the bound
                    # display-clock adapter, never to an unused copy of the decoded raster.
                    cmd[:0] = ["-filter_threads", "1", "-noautorotate"]
            token = _FULL_CHECK.set(path if suffix == "mp4" and self.uhd(v) else None)
            try:
                self.call("ffmpeg", cmd + ["-map", f"0:{v['index']}", "-threads", "1",
                                           "-f", "null", "-"])
            finally:
                _FULL_CHECK.reset(token)
            return None, None
        require(role in {"NARRATION", "REFERENCE", "BGM", "SFX"} and not moving and
                len(audio) == 1 and suffix in {"wav", "flac", "mp3"}, "audio_only")
        stream = audio[0]
        rate = int(stream["sample_rate"])
        require(0 < rate <= 192000, "timeline")
        unit = Fraction(stream["time_base"]) * rate
        limit = seconds if role == "NARRATION" else 600
        pcm = self.call("ffmpeg", cmd + ["-map", f"0:{stream['index']}", "-vn", "-ac", "1",
                        "-threads", "1", "-f", "s16le", "-"], min(33554432, (limit+1)*rate*2))
        samples = len(pcm) // 2
        require(samples > 0 and len(pcm) % 2 == 0, "timeline")
        if suffix == "mp3":
            packets = json.loads(self.call("ffprobe", [*self_contained, "-select_streams", "a:0",
                "-show_packets", "-show_entries", "packet=duration:packet_side_data=skip_samples,"
                "discard_padding", "-of", "json"], 2097152))["packets"]
            raw = sum(int(p["duration"]) for p in packets) * unit
            skipped = sum(int(x.get("skip_samples", 0)) + int(x.get("discard_padding", 0))
                          for p in packets for x in p.get("side_data_list", ()))
            require(raw - skipped == samples, "timeline")
        else:
            require(int(stream["duration_ts"]) * unit == samples, "timeline")
        require(samples <= limit * rate, "duration")
        return samples, rate
