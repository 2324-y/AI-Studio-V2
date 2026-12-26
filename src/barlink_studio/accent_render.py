"""Private reference channel and synchronous, bounded rendering under a live permit."""
import sys

from .adornment import boxes_at
from .accent_review import inspect
from .cut_contract import fingerprint, pack, require, sha, unpack
from .cut_render import pixel_bound, stream, verify_narration


def grant(inputs, permit, current, facts, body, painter, *, visual=None):
    approved = inspect(inputs, permit, current, facts, body, painter, visual=visual)
    return pack(dict(type="isolated-artwork.1", bytes=len(body), **approved))


def effects(plan, painter):
    """Fresh per-attempt mono stem. Never append on replay."""
    require(sys.byteorder == "little")
    pcm = bytearray(2*plan["bound"]["samples"])
    last, seen = 0, set()
    for event in plan["events"]:
        a, b = event["sample"], event["stop"]
        raw = painter.effects[event["sound"]]
        require(event["id"] not in seen and last <= a < b and b*2 <= len(pcm)
                and len(raw) == (b-a)*2, "audio")
        pcm[2*a:2*b] = raw
        seen.add(event["id"])
        last = b
    return bytes(pcm)


def composite(image, row, frame, painter):
    mark = tuple(row["mark"]) if row["mark"] else None
    ink, _ = painter.caption(row["style"], row["text"], mark)
    for i, rect in enumerate(boxes_at(row, frame)):
        tile = ink
        if i:
            fx = row["fx"]
            tile = painter.badge(fx["kind"], fx["icon"])
            if i == 2:
                tile = tile.transpose(1)
        image.paste(tile, tuple(rect[:2]), tile)


def raster(painter, video, size):
    """DisplayClock returns studio-range planar YUV420; scale before drawing text."""
    w, h = size
    n = w*h
    lib = painter.images
    y = lib.frombytes("L", size, video[:n]).point(lambda x: (x-16)*255/219)
    chroma = [lib.frombytes("L", (w//2, h//2), video[k:k+n//4]).resize(size, 2).point(
        lambda x: (x-128)*255/224+128) for k in (n, n+n//4)]
    return lib.merge("YCbCr", (y, *chroma)).convert("RGB").resize((1080, 1920), 2)


def render(inputs, permit, current, facts, command, payload, trusted, painter,
           open_range, emit, size, voice, *, visual=None):
    """Inputs and trusted reference come from the bound channel, never from the command."""
    require(type(command) is bytes and 0 < len(command) <= 4096 and command == trusted, "reference")
    require(command == grant(inputs, permit, current, facts, payload, painter, visual=visual), "reference")
    plan = unpack(payload)
    require(pixel_bound(size)+160*1024**2 <= 768*1024**2, "memory")
    require(voice == (plan["bound"]["samples"], unpack(inputs[0])["voice"]["sha256"]), "voice")
    index = 0

    def push(n, video):
        nonlocal index
        rows = plan["rows"]
        while index < len(rows) and n >= rows[index]["span"][1]:
            index += 1
        image = raster(painter, video, size)
        if index < len(rows) and n >= rows[index]["span"][0]:
            composite(image, rows[index], n, painter)
        require(current(permit) is True and emit(n, image.tobytes()) == 1080*1920*3, "write")
        return len(video)

    sheet = stream(*inputs, permit, current, open_range, push, size, visual=visual)
    verify_narration(sheet, voice[1], True, 48000, voice[0])
    audio = effects(plan, painter)
    require(current(permit) is True, "stale")
    return audio, dict(sidecar=sha(payload), audio=sha(audio), source=fingerprint(sheet.frames),
                       frames=len(sheet.frames), production=False)
