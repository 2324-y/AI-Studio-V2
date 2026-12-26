"""One CPU lane for isolated plans. No filesystem search, credentials or publication."""
from contextlib import ExitStack
from dataclasses import dataclass

from .cut_contract import fingerprint, pack, require, sha, total, unpack
from .cut_review import consume
from .frame_clock import DisplayClock


@dataclass(frozen=True)
class RenderPermit:
    """Core-owned, out-of-band binding. The lease itself stays with the dispatcher."""
    batch: str
    snapshot: str
    input_digest: str
    plan_digest: str
    k1_digest: str
    attempt: str
    execution: int


@dataclass(frozen=True)
class RenderSheet:
    permit: RenderPermit
    frames: tuple
    raster: tuple
    narration: tuple
    omitted: tuple


def prepare(scope_bytes, observations, descriptor, body, permit, current, *, visual=None):
    """Re-check the exact, independently authorized analysis before every attempt."""
    require(type(permit) is RenderPermit and type(permit.execution) is int
            and permit.execution > 0 and permit.attempt and current(permit) is True, "stale")
    require(type(descriptor) is bytes and len(descriptor) <= 2048, "reference")
    scope, ref = unpack(scope_bytes), unpack(descriptor)
    require(permit.input_digest == sha(scope_bytes) and permit.plan_digest == sha(body)
            and permit.batch == scope["context"]["batch"]
            and permit.snapshot == scope["snapshot"], "authorization")
    receipt, timeline = consume(scope, observations, ref, body, visual=visual)
    require(not receipt["production"] and receipt["status"] == "isolated_pass"
            and fingerprint(receipt) == permit.k1_digest, "k1")
    plan = unpack(body)
    require(all(s["look"] == "natural" and s["transition"] in (0, 6)
                for s in plan["shots"]), "unsupported_effect")
    require(current(permit) is True, "stale")
    return RenderSheet(permit, tuple(tuple(map(tuple, row)) for row in timeline),
                       tuple(plan["style"]["canvas"]),
                       (scope["voice"]["sha256"], scope["voice"]["rate"],
                        scope["voice"]["samples"]),
                       ("captions", "accent_audio", "music", "stickers", "cta", "grade"))


