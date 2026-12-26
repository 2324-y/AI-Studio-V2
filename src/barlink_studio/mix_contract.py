"""Clocked mono PCM16 sidecar. Only Core pins a decision and the verified 07G grant."""
from array import array
from dataclasses import asdict
from math import isqrt
import sys

from .cut_contract import fingerprint, number, pack, require, sha, token, total, unpack

STEP = 480
UNIT = 1000000


def source_key(scope):
    v, c = scope["voice"], scope["context"]
    require(v["rate"] == 48000)
    total(v["samples"], v["rate"])
    token(v["sha256"], True)
    return fingerprint([token(c["account"]), token(c["batch"]), v])


def track_entry(catalogue, track):
    item = catalogue.entries.get(track["id"])
    require(item and item.readable and not item.production and item.role == "opening_music"
            and item.role == track["purpose"] and item.sha256 == track["sha256"]
            and item.version == track["version"], "resource")
    return item


def binding(scope, permit, payload, decision, authority):
    pick, art = unpack(decision), unpack(payload)
    key = pick["key"]
    require(key["voice"] == source_key(scope) and key["authorization"] == authority
            and key["access"] == "local" and pick["production"] is False, "authority")
    bound = art["bound"]
    require(bound["context"] == scope["context"] and bound["permit"] == asdict(permit)
            and bound["samples"] == scope["voice"]["samples"] and permit.input_digest == fingerprint(scope)
            and permit.batch == scope["context"]["batch"] and bound["production"] is False, "binding")
    track = pick["track"]
    if track:
        require(track["scope"] == "local" and track["approved"] is True and track["qc"] == "pass"
                and track["purpose"] == "opening_music" and track["style"] == key["style"]
                and key["style"] not in ("none", "existing", "mystery", "showcase")
                and track["start"] == 0 and track["end"] >= min(192000, bound["samples"])
                and pick["reason"] == "matched", "resource")
    else:
        require(key["required"] is False and pick["reason"] in ("not_requested", "no_match", "too_short"))
    return dict(context=fingerprint(bound), artwork=sha(payload), decision=sha(decision),
                k1=permit.k1_digest, events=art["events"], samples=bound["samples"])


def signal(raw, n):
    require(sys.byteorder == "little" and type(raw) is bytes and len(raw) == 2*n, "stem")
    return memoryview(raw).cast("h")


def fold(stereo):
    """PCM24 little-endian L/R. Reject excessive phase cancellation before quantization."""
    require(type(stereo) is bytes and 0 < len(stereo) <= 192000*6 and len(stereo) % 6 == 0)
    mono = array("h")
    source = combined = 0
    for i in range(0, len(stereo), 6):
        left = int.from_bytes(stereo[i:i+3], "little", signed=True)
        right = int.from_bytes(stereo[i+3:i+6], "little", signed=True)
        require(max(abs(left), abs(right)) < 8388607, "full_scale")
        source += 2*(left*left+right*right)
        combined += (left+right)**2
        sample = (left+right+256)//512
        require(abs(sample) < 32767, "full_scale")
        mono.append(sample)
    require(sys.byteorder == "little" and any(mono) and combined >= source * 10**(-1.2), "phase")
    return mono.tobytes()


def envelope(voice, music, events):
    """10 ms knots. Conservative 100 ms speech windows, lookahead, hold and slow recovery."""
    size = len(music)
    if not size:
        return []
    count = (size+STEP-1)//STEP
    limits = [850000]*(count+1)
    for start in range(0, size, 4800):
        a = voice[start:start+4800]
        b = music[start:start+4800]
        speech = sum(x*x for x in a)
        if speech >= len(a)*582**2:
            cap = min(320000, isqrt(UNIT**2*speech//(16*max(1, sum(x*x for x in b)))))
            for k in range(max(0, start//STEP-3), min(count+1, start//STEP+37)):
                limits[k] = min(limits[k], cap)
    for ev in events:
        for k in range(max(0, ev["sample"]//STEP-3), min(count+1, ev["stop"]//STEP+9)):
            limits[k] //= 2
    for i in reversed(range(count)):
        limits[i] = min(limits[i], limits[i+1]+45000)
    for i in range(1, count+1):
        limits[i] = min(limits[i], limits[i-1]+7000)
    # A short, non-aligned exit reaches zero before the final partial block.
    end = size//STEP
    for i in range(count+1):
        limits[i] = limits[i]*max(0, min(100, i*25, (end-i)*8))//100
    return limits


def plan(bound, voice, effects, music):
    n = number(bound["samples"], 1, 2880000)
    v = signal(voice, n)
    signal(effects, n)
    m = signal(music, min(n, 192000) if music else 0)
    require(not music or len(m) >= 19200 and any(m), "music")
    gains = envelope(v, m, bound["events"])
    return pack(dict(schema="opening.1", bound=bound, stems=[sha(x) for x in (voice, effects, music)],
                     voice=[1, 1], effects=[2, 5], rate=48000, step=STEP, unit=UNIT,
                     stop=len(m), gains=gains, production=False))


def reference(body):
    return pack(dict(kind="opening.1", digest=sha(body), size=len(body), production=False))
