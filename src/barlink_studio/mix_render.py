"""Render-side audio pass. Trusted inputs arrive separately from the small command."""
from array import array
from functools import lru_cache
from io import BytesIO
import wave

from .accent_render import effects, grant
from .cut_contract import require, sha, unpack
from .mix_contract import STEP, UNIT, binding, fold, plan, reference, signal, track_entry


@lru_cache(maxsize=1)
def _decode(raw, length):
    with wave.open(BytesIO(raw), "rb") as w:
        require(w.getparams()[:4] == (2, 3, 48000, length), "format")
        data = w.readframes(length)
        require(len(data) == length*6)
        return fold(data)


def opening(catalogue, decision, samples):
    pick = unpack(decision)
    require(pick["library"] == catalogue.digest, "snapshot")
    track = pick["track"]
    if track is None:
        return b""
    entry = track_entry(catalogue, track)
    require(entry.size <= 2*1024*1024)
    with catalogue.resolve(entry.name, entry.role, entry.version, pick["library"]) as src:
        raw = src.read_bytes()
        require(sha(raw) == track["sha256"], "resource")
        return _decode(raw, track["end"])[:2*samples]


def blocks(body, voice, fx, music):
    control = unpack(body)
    require(body == plan(control["bound"], voice, fx, music), "plan")
    n = control["bound"]["samples"]
    a, b, c = signal(voice, n), signal(fx, n), signal(music, control["stop"])
    gains = control["gains"]
    for start in range(0, n, 48000):
        mix, bed = array("h"), array("h")
        for i in range(start, min(n, start+48000)):
            y = 0
            if i < len(c):
                k, t = divmod(i, STEP)
                gain = gains[k]*(STEP-t)+gains[k+1]*t
                y = (c[i]*gain+STEP*UNIT//2)//(STEP*UNIT)
            value = a[i]+(2*b[i]+2)//5+y
            require(-32767 < value < 32767, "clip")
            bed.append(y)
            mix.append(value)
        yield mix.tobytes(), bed.tobytes()


def mix(command, trusted, body, inputs, permit, current, facts, payload, ticket, painter,
        voice, decision, authority, catalogue, emit, *, visual=None):
    require(type(command) is bytes and 0 < len(command) <= 4096 and command == trusted
            and command == reference(body) and current(permit) is True, "reference")
    require(ticket == grant(inputs, permit, current, facts, payload, painter, visual=visual), "artwork")
    bound = binding(unpack(inputs[0]), permit, payload, decision, authority)
    require(unpack(body)["bound"] == bound, "identity")
    fx = effects(unpack(payload), painter)
    music = opening(catalogue, decision, bound["samples"])
    for part, bed in blocks(body, voice, fx, music):
        require(current(permit) is True, "stale")
        require(emit(part, bed) == len(part), "write")
    require(current(permit) is True, "stale")
    return reference(body)
