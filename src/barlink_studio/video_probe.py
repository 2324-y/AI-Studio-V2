"""Local QuickTime video attestation. Only the trusted executor supplies file and probe data."""
from dataclasses import dataclass
from fractions import Fraction
import hashlib
import json
import re
import struct


POLICY = "mov-visible-square.1"


class DisplayUnknown(ValueError):
    """The chosen display policy cannot establish the geometry of this video."""


def _require(condition, reason):
    if not condition:
        raise DisplayUnknown(reason)


def packet_args(source):
    """Request all video streams for track association. Never include audio or payload."""
    return ["-v", "error", "-threads", "1", "-protocol_whitelist", "file",
            "-format_whitelist", "mov", "-select_streams", "v", "-show_streams",
            "-show_packets", "-show_entries",
            "stream=index,id,codec_name,codec_tag_string,width,height,coded_width,coded_height,"
            "sample_aspect_ratio,display_aspect_ratio,time_base,start_pts,duration_ts,nb_frames:"
            "stream_disposition=attached_pic:stream_tags=rotate:stream_side_data=rotation,displaymatrix:"
            "packet=stream_index,pts,dts,duration,size,pos,flags", "-of", "json", source]


def header_args(source, index):
    """Parse decoder configuration. Packet NALs are checked separately for changes."""
    _require(type(index) is int and index >= 0, "stream")
    return ["-hide_banner", "-v", "info", "-nostdin", "-xerror", "-threads", "1",
            "-protocol_whitelist", "file", "-format_whitelist", "mov", "-i", source,
            "-map", f"0:{index}", "-map_metadata", "-1", "-an", "-sn", "-dn", "-c:v",
            "copy", "-bsf:v", "trace_headers", "-frames:v", "1", "-f", "null", "-"]


_HEADER = re.compile(
    r"(?a)\b(vui_parameters_present_flag|aspect_ratio_info_present_flag|aspect_ratio_idc|"
    r"sar_width|sar_height|pic_width_in_luma_samples|pic_height_in_luma_samples|"
    r"conformance_window_flag|conf_win_(?:left|right|top|bottom)_offset|chroma_format_idc|"
    r"default_display_window_flag|pic_width_in_mbs_minus1|pic_height_in_map_units_minus1|"
    r"frame_mbs_only_flag|frame_cropping_flag|frame_crop_(?:left|right|top|bottom)_offset|"
    r"seq_parameter_set_id|sps_seq_parameter_set_id|sps_video_parameter_set_id)"
    r"\s+[01]+\s+=\s+(\d+)")


def parse_headers(stderr, *, clean_exit):
    _require(clean_exit is True and 0 < len(stderr) < 2**22, "header_read")
    data = {}
    for line in stderr.decode("utf8", "replace").splitlines():
        if not line.startswith("[trace_headers @"):
            continue
        _require(not re.search(r"(?a)\b(error|invalid|failed|truncated)\b", line, re.I), "header_parse")
        found = _HEADER.search(line)
        if found:
            data.setdefault(found[1], []).append(int(found[2]))
    _require(data, "header_missing")
    return data


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


