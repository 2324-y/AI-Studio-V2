"""Integer presentation clocks. The caller supplies a registered video stream, never a URL."""
from bisect import bisect_right
from dataclasses import dataclass
from fractions import Fraction
import json
import re


class MappingUnknown(ValueError):
    """Evidence is not sufficient to identify a display interval."""


def _need(condition):
    if not condition:
        raise MappingUnknown("mapping_unknown")


def _integer(value):
    _need(type(value) in (str, int) and re.fullmatch(r"-?\d+", str(value)))
    return int(value)


def probe_video(source):
    """Arguments for a trusted executor. Demux only the selected local movie."""
    return ["-v", "error", "-threads", "1", "-protocol_whitelist", "file",
            "-format_whitelist", "mov", "-select_streams", "v:0", "-show_streams",
            "-show_frames", "-show_entries",
            "stream=index,codec_type,width,height,sample_aspect_ratio,display_aspect_ratio,time_base,start_pts,"
            "duration_ts,nb_frames:stream_disposition=attached_pic:stream_tags=rotate:"
            "stream_side_data=rotation,displaymatrix:frame=stream_index,pts,duration,"
            "pkt_duration,pict_type,decode_error_flags,width,height", "-of", "json", source]


def probe_interior(source):
    """A full decode with packet provenance. Never seek past decoder references."""
    args = probe_video(source)
    pos = args.index("-show_entries") + 1
    args[pos] = args[pos].replace("frame=stream_index,", "frame=stream_index,pkt_pos,pkt_size,")
    return args


@dataclass(frozen=True)
class DisplayClock:
    version: str
    sha256: str
    stream: int
    width: int
    height: int
    rotation: int
    sar: Fraction | None
    unit: Fraction
    pts: tuple[int, ...]
    tail: int

    proof: object | None = None

    @property
    def source_sar(self):
        return self.sar

    @property
    def effective_sar(self):
        if self.proof is None:
            return self.sar
        self.proof.binding(self)
        return self.proof.effective

    @property
    def aspect(self):
        sar = self.effective_sar
        _need(sar is not None)
        ratio = Fraction(self.width, self.height) * sar
        return 1 / ratio if self.rotation % 180 else ratio

    def display(self, width_limit, height_limit):
        """Bake orientation once, preserving display aspect to the nearest even pixel."""
        _need(min(width_limit, height_limit) >= 2)
        height = min(Fraction(height_limit), width_limit / self.aspect)
        return tuple(max(2, round(n / 2) * 2) for n in (height * self.aspect, height))

    def video_args(self, source, size, *, coded_only=False):
        return self._video(source, size, coded_only, 0, None)

    def _video(self, source, size, coded_only, begin, stop):
        prefix = ""
        if self.proof is not None:
            self.proof.binding(self)
        if stop is not None or getattr(self.proof, "interior", False):
            stop = len(self.pts) if stop is None else stop
            prefix = f"trim=start_frame={begin}:end_frame={stop},"
        w, h = size
        _need(all(type(n) is int and 2 <= n <= 4096 and n % 2 == 0 for n in size))
        if coded_only:
            _need(size == ((self.height, self.width) if self.rotation % 180
                           else (self.width, self.height)))
        else:
            _need(abs(self.aspect * h - w) <= 1 + self.aspect)
        rot = {0: "", 90: "transpose=cclock,", 180: "hflip,vflip,", 270: "transpose=clock,"}
        return ["-v", "error", "-nostdin", "-xerror", "-threads", "1", "-filter_threads", "1",
                "-noautorotate", "-protocol_whitelist", "file", "-format_whitelist", "mov",
                "-i", source, "-map", f"0:{self.stream}", "-an", "-sn", "-dn",
                "-vf", prefix + rot[self.rotation] + f"scale={w}:{h}:flags=bicubic,setsar=1",
                "-fps_mode", "passthrough", "-pix_fmt", "yuv420p", "-threads", "1",
                "-f", "rawvideo", "pipe:1"]

    def stream_args(self, source, size, begin, stop):
        """Check the actual display fit, never compare the coded raster to the canvas."""
        _need(self.display(*size) == size)
        return self.range_args(source, size, begin, stop)

    def range_args(self, source, size, begin, stop):
        """Decode from the start in display order. Trim by ordinal before fitting."""
        _need(type(begin) is int and type(stop) is int and 0 <= begin < stop <= len(self.pts))
        return self._video(source, size, False, begin, stop)

    def clock_fields(self):
        # DEV-06 stores integer ticks per second. Preserve the original offset.
        fields = dict(ticks=self.unit.denominator,
                      pts=[p * self.unit.numerator for p in (*self.pts, self.tail)])
        if self.proof is not None:
            fields["display"] = self.proof.binding(self)
        return fields

    def matches(self, item):
        """Require both sides of the binding. A legacy clock cannot replay a bound plan."""
        return ("display" in item) == (self.proof is not None) and all(
            item.get(k) == value for k, value in self.clock_fields().items())

    def index(self, elapsed):
        _need(type(elapsed) in (int, Fraction))
        tick = self.pts[0] + elapsed / self.unit
        _need(self.pts[0] <= tick < self.tail)
        return bisect_right(self.pts, tick) - 1

    def proxy(self, instants):
        """Return all contributions, unique K1 anchors, and a per-proxy anchor index."""
        if self.proof is not None:
            self.proof.binding(self)
        full, anchors, positions = [], [], []
        prev = None
        for t in instants:
            _need(len(full) < 50000 and (prev is None or prev < t))
            f = self.index(t)
            if not anchors or f != anchors[-1]:
                anchors.append(f)
            full.append(f)
            positions.append(len(anchors)-1)
            prev = t
        _need(full)
        return full, anchors, positions


