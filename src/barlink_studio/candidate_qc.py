"""Independent local file probe. No media libraries loaded at module import."""
import hashlib
import json
import re
import subprocess
from fractions import Fraction

from .frame_clock import decode_clock, probe_video
from .video_probe import bind_display, packet_args, header_args, parse_headers


def frames(n):
    if type(n) is not int or not 0 < n <= 60 * 48000:
        raise ValueError("voice_clock")
    return (n + 1599) // 1600


def run(args, *, loud=False, source=None):
    p = subprocess.run(args, input=source, capture_output=True, timeout=35,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    if p.returncode or (not loud and p.stderr):
        raise ValueError("decode")
    return p.stderr if loud else p.stdout


def probe(ff, fp, path, *, bound_clock=False, threads=1):
    """When requested, retain the very display clock used for the full probe."""
    if type(threads) is not int or not 1 <= threads <= 4 or type(bound_clock) is not bool:
        raise ValueError("decoder_threads")
    options0 = ["-protocol_whitelist", "file", "-format_whitelist", "mov"]
    def read(*options):
        return json.loads(run([fp, "-v", "error", "-threads", "1", *options0, *options, "-of", "json", path]))

    header = read("-show_format", "-show_streams")
    v, a = header["streams"]
    # The full clock includes every display field. Avoid a second decode when
    # the independent frame reader will consume the bound clock itself.
    if not bound_clock:
        display = read("-select_streams", "v", "-show_frames", "-show_entries", "frame=pts,width,height,pict_type")
    packets = read("-select_streams", "a", "-show_packets", "-show_entries", "packet=pts,duration,side_data_list")
    p = packets["packets"]
    raw = run([ff, "-xerror", "-v", "error", "-nostdin", *options0, "-i", path, "-vn", "-f", "s16le", "pipe:1"])
    def capture(version, digest, index):
        data = json.loads(run([fp, *packet_args(path)]))
        data["fields"] = parse_headers(run([ff, *header_args(path, index)], loud=True), clean_exit=True)
        return data

    with path.open("rb") as src:
        sha = hashlib.file_digest(src, "sha256").hexdigest()
        args = probe_video(path)
        args[args.index("-threads")+1] = str(threads)
        payload = run([fp, *args])
        clock = decode_clock("candidate", sha, payload, clean_exit=True)
        if bound_clock:
            display = json.loads(payload)
        bound, record, shape = bind_display(clock, src, capture)
    if bound.effective_sar != 1 or bound.rotation or bound.sha256 != sha:
        raise ValueError("geometry")
    info = dict(geometry=shape, packet_digest=record["packetDigest"], container=header["format"]["format_name"], major=header["format"]["tags"].get("major_brand"),
                video=[v[k] for k in ("codec_name", "width", "height", "r_frame_rate", "time_base")],
                sar=v.get("sample_aspect_ratio"), rotate=[v.get("tags", {}).get("rotate", "0")] +
                [d.get("rotation", 0) for d in v.get("side_data_list", [])],
                display=[[f[k] for k in ("pts", "width", "height", "pict_type")] for f in display["frames"]],
                track=[a[k] for k in ("codec_name", "channels", "sample_rate", "time_base", "start_pts", "duration_ts")],
                packets=[[q["pts"], q["duration"]] for q in p],
                skip=p[0]["side_data_list"][0]["skip_samples"], decoded=len(raw)//2,
                pcm=hashlib.sha256(raw).hexdigest())
    return (info, raw, bound) if bound_clock else (info, raw)


def timing(info, n):
    count = frames(n)
    p, d = info["packets"], info["display"]
    if not ("mp4" in info["container"].split(",") and info["major"] in ("isom", "mp42", "mp41")
            and info["video"][:4] == ["h264", 1080, 1920, "30/1"] and info["geometry"]["effective_sar"] == "1" and info["geometry"]["rotation"] == 0
            and info["geometry"]["aspect"] == "9/16" and info["sar"] in (None, "1:1")
            and all(int(r) == 0 for r in info["rotate"]) and len(d) == count
            and all(row[1:3] == [1080, 1920] and row[0]*Fraction(info["video"][4]) == Fraction(i, 30)
                    for i, row in enumerate(d))):
        raise ValueError("display")
    if not (info["track"] == ["aac", 1, "48000", "1/48000", 0, n]
            and p[0][0] == -info["skip"] and 0 <= info["decoded"]-n < 1024
            and info["decoded"] + info["skip"] == 1024*len(p)
            and all(q == [i*1024-info["skip"], min(1024, n+info["skip"]-i*1024)]
                    for i, q in enumerate(p))):
        raise ValueError("aac_clock")
    return dict(frames=count, first=d[0][0], last=d[-1][0], samples=n, tail=count*1600-n,
                priming=p[0][0], skip=info["skip"], pad=info["decoded"]-n)


def true_peak(ff, path=None, raw=None):
    source = ["-i", path] if path else ["-f", "s16le", "-ar", "48000", "-ac", "1", "-i", "pipe:0"]
    log = run([ff, "-xerror", "-hide_banner", "-nostdin", "-nostats", *source, "-vn",
               "-af", "ebur128=peak=true", "-f", "null", "-"], loud=True, source=raw)
    value = re.search(rb"Peak:\s+([-\d.]+|\-inf) dBFS", log.split(b"Summary:")[-1])[1]
    return None if value == b"-inf" else float(value)


def measure(np, raw, mix, voice, bed, fx, cues):
    """Bounded 48 kHz mono analysis. Use only the effective prefix of the AAC decode."""
    n = len(voice)//2
    frames(n)
    def vec(b):
        if len(b) != 2*n:
            raise ValueError("length")
        return np.frombuffer(b, "<i2").astype("float64")

    v, m, f, ref, y = map(vec, (voice, bed, fx, mix, raw[:2*n]))
    f = np.rint(f*.4)
    if not np.array_equal(v+f+m, ref):
        raise ValueError("stems")

    def rms(x):
        power = float(np.mean(x*x))
        return float(10*np.log10(power/32768**2)) if power else None

    def corr(x, z):
        scale = float(np.sqrt(float(np.sum(x*x))*float(np.sum(z*z))))
        return float(np.sum(x*z))/scale if scale else None

    windows, events = [], []
    for a, w in ([(i, 4800) for i in range(0, n, 4800)] + [(0, 24000), (max(0, n-24000), 24000)]):
        b = min(n, a+w)
        s = slice(a, b)
        windows.append(dict(start=a, end=b, voice=rms(v[s]), music=rms(m[s]), bg=rms(m[s]+f[s]),
                            total=rms(ref[s]), corr=corr(ref[s], y[s]), error=rms(y[s]-ref[s])))
    for cue in cues:
        s = slice(cue["sample"], cue["stop"])
        events.append(dict(sound=cue["sound"], start=s.start, end=s.stop, overlap=int(np.count_nonzero(m[s]*f[s])),
                           fx=rms(f[s]), error=rms(y[s]-ref[s])))
    lag, near = None, {}
    if np.any(ref):
        size = 1 << (2*n-1).bit_length()
        lag = int(np.argmax(np.fft.irfft(np.fft.rfft(y, size)*np.conjugate(np.fft.rfft(ref, size)), size)))
        if n > 3200:
            near = {str(i): corr(ref[1600:n-1600], y[1600+i:n-1600+i]) for i in (-1600,-2,-1,0,1,2,1600)}
    return dict(windows=windows, events=events, lag=lag, near=near, error=rms(y-ref),
                peak=int(max(np.abs(y).max(), np.abs(ref).max())), silence=not np.any(ref),
                mix=hashlib.sha256(mix).hexdigest(), bed=hashlib.sha256(bed).hexdigest())