class _Boxes:
    """Bounded reads within box payloads. No recursive scans or metadata string extraction."""

    def __init__(self, src):
        self.src = src
        self.end = src.seek(0, 2)
        self.top = (0, self.end)

    def read(self, box, offset, size):
        _require(0 <= offset and 0 < size <= 2**20 and
                 box[0] + offset + size <= box[1] <= self.end, "box_bounds")
        self.src.seek(box[0]+offset)
        block = self.src.read(size)
        _require(len(block) == size, "short_box")
        return block

    def num(self, box, offset, size=4, signed=False):
        return int.from_bytes(self.read(box, offset, size), "big", signed=signed)

    def children(self, box, offset=0, *, padded=False):
        pos, end = box[0]+offset, box[1]
        _require(pos <= end, "box_offset")
        for _ in range(2048):
            if pos == end:
                return
            b = pos, end
            if padded and end-pos == 4 and not self.num(b, 0):
                return
            size, label = struct.unpack(">I4s", self.read(b, 0, 8))
            n = 8
            if size == 1:
                size, n = self.num(b, 8, 8), 16
            elif not size:
                size = end-pos
            _require(n <= size <= end-pos, "box_size")
            yield label, (pos+n, pos+size)
            pos += size
        raise DisplayUnknown("box_count")

    def get(self, parent, label, *, optional=False):
        rows = [p for tag, p in self.children(parent) if tag == label]
        _require(len(rows) == 1 or (optional and not rows), "box_"+label.decode("ascii"))
        return rows[0] if rows else None

    def time(self, box):
        v = self.num(box, 0, 1)
        _require(v in (0, 1), "clock_version")
        return [self.num(box, 12+v*8), self.num(box, 16+v*8, 4+4*v)]

    def edits(self, track):
        edit = self.get(track, b"edts", optional=True)
        if not edit:
            return []
        b = self.get(edit, b"elst")
        n, unit = self.num(b, 4), 4+4*self.num(b, 0, 1)
        _require(unit in (4, 8) and n <= 100 and b[1]-b[0] == 8+n*(unit*2+4), "edit_list")
        return [[self.num(b, p, unit), self.num(b, p+unit, unit, True),
                 self.num(b, p+unit*2, 4, True)] for p in range(8, b[1]-b[0], unit*2+4)]

    def track(self, stream):
        get, num = self.get, self.num
        moov = get(self.top, b"moov")
        _require(not get(self.top, b"moof", optional=True), "fragmented")
        mvhd = get(moov, b"mvhd")
        mv_ver = num(mvhd, 0, 1)
        _require(mv_ver in (0, 1) and struct.unpack(">9i", self.read(mvhd, 36+12*mv_ver, 36))
                 == (65536, 0, 0, 0, 65536, 0, 0, 0, 1 << 30), "movie_matrix")
        tracks = []
        for tag, tr in self.children(moov):
            if tag == b"trak":
                mdia = get(tr, b"mdia")
                if self.read(get(mdia, b"hdlr"), 8, 4) == b"vide":
                    tracks.append((tr, mdia))
        _require(len(tracks) == 1, "multiple_video_tracks")
        tr, mdia = tracks[0]
        tk = get(tr, b"tkhd")
        v = num(tk, 0, 1)
        _require(v in (0, 1), "tkhd_version")
        pos = 40+v*12
        tid = num(tk, 12+8*v)
        _require(tid > 0 and tid == int(str(stream["id"]), 0), "track_id")
        dims = [num(tk, pos+i) for i in (36, 40)]
        matrix = list(struct.unpack(">9i", self.read(tk, pos, 36)))
        tapt = get(tr, b"tapt", optional=True)
        apertures = {}
        if tapt:
            for label, b in self.children(tapt):
                _require(label in (b"clef", b"prof", b"enof") and label.decode() not in apertures
                         and b[1]-b[0] == 12 and not num(b, 0), "aperture_box")
                apertures[label.decode()] = [num(b, 4), num(b, 8)]
            _require(len(apertures) == 3, "incomplete_aperture")
        table = get(get(mdia, b"minf"), b"stbl")
        desc = get(table, b"stsd")
        _require(num(desc, 4) == 1, "sample_description")
        (fmt, entry), = self.children(desc, 8)
        _require(fmt in (b"hvc1", b"hev1", b"avc1", b"avc3"), "unsupported_codec")
        _require(stream["codec_tag_string"] == fmt.decode() and num(entry, 6, 2) == 1,
                 "sample_entry")
        encoded = [num(entry, i, 2) for i in (24, 26)]
        ext = {}
        for label, b in self.children(entry, 78, padded=True):
            if label in (b"pasp", b"clap", b"hvcC", b"avcC", b"dvvC", b"dvcC"):
                _require(label not in ext, "duplicate_extension")
                ext[label] = self.read(b, 0, b[1]-b[0])
        hevc = fmt in (b"hvc1", b"hev1")
        _require(stream["codec_name"] == ("hevc" if hevc else "h264") and
                 (b"avcC" if hevc else b"hvcC") not in ext, "codec")
        config = ext[b"hvcC" if hevc else b"avcC"]
        ctts = get(table, b"ctts", optional=True)
        evidence = dict(aux=[k.decode() for k in ext if k in (b"dvvC", b"dvcC")],
                        cttsVersion=num(ctts, 0, 1) if ctts else None, track=tid, matrix=matrix, track16=dims, raster=encoded,
                        aperture16=apertures, format=fmt.decode(),
                        pasp=list(struct.unpack(">II", ext[b"pasp"])) if b"pasp" in ext else None,
                        clap=list(struct.unpack(">IIIIiIiI", ext[b"clap"])) if b"clap" in ext else None,
                        movie=self.time(mvhd), media=self.time(get(mdia, b"mdhd")),
                        edits=self.edits(tr), trackDuration=num(tk, 20+8*v, 4+4*v),
                        samples=num(get(table, b"stsz"), 8))
        return evidence, config, hevc, table

    def sample_clock(self, table, count):
        def expand(name, optional=False):
            box = self.get(table, name, optional=optional)
            if not box:
                return [0]*count
            size = self.num(box, 4)
            version = self.num(box, 0, 1)
            _require(0 < size <= count and box[1]-box[0] == 8+8*size and
                     (version == 0 or (name == b"ctts" and version == 1)), "sample_time")
            out = []
            for i in range(size):
                n = self.num(box, 8+8*i)
                value = self.num(box, 12+8*i, 4, bool(version))
                _require(0 < n <= count-len(out) and (optional or value > 0), "sample_run")
                out.extend([value]*n)
            _require(len(out) == count, "time_count")
            return out
        duration = expand(b"stts")
        composition = expand(b"ctts", True)
        dts, result = 0, []
        for delta, offset in zip(duration, composition, strict=True):
            result.append([dts, dts+offset, delta])
            dts += delta
        return result


