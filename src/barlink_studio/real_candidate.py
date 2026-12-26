"""Core validation of isolated, unnumbered voice or locally authorized opening music.

The legacy pixel classifier cannot decide adjacent-frame identity. Require a
second reconstruction from independently indexed raster bytes, plus the
encoder's actual ingress, packet identities and full decoded output.
"""
from dataclasses import dataclass

from .candidate_review import digest
from .cut_contract import fingerprint, require, sha, unpack
from .real_review import recheck, OPENING

KIND = "isolated-real-voice-v1"


@dataclass(frozen=True)
class Inspection:
    inputs: tuple
    permit: object
    visual: object
    frozen: object
    reads: dict
    trace: object
    ingress: bytes
    final: object
    replay: tuple
    face: str
    pages: tuple
    decoded: tuple


def clock(reference):
    if reference.get("kind") not in (KIND,OPENING):
        return reference["samples"], 48000
    n, rate = reference["native"], reference["rate"]
    require(type(n) is type(rate) is int and rate > 0 and 0 < n <= rate*60
            and type(reference["samples"]) is int and reference["samples"] == (n*48000+rate-1)//rate,
            "sample_clock")
    return n, rate


def reference_for(inputs, used, voice, font, video, trace, mix=None):
    scope = unpack(inputs[0])
    ctx, v = scope["context"], scope["voice"]
    return dict(kind=OPENING if mix is not None else KIND, **({"opening":mix.stamp()} if mix is not None else {}), allowed=[a["version"] for a in scope["pool"]],
                native=v["samples"], rate=v["rate"], samples=(v["samples"]*48000+v["rate"]-1)//v["rate"],
                batch=ctx["batch"], owner=ctx["account"], target=ctx["output"], snapshot=scope["snapshot"],
                inputs=[sha(x) for x in inputs], used=used, voice=voice, font=font, video=video, trace=trace)


def binding_fields(reference, k1):
    r = reference
    return dict(owner=r["owner"], target=r["target"], snapshot=r["snapshot"],
                plan=r["inputs"][3], k1=k1, mix=r["opening"]["mix"] if r["kind"]==OPENING else r["voice"], assets=fingerprint(r["allowed"]),
                video=r["video"], timeline=r["trace"], inputs=fingerprint(r["inputs"]),
                decision=fingerprint([r["kind"], r["font"], r["used"]]))


def verify_real(reference, observation, item, challenge, current):
    """Re-evaluate raw facts both before the receipt and again before publication."""
    require(set(observation) == {"challenge", "file", "inspection"}
            and observation["challenge"] == challenge and type(observation["inspection"]) is Inspection,
            "reader")
    evidence = observation["inspection"]
    permit = evidence.permit
    native = clock(reference)
    binding = item["binding"]
    require(item["entity"] == evidence.frozen.entity and observation["file"] == item["entity"]["sha"]
            and permit.attempt == str(item["attempt"]) and permit.execution == item["version"]
            and str(item["batch"]) == permit.batch and reference["batch"] == permit.batch
            and reference["target"] == str(item["target"]) and str(item["owner"]) == reference["owner"]
            and binding["reference"] == digest(reference), "identity")
    require(all(binding[k] == value for k, value in binding_fields(reference, permit.k1_digest).items()),
            "binding")
    scope, facts = (unpack(x) for x in evidence.inputs[:2])
    cues = [{k: c[k] for k in ("text", "start", "end")} for c in facts["cues"]]
    require((scope["voice"]["samples"], scope["voice"]["rate"]) == native
            and list(evidence.pages) == cues and evidence.face == evidence.frozen.font,
            "narration")
    report = recheck(evidence.inputs, permit, current, evidence.visual, evidence.frozen,
                     evidence.reads, evidence.trace, evidence.ingress, evidence.final)
    require(reference == reference_for(evidence.inputs, report["continuous"], evidence.frozen.voice,
                                       evidence.face, report["video"], report["trace"],evidence.frozen.mix), "reference")
    count = report["clock"]["frames"]
    require(type(evidence.replay) is tuple and len(evidence.replay) == len(evidence.decoded) == count
            and tuple(evidence.trace.writes) == evidence.replay, "reconstruction")
    for n, (slot, pts, checksum) in enumerate(evidence.decoded):
        require(type(slot) is type(pts) is int and slot == n and pts == evidence.final.pictures[n][1]
                and type(checksum) is str and len(checksum) == 64 and bytes.fromhex(checksum).hex() == checksum,
                "decoded_frame")
    require(current(permit) is True, "stale")
    # No publication on legacy observations alone, missing reads, or an unresolved comparison.
    return dict(checker=reference["kind"], qc="PASS", isolated_k2="PASS", K2="pending", production=False,
                publish=False, download=False, missing=0, faults=0, reference=digest(reference),
                report=digest([challenge, report, evidence.replay, evidence.decoded]),
                clock=report["clock"], trace=report["trace"], contributions=report["contributions"],
                holds=report["holds"], captions=report["captions"], active=report["active"],
                pixel_only=report["identification"], ingress=evidence.frozen.ingress,
                decoded=report["decoded"], proof_source="root-clock+ingress+independent-replay+full-decode")