def decode_clock(version, sha256, payload, *, clean_exit):
    """Parse FFprobe decoded frames, in received order. Never manufacture missing PTS."""
    try:
        _need(clean_exit is True and type(payload) is bytes and 0 < len(payload) <= 32 * 1024**2)
        _need(re.fullmatch(r"[\w-]{1,80}", version) and re.fullmatch("[0-9a-f]{64}", sha256))
        doc = json.loads(payload)
        stream, = doc["streams"]
        _need(stream["codec_type"] == "video" and not stream["disposition"]["attached_pic"])
        idx = _integer(stream["index"])
        width, height = (_integer(stream[k]) for k in ("width", "height"))
        _need(idx >= 0 and 0 < min(width, height) and max(width, height) <= 8192)
        unit = Fraction(stream["time_base"])
        sar = None
        if "sample_aspect_ratio" in stream:
            num, den = map(_integer, stream["sample_aspect_ratio"].split(":"))
            _need(num > 0 and den > 0)
            sar = Fraction(num, den)
        if "display_aspect_ratio" in stream:
            num, den = map(_integer, stream["display_aspect_ratio"].split(":"))
            _need(num > 0 and den > 0)
            if sar is not None:
                _need(Fraction(num, den) == Fraction(width, height) * sar)
        _need(unit > 0)
        angles = [_integer(d["rotation"]) for d in stream.get("side_data_list", [])
                  if "rotation" in d]
        for d in stream.get("side_data_list", []):
            if "displaymatrix" in d:
                # Only unscaled, non-reflected right-angle matrices are supported.
                a, b, c = [[int(v) for v in line.partition(":")[2].split()]
                           for line in d["displaymatrix"].splitlines() if line.strip()]
                _need("rotation" in d and a[0]*b[1]-a[1]*b[0] == 65536**2
                      and all(x in (-65536, 0, 65536) for x in a[:2] + b[:2])
                      and a[0] == b[1] and a[1] == -b[0] and a[2] == b[2] == 0
                      and c[2] == 1 << 30)
                expected = {0: (65536, 0), 90: (0, -65536), 180: (-65536, 0), 270: (0, 65536)}
                _need(tuple(a[:2]) == expected.get(_integer(d["rotation"]) % 360))
                origin = [max(0, -width*a[0] - height*b[0]),
                          max(0, -width*a[1] - height*b[1])]
                _need(c[:2] in ([0, 0], origin))
        if "rotate" in stream.get("tags", {}):
            angles.append(_integer(stream["tags"]["rotate"]))
        rotation = (angles or [0])[0] % 360
        _need(rotation % 90 == 0 and all(x % 360 == rotation for x in angles))
        frames = doc["frames"]
        _need(0 < len(frames) <= 50000)
        _need(_integer(stream.get("nb_frames", len(frames))) == len(frames))
        pts = []
        for row in frames:
            tick = _integer(row["pts"])
            _need(row["stream_index"] == idx and not row.get("decode_error_flags", 0))
            _need((row["width"], row["height"]) == (width, height))
            _need(not pts or tick > pts[-1])
            pts.append(tick)
        _need(_integer(stream["start_pts"]) == pts[0])
        duration = _integer(row.get("duration", row.get("pkt_duration")))
        _need(duration > 0 and pts[-1] + duration == pts[0] + _integer(stream["duration_ts"]))
        return DisplayClock(version, sha256, idx, width, height, rotation, sar, unit,
                            tuple(pts), pts[-1] + duration)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError,
            ZeroDivisionError, IndexError) as error:
        raise MappingUnknown("mapping_unknown") from error