def _configuration(data, hevc):
    _require(data[0] == 1, "decoder_configuration")
    types = (32, 33, 34) if hevc else (7, 8)
    parameters = {k: set() for k in types}
    width = (data[21 if hevc else 4] & 3)+1
    _require(width in (1, 2, 4), "nal_length")
    pos = 23 if hevc else 5
    for j in range(data[22] if hevc else 2):
        if hevc:
            kind = data[pos] & 63
            count = int.from_bytes(data[pos+1:pos+3], "big")
            pos += 3
        else:
            kind = 7+j
            count = data[pos] & (31 if j == 0 else 255)
            pos += 1
        _require(0 < count <= 64, "parameter_count")
        for _ in range(count):
            n = int.from_bytes(data[pos:pos+2], "big")
            pos += 2
            _require(2 <= n <= len(data)-pos, "parameter_bounds")
            block = data[pos:pos+n]
            pos += n
            _require(((block[0] >> 1) & 63 if hevc else block[0] & 31) == kind, "parameter_type")
            if kind in parameters:
                parameters[kind].add(block)
    _require(all(len(s) == 1 for s in parameters.values()), "parameter_sets")
    _require(pos == len(data) or (not hevc and len(data)-pos == 4 and data[-1] == 0),
             "configuration_extension")
    if not hevc:
        _require(next(iter(parameters[7]))[1] == data[1], "avc_profile")
    return width, parameters