def _mix(left, right, k):
    # Both inputs must contribute, including the first and last borrowed frames.
    return bytes(((7-k)*a + k*b + 3)//7 for a, b in zip(left, right, strict=True))


def draw(scope_bytes, observations, descriptor, body, permit, current, fetch, size):
    """fetch(version, digest, size) resolves Core-pinned material by version, never by client path.

    The isolated decoder returns a measured clock, content hash and planar YUV420p
    raster. Decode once per used source, with explicit memory and frame limits.
    """
    sheet = prepare(scope_bytes, observations, descriptor, body, permit, current)
    w, h = size
    require(all(type(n) is int and 16 <= n <= 1920 and n % 2 == 0 for n in size)
            and w*sheet.raster[1] == h*sheet.raster[0], "raster")
    unit = w*h*3//2
    facts = unpack(observations)
    used = {k for row in sheet.frames for k, _ in row}
    costs = {k: (len(facts["menu"][k]["pts"])-1)*unit for k in used}
    require(sum(costs.values()) + len(sheet.frames)*unit <= 768*1024**2, "memory")
    sources = {}
    for asset in unpack(scope_bytes)["pool"]:
        key = asset["version"]
        if key not in used:
            continue
        require(current(permit) is True, "stale")
        clock, digest, pixels = fetch(key, asset["sha256"], size)
        require(type(clock) is DisplayClock and clock.version == key
                and clock.sha256 == digest == asset["sha256"] and type(pixels) is bytes
                and len(pixels) == costs[key], "source")
        require(clock.display(w, h) == size and clock.matches(facts["menu"][key]), "mapping_unknown")
        sources[key] = memoryview(pixels)

    result = bytearray()
    borrow = 0
    for i, selected in enumerate(sheet.frames):
        if i % 30 == 0:
            require(current(permit) is True, "stale")
        views = [sources[k][index*unit:(index+1)*unit] for k, index in selected]
        if len(views) == 1:
            require(borrow in (0, 6), "transition")
            borrow = 0
            result.extend(views[0])
        else:
            borrow += 1
            require(borrow <= 6, "transition")
            result.extend(_mix(*views, borrow))
    require(borrow == 0 and current(permit) is True, "stale")
    return sheet, result


def verify_narration(sheet, digest, audio_only, rate, samples):
    """The trusted input reader counts PCM, excluding headers and padding."""
    require(audio_only is True and (digest, rate, samples) == sheet.narration
            and total(samples, rate) == len(sheet.frames), "narration")


def cpu_arguments(sheet, size, voice_path, target_path):
    """Local, exclusive output. Audio is lossless at the original sample rate."""
    w, h = size
    require(sheet.narration[1] in (22050, 48000), "unsupported_audio")
    require(sheet.raster == (1080, 1920) and 16 <= w <= 1080 and 16 <= h <= 1920
            and w*16 == h*9 and not (w % 2 or h % 2), "raster")
    return ["-nostdin", "-n", "-v", "error", "-xerror", "-filter_threads", "1",
            "-f", "rawvideo", "-pixel_format", "yuv420p", "-video_size", f"{w}x{h}",
            "-framerate", "30", "-i", "pipe:0", "-protocol_whitelist", "file",
            "-format_whitelist", "wav", "-i", voice_path, "-map", "0:v:0", "-map", "1:a:0",
            "-map_metadata", "-1", "-vf", "scale=1080:1920:flags=bicubic,setsar=1",
            "-c:v", "libx264", "-preset", "veryfast", "-threads:v", "3", "-crf", "16",
            "-pix_fmt", "yuv420p", "-c:a", "alac", "-threads:a", "1", "-movie_timescale",
            "44100" if sheet.narration[1] == 22050 else "48000",
            "-video_track_timescale", "90000", "-movflags", "+faststart",
            "-f", "mp4", target_path]


def inspect_contributions(sheet, observed):
    """Compare independently decoded markers in presentation order; never publish."""
    missing, wrong = [], []
    require(len(observed) == len(sheet.frames), "length")
    for i, (want, actual) in enumerate(zip(sheet.frames, observed, strict=True)):
        if actual is None:
            missing.append(i)
        elif pack(actual) != pack(want):
            wrong.append(i)
    return dict(unknown=missing, mismatched=wrong, frames=len(observed), production=False,
                status="INVALID" if wrong else "UNKNOWN" if missing else "isolated_match")


def pixel_bound(size):
    """Live raw-pixel allowance for the synchronous pull/push adapter, excluding codecs."""
    w, h = size
    require(all(type(x) is int and x % 2 == 0 for x in size)
            and 16 <= w <= 1080 and 16 <= h <= 1920 and 16*w == 9*h, "raster")
    # Two readers (old/current and incoming), mix workspace/result and a synchronous
    # write. Allow an extra frame per reader and a spare for transient copies.
    limit = 10 * (w*h*3//2)
    require(limit <= 768*1024**2, "memory")
    return limit


class _Cursor:
    def __init__(self, frames, begin, stop, length):
        self.frames = iter(frames)
        self.index, self.stop, self.length = begin-1, stop, length
        self.image = None

    def read(self, frame, live):
        require(self.index <= frame < self.stop, "source_order")
        while self.index < frame:
            require(live() is True, "stale")
            item = next(self.frames, None)
            require(item is not None and type(item[0]) is int and item[0] == self.index+1
                    and type(item[1]) is bytes and len(item[1]) == self.length, "source_gap")
            self.index, self.image = item
        require(self.image is not None, "source_gap")
        return self.image

    def exhausted(self):
        sentinel = object()
        return self.index == self.stop-1 and next(self.frames, sentinel) is sentinel


def stream(scope_bytes, observations, descriptor, body, permit, current, open_range, emit, size, *,
           visual=None):
    """Consume a K1-checked plan one presentation slot at a time.

    open_range(version, digest, raster, begin, stop) owns a decoder and yields
    (measured_clock, verified_sha, iterator of (absolute display index, YUV bytes)).
    emit(slot, bytes) consumes in place, blocks for backpressure and returns a byte
    count. Both ports belong to the trusted executor. Never expose partial output.
    """
    sheet = prepare(scope_bytes, observations, descriptor, body, permit, current, visual=visual)
    pixel_bound(size)
    require(sheet.raster == (1080, 1920), "raster")
    frame_bytes = size[0]*size[1]*3//2
    pins = {item["version"]: item["sha256"] for item in unpack(scope_bytes)["pool"]}
    menu = unpack(observations)["menu"]
    slots = [[] for _ in sheet.frames]
    # A transition can include two non-overlapping regions of the same video.
    # The decoder lifetime is scoped to a shot, not just to its asset ID.
    for i, shot in enumerate(unpack(body)["shots"]):
        lo, hi = shot["target"]
        for n in range(lo-shot["transition"], hi):
            slots[n].append((i, shot["version"], lo, hi))

    def live():
        return current(permit)

    active = {}
    with ExitStack() as all_readers:
        for t, row in enumerate(sheet.frames):
            require(live() is True and 1 <= len(row) == len(slots[t]) <= 2, "stale")
            buffers = []
            for (key, index), (i, source, lo, hi) in zip(row, slots[t], strict=True):
                require(source == key, "source")
                if i not in active:
                    last = next(p[1] for p, x in zip(sheet.frames[hi-1], slots[hi-1], strict=True)
                                if x[0] == i)
                    require(len(active) < 2 and index <= last, "source_order")
                    closer = all_readers.enter_context(ExitStack())
                    clock, digest, frames = closer.enter_context(
                        open_range(key, pins[key], size, index, last+1))
                    require(type(clock) is DisplayClock and clock.version == key
                            and clock.sha256 == digest == pins[key], "source")
                    require(clock.display(*size) == size and clock.matches(menu[key]), "mapping_unknown")
                    active[i] = (closer, _Cursor(frames, index, last+1, frame_bytes))
                buffers.append(active[i][1].read(index, live))
            if len(buffers) == 2:
                k = t - slots[t][1][2] + 7
                require(1 <= k <= 6, "transition")
                image = _mix(*buffers, k)
            else:
                image = buffers[0]
            require(live() is True, "stale")
            require(emit(t, image) == frame_bytes, "short_write")
            del image, buffers
            for i, _, _, hi in slots[t]:
                if t+1 == hi:
                    closer, cursor = active.pop(i)
                    require(cursor.exhausted(), "source_tail")
                    closer.close()
                    del cursor
        require(not active and live() is True, "stale")
    return sheet
