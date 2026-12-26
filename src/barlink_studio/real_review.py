"""Recheck isolated speech and local opening observations. No grant, publication or download path.

Only the trusted reader, encoder and independent final decoder supply observations.
A caller replaying historical records must keep the result outside the active queue.
"""
from dataclasses import dataclass
from math import isfinite

from .candidate_qc import timing
from .real_mix import Stems, OPENING
from .caption_layer import schedule
from .cut_contract import fingerprint, require, token, unpack
from .k2_media import verify_ingress
from .k2_trace import reviewed_claims


@dataclass(frozen=True)
class DecoderFacts:
    entity: dict
    video: str
    probe: dict
    pictures: tuple
    pcm: str
    audio: dict
    peaks: tuple


@dataclass(frozen=True)
class Frozen:
    entity: dict
    video: str
    voice: str
    font: str
    ingress: str
    mix: Stems | None = None


def source_rows(trace, reads):
    """Reader rows use the K1 clock's ticks. Check every appearance, including holds."""
    require(len(trace.frames) == len(trace.raw) > 0, "coverage")
    count = 0
    for row, hashes in zip(trace.frames, trace.raw, strict=True):
        require(1 <= len(row) == len(hashes) <= 2, "coverage")
        for item, digest in zip(row, hashes, strict=True):
            measured = reads.get((item.version, item.index))
            require(measured is not None and measured ==
                    (item.content, item.pts, item.ticks, token(digest, True)), "actual_reader")
            count += 1
    return count


def numeric(x):
    return type(x) in (int, float) and isfinite(x)


def pictures(slots, display, rows):
    require(len(slots) == len(display) == len(rows) > 0, "image_coverage")
    captions = 0
    for n, (lines, target, observed) in enumerate(zip(slots, display, rows, strict=True)):
        index, pts, y, uv, glyphs = observed
        require(type(index) is int and type(pts) is int and (index, pts) == (n, target[0]), "image_clock")
        require(all(numeric(v) and 0 <= v <= 8 for v in (y, uv)), "image_error")
        require((lines is None) == (glyphs is None), "subtitle_coverage")
        if lines is not None:
            pixels, err, base = glyphs
            require(type(pixels) is int and 10 <= pixels <= 1080*240 and numeric(err)
                    and numeric(base) and 0 <= err <= 16 and err < base <= 255, "subtitle_error")
            captions += 1
    return captions


def voice_only(samples, voice, audio, levels):
    """Exact effective prefix. Reuse the same objective limits for unnumbered speech."""
    require(audio["mix"] == token(voice, True) and audio["silence"] is False
            and audio["events"] == [], "voice_binding")
    return check_sound(samples,audio,levels,False)


def opening_only(samples,voice,audio,levels,mix,scope,permit):
    require(type(mix) is Stems and mix.stamp()["mix"]==audio["mix"] and mix.stamp()["bed"]==audio["bed"]
            and audio["silence"] is False and audio["events"]==[], "opening_binding")
    proof=mix.verify(scope,permit,voice)
    require(proof["samples"]==samples and proof["audio"]==audio["mix"],"mix")
    return check_sound(samples,audio,levels,True)


def check_sound(samples,audio,levels,opening):
    require(type(audio["lag"]) is int and audio["lag"] == 0, "offset")
    near = audio["near"]
    if samples > 3200:
        require(set(near) == {"-1600", "-2", "-1", "0", "1", "2", "1600"}
                and all(numeric(x) and -1 <= x <= 1 for x in near.values())
                and near["0"] >= .94 and near["0"] == max(near.values()), "offset")
    bounds = [(i, min(i+4800, samples)) for i in range(0, samples, 4800)]
    bounds += [(0, min(samples, 24000)), (max(0, samples-24000), samples)]
    windows = audio["windows"]
    require([(w["start"], w["end"]) for w in windows] == bounds, "audio_coverage")
    active = 0
    for w in windows:
        rms = w["total"]
        if opening:
            require(all(x is None or numeric(x) for x in (rms,w["voice"],w["music"],w["bg"]))
                    and w["bg"]==w["music"],"mix")
            if w["start"]>=192000:
                require(w["music"] is None and w["voice"]==rms,"spill")
            if w["voice"] is not None and w["voice"]>=-35 and w["end"]-w["start"]<=4800:
                require(not (w["music"] is not None and w["voice"]-w["music"]<9),"masking")
        else:
            require(rms == w["voice"] and (rms is None or numeric(rms))
                    and w["music"] is None and w["bg"] is None, "voice_mix")
        if rms is not None and rms >= -45:
            require(numeric(w["corr"]) and .94 <= w["corr"] <= 1, "correlation")
            active += 1
    require(active > 0 and type(audio["peak"]) is int and 0 < audio["peak"] < 32767
            and len(levels) == 2 and all(numeric(x) and x <= -1 for x in levels)
            and (audio["error"] is None or numeric(audio["error"]) and audio["error"] <= -32), "levels")
    return active


def recheck(inputs, permit, current, visual, frozen, reads, trace, ingress, final, *, occupied=()):
    """Fail closed on contradictions. Consistency never resolves pixel ambiguity or K2."""
    require(type(frozen) is Frozen and type(final) is DecoderFacts, "evidence")
    entity = frozen.entity
    require(set(entity) == {"id", "size", "sha"} and type(entity["id"]) is str and entity["id"]
            and type(entity["size"]) is int and entity["size"] > 0 and token(entity["sha"], True)
            and fingerprint(entity) == fingerprint(final.entity)
            and token(frozen.video, True) == final.video, "substitution")
    scope, menu, plan = (unpack(inputs[i]) for i in (0, 1, 3))
    voice = scope["voice"]
    require(voice == plan["audio"]["narration"] and plan["audio"]["reference"] == "excluded"
            and not plan["effects"], "unsupported_mix")
    samples = (voice["samples"]*48000 + voice["rate"]-1)//voice["rate"]
    slots = schedule(plan, menu["cues"], voice["rate"])
    layer = fingerprint(["caption.yuv420.words.2", token(frozen.font, True), slots])
    used = reviewed_claims(inputs, permit, current, (1080, 1920), layer, trace, occupied, visual=visual)
    contributions = source_rows(trace, reads)
    require(verify_ingress(ingress, trace.writes, 3110400) == frozen.ingress, "encoder_report")
    clock = timing(final.probe, samples)
    require(clock["frames"] == len(slots) == len(trace.frames)
            and token(final.pcm, True) == final.probe["pcm"], "decoder_binding")
    captions = pictures(slots, final.probe["display"], final.pictures)
    if frozen.mix is None:
        active = voice_only(samples, frozen.voice, final.audio, final.peaks)
    else:
        active = opening_only(samples,frozen.voice,final.audio,final.peaks,frozen.mix,scope,permit)
    require(current(permit) is True, "stale")
    return dict(schema=OPENING if frozen.mix is not None else "unnumbered.voice.1", clock=clock, entity=entity.copy(), video=final.video,
                trace=trace.chain, decoded=fingerprint([final.probe, final.pictures, final.audio, final.peaks]),
                contributions=contributions, continuous=used, holds=contributions-len(used),
                captions=captions, active=active, observed="consistent", identification="UNKNOWN",
                qc="UNKNOWN", K2="pending", production=False, publish=False, download=False)