def _verify_packets(boxes, table, streams, config, hevc, count):
    width, sets = _configuration(config, hevc)
    packets = streams["packets"]
    index = streams["streams"][0]["index"]
    _require(0 < count <= 50000 and len(packets) == count, "packet_count")
    track = boxes.get(table, b"stsc")
    chunks = boxes.num(track, 4)
    _require(0 < chunks <= count and track[1]-track[0] == 8+12*chunks and
             all(boxes.num(track, 16+12*i) == 1 for i in range(chunks)), "description_change")
    pos_end = 0
    repeats = auxiliary = 0
    mdat = [q for kind, q in boxes.children(boxes.top) if kind == b"mdat"]
    _require(0 < len(mdat) <= 32, "media_extent")
    for pkt in packets:
        start, length = int(pkt["pos"]), int(pkt["size"])
        end = start+length
        _require(start >= pos_end and pkt["stream_index"] == index and length > width and
                 any(lo <= start < end <= hi for lo, hi in mdat) and "C" not in pkt["flags"],
                 "packet_bounds")
        at, pos_end, slices = start, end, 0
        for _ in range(1024):
            if at == end:
                break
            n = boxes.num((at, end), 0, width)
            at += width
            _require(2 <= n <= end-at, "nal_bounds")
            value = boxes.num((at, end), 0, 1)
            kind = (value >> 1) & 63 if hevc else value & 31
            _require(not value & 128, "nal_header")
            if kind in sets:
                _require(n <= 65535 and boxes.read((at, end), 0, n) in sets[kind], "parameter_change")
                repeats += 1
            elif hevc and kind == 62:
                auxiliary += 1
            elif (hevc and kind < 32) or (not hevc and kind in (1, 5)):
                slices += 1
            else:
                _require(kind in ((35, 36, 37, 38, 39, 40) if hevc else (6, 9, 10, 11, 12)), "nal_type")
            at += n
        _require(at == end and slices, "incomplete_packet")
    return dict(scanned=count, repeated=repeats, auxiliary=auxiliary, config=hashlib.sha256(config).hexdigest())


def _declaration(value, label):
    _require(type(value) in (list, tuple) and len(value) == 2 and
             all(type(i) is int and i > 0 for i in value), "invalid_"+label)
    return Fraction(*value)


def _ratio(text, label):
    _require(isinstance(text, str) and re.fullmatch(r"[0-9]+:[0-9]+", text), "invalid_"+label)
    return _declaration([int(i) for i in text.split(":")], label)


def _geometry(meta, stream, fields):
    def number(key):
        values = fields.get(key)
        _require(values and all(type(i) is int and i == values[0] for i in values),
                 "missing_or_changed_"+key)
        return values[0]

    hevc = meta["format"] in ("hvc1", "hev1")
    width, height = meta["raster"]
    _require([width, height] == [stream["width"], stream["height"]] and
             0 < min(width, height) and max(width, height) <= 8192, "visible_raster")
    if hevc or "chroma_format_idc" in fields:
        _require(number("chroma_format_idc") == 1, "chroma_format")
    else:
        _require(meta["avcProfile"] in (66, 77, 88), "unknown_avc_chroma")
    if hevc:
        coded = [number("pic_width_in_luma_samples"), number("pic_height_in_luma_samples")]
        crop, prefix = number("conformance_window_flag"), "conf_win_"
    else:
        _require(number("frame_mbs_only_flag") == 1, "interlaced")
        coded = [16*(1+number("pic_width_in_mbs_minus1")), 16*(1+number("pic_height_in_map_units_minus1"))]
        crop, prefix = number("frame_cropping_flag"), "frame_crop_"
    _require(crop in (0, 1), "crop")
    names = [prefix+x+"_offset" for x in ("left", "right", "top", "bottom")]
    _require(crop or not any(k in fields for k in names), "unexpected_crop")
    l, r, t, b = [2*number(k) for k in names] if crop else [0]*4
    _require(l == t == 0 and 0 <= r < 64 and 0 <= b < 64 and
             coded == [width+r, height+b], "crop_extent")
    _require([stream["coded_width"], stream["coded_height"]] in
             ([coded] if hevc else [coded, [width, height]]), "coded_size")
    vui = number("vui_parameters_present_flag")
    _require(vui == 1, "vui_absent")
    if hevc:
        _require(number("default_display_window_flag") == 0, "default_display_window")
    flag = number("aspect_ratio_info_present_flag")
    _require(flag in (0, 1), "aspect_flag")
    statements = {}
    if flag:
        index = number("aspect_ratio_idc")
        _require(index != 0, "vui_unspecified")
        if index == 255:
            statements["vui"] = _declaration([number("sar_width"), number("sar_height")], "vui")
        else:
            standard = [(1, 1), (12, 11), (10, 11), (16, 11), (40, 33), (24, 11),
                        (20, 11), (32, 11), (80, 33), (18, 11), (15, 11), (64, 33),
                        (160, 99), (4, 3), (3, 2), (2, 1)]
            _require(1 <= index <= len(standard) and not {"sar_width", "sar_height"} & fields.keys(),
                     "unsupported_vui")
            statements["vui"] = Fraction(*standard[index-1])
    else:
        _require(not {"aspect_ratio_idc", "sar_width", "sar_height"} & fields.keys(), "vui_conflict")
    if meta["pasp"] is not None:
        statements["pasp"] = _declaration(meta["pasp"], "pasp")
    if "sample_aspect_ratio" in stream:
        statements["stream"] = _ratio(stream["sample_aspect_ratio"], "sar")
    _require(len(set(statements.values())) <= 1, "inconsistent_"+ "_".join(statements))
    raw = statements.get("stream")
    if statements:
        _require(raw is not None, "missing_stream_sar")
        sar, basis = raw, "explicit"
    else:
        _require("display_aspect_ratio" not in stream, "dar_without_sar")
        sar = Fraction(1)
        basis = "track_aperture" if meta["aperture16"] else "track_only"
    if "display_aspect_ratio" in stream:
        _require(_ratio(stream["display_aspect_ratio"], "dar") == Fraction(width, height)*sar,
                 "dar_conflict")
    u = 65536
    _require(meta["track16"] == [width*sar*u, height*u], "track_fraction_or_scale")
    aperture = meta["aperture16"]
    if aperture:
        _require(set(aperture) == {"clef", "prof", "enof"} and
                 all(v == [width*u, height*u] for v in aperture.values()), "aperture_conflict")
    if meta["clap"] is not None:
        a = meta["clap"]
        _require(len(a) == 8 and all(n > 0 for n in a[1::2]) and
                 [Fraction(v, d) for v, d in zip(a[::2], a[1::2])] == [width, height, 0, 0],
                 "clean_aperture")
    sides = stream.get("side_data_list", [])
    _require(len(sides) <= 1, "matrix_count")
    angle = 0
    if sides:
        angle = sides[0]["rotation"]
        mat = [int(v) for row in sides[0]["displaymatrix"].splitlines()
               for v in row.partition(":")[2].split()]
        _require(mat == meta["matrix"], "stream_matrix")
    _require(type(angle) is int and angle % 90 == 0 and
             int(stream.get("tags", {}).get("rotate", angle)) % 360 == angle % 360, "rotation")
    rotation = angle % 360
    x, y = {0: (u, 0), 90: (0, -u), 180: (-u, 0), 270: (0, u)}[rotation]
    m = meta["matrix"]
    _require(m[:6] == [x, y, 0, -y, x, 0] and m[6:8] in
             ([0, 0], [max(0, -width*x+height*y), max(0, -width*y-height*x)]) and
             m[8:] == [1 << 30], "matrix")
    ratio = Fraction(width, height)*sar
    return dict(source_sar=str(raw) if raw is not None else None, effective_sar=str(sar),
                declarations={k: str(v) for k, v in statements.items()}, policy=POLICY, basis=basis,
                coded=coded, trim=[l, r, t, b], rotation=rotation,
                aspect=str(1/ratio if rotation % 180 else ratio))


def inspect_video(source, probe):
    """Read a pinned local file. probe is the matching trusted packet/header capture."""
    try:
        stream, = probe["streams"]
        _require(stream["index"] >= 0 and not stream["disposition"]["attached_pic"], "video")
        boxes = _Boxes(source)
        meta, config, hevc, table = boxes.track(stream)
        if not hevc:
            meta["avcProfile"] = config[1]
        scan = _verify_packets(boxes, table, probe, config, hevc, meta["samples"])
        samples = boxes.sample_clock(table, meta["samples"])
        return dict(meta=meta, scan=scan, headers=probe["fields"],
                    stream=stream, sampleClock=samples, packetDigest=_hash(probe["packets"]))
    except DisplayUnknown:
        raise
    except (OSError, IndexError, TypeError, KeyError, ValueError, struct.error, OverflowError) as exc:
        raise DisplayUnknown("unreadable_video") from exc


def geometry(record):
    """Geometry alone is not permission to use a source. Preserve unknown reasons."""
    try:
        _require(not record["meta"]["aux"] and not record["scan"]["auxiliary"], "auxiliary_unverified")
        return _geometry(record["meta"], record["stream"], record["headers"])
    except DisplayUnknown:
        raise
    except (KeyError, ValueError, IndexError, TypeError, ZeroDivisionError) as exc:
        raise DisplayUnknown("incomplete_geometry") from exc


def _identity(clock):
    return _hash([clock.version, clock.sha256, clock.stream, clock.width, clock.height,
                  clock.rotation, str(clock.sar), str(clock.unit), clock.pts, clock.tail])


@dataclass(frozen=True)
class _Proof:
    identity: str
    evidence: str
    policy: str
    effective: Fraction

    def binding(self, clock):
        _require(self.policy == POLICY and self.identity == _identity(clock), "stale_geometry")
        return _hash([self.identity, self.evidence, self.policy, str(self.effective)])


def _local(version, digest, index, source, capture):
    source.seek(0)
    _require(hashlib.file_digest(source, "sha256").hexdigest() == digest, "source_digest")
    probe = capture(version, digest, index)
    record = inspect_video(source, probe)
    shape = geometry(record)
    return record, shape, probe["packets"]


def _match(clock, record, shape):
    stream = record["stream"]
    _require(clock.stream == stream["index"] and
             [clock.width, clock.height] == record["meta"]["raster"] and
             clock.rotation == shape["rotation"] and
             (str(clock.sar) if clock.sar is not None else None) == shape["source_sar"],
             "stream_drift")
    _require(shape["aspect"] == "9/16", "other_canvas")


def bind_display(clock, source, capture):
    """Trusted executor only. Keep the same read lock through probing and consumption.

    capture obtains packet_args and header_args results for that same local file,
    or returns an immutable in-scope capture keyed by content and selected stream.
    No request fields or client decisions are used as display evidence.
    """
    from dataclasses import replace

    record, shape, packets = _local(clock.version, clock.sha256, clock.stream, source, capture)
    _match(clock, record, shape)
    stream = record["stream"]
    _require(Fraction(stream["time_base"]) == clock.unit and
             stream["start_pts"] == clock.pts[0] and
             stream["duration_ts"] == clock.tail-clock.pts[0] and
             record["meta"]["samples"] == len(clock.pts) and
             sorted(p["pts"] for p in packets if "D" not in p["flags"]) == list(clock.pts),
             "time_drift")
    proof = _Proof(_identity(clock), _hash([record, shape]), POLICY, Fraction(shape["effective_sar"]))
    return replace(clock, proof=proof), record, shape


INTERIOR = "hvc1-ctts0-interior.1"
# Order is decoder/encoder, probe. A new binary pair requires independent validation.
INTERIOR_TOOLS = ("e9fd5e711debab9d680955fc1e38a2c1160fd280b144476cc3f62bc43ef49db1",
                  "139f8420bcb2f29fcd5734e29d686289df826cadce5d2b7b5f56d0000ea9a951")


@dataclass(frozen=True)
class _Interior(_Proof):
    interior = True
    revision: str
    tools: tuple[str, str]

    def binding(self, clock):
        _require(self.revision == INTERIOR and self.tools == INTERIOR_TOOLS, "stale_interior")
        return _hash([super().binding(clock), self.revision, self.tools])


def _interior_pts(record, packets, decoded):
    meta, stream, table = record["meta"], record["stream"], record["sampleClock"]
    seen, = decoded["streams"]
    frames = decoded["frames"]
    number, end = meta["samples"], stream["duration_ts"]
    _require(meta["format"] == "hvc1" and meta["cttsVersion"] == 0 and
             stream["time_base"] == "1/600" and stream["start_pts"] == 0 and
             meta["movie"][0] == 600 and meta["trackDuration"] == end and
             meta["edits"] == [[end, 0, 65536]] and meta["media"] == [600, end+1], "edit_clock")
    _require(seen["codec_type"] == "video" and all(
        seen.get(k) == stream.get(k) for k in (
            "index", "width", "height", "sample_aspect_ratio", "display_aspect_ratio",
            "time_base", "start_pts", "duration_ts", "nb_frames", "disposition",
            "side_data_list", "tags")), "decode_stream")
    _require(2 <= number <= 50000 and str(number) == stream["nb_frames"] and
             len(frames) == len(packets) == len(table) == number, "decode_count")

    shift = -packets[0]["dts"]
    step = packets[0]["duration"]
    _require(step in (10, 20) and shift in (2*step, 2*step+1), "decode_delay")
    elapsed = 0
    for (dts, raw, delta), p in zip(table, packets, strict=True):
        _require(p["flags"] in ("___", "K__") and p["stream_index"] == stream["index"]
                 and dts == elapsed == p["dts"] + shift and delta > 0, "sample_decode")
        # Only here, verify this toolchain's interpretation against EVERY demuxed PTS.
        # Keep unsigned composition offsets in the source record.
        offset = raw-dts
        _require(0 <= offset < 2**32 and
                 p["pts"] == raw - (2**32 if offset >= 2**31 else 0), "composition")
        elapsed += delta
    _require(elapsed == end+1, "sample_tail")
    pts = []
    for row, p in zip(frames, sorted(packets, key=lambda q: q["pts"]), strict=True):
        tick = row["pts"]
        _require(type(tick) is int and (tick > pts[-1] if pts else tick == 0)
                 and tick == p["pts"] and row["pkt_pos"] == p["pos"]
                 and row["pkt_size"] == p["size"] and row["stream_index"] == stream["index"]
                 and not row.get("decode_error_flags", 0) and
                 [row["width"], row["height"]] == meta["raster"], "display_order")
        _require(row.get("duration", row.get("pkt_duration")) == p["duration"] == step
                 and row.get("pkt_duration", step) == step, "display_duration")
        pts.append(tick)
    _require(pts[-1] < end and pts[-1]+step == elapsed, "display_tail")
    return tuple(pts)


def bind_interior(clock_type, version, digest, source, capture, payload, *, clean_exit, tools):
    """Local adapter only. Supply DisplayClock, a pinned file and full probe_interior output.

    No caller-selected bound, rounding, edited stream record or full clock is produced.
    The last decoded presentation is evidence only. Keep source indexes and digest.
    """
    from dataclasses import replace

    try:
        _require(clean_exit is True and type(payload) is bytes and
                 0 < len(payload) <= 32 * 1024**2 and tools == INTERIOR_TOOLS and
                 re.fullmatch(r"[\w-]{1,80}", version) and re.fullmatch("[0-9a-f]{64}", digest),
                 "interior_provenance")
        decoded = json.loads(payload)
        stream, = decoded["streams"]
        record, shape, packets = _local(version, digest, stream["index"], source, capture)
        pts = _interior_pts(record, packets, decoded)
        clock = clock_type(version, digest, stream["index"], *record["meta"]["raster"],
                           shape["rotation"], None, Fraction(1, 600), pts[:-1], pts[-1])
        _match(clock, record, shape)
        evidence = _hash([record, shape, decoded, [0, len(pts)-1], pts[-1]])
        proof = _Interior(_identity(clock), evidence, POLICY, Fraction(shape["effective_sar"]),
                          INTERIOR, tools)
        return replace(clock, proof=proof), record, shape
    except DisplayUnknown:
        raise
    except (KeyError, ValueError, IndexError, TypeError, ZeroDivisionError, OverflowError,
            AttributeError, OSError) as exc:
        raise DisplayUnknown("incomplete_interior") from exc
