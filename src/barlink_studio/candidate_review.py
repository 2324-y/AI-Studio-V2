"""Re-evaluate observations in Core. Only for numbered, isolated reference material."""
import hashlib
import json

from .candidate_qc import frames, timing


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False,
                                    separators=(",", ":")).encode()).hexdigest()


def compare(reference, observation):
    n = reference["samples"]
    count = frames(n)
    errors, unknown = [], []
    clock = timing(observation["probe"], n)
    if reference.get("kind") != "numbered" or len(reference["sequence"]) != count:
        unknown.append(["reference", 0, count])
    seen = observation["images"]
    if len(seen) != count:
        unknown.append(["coverage", min(count, len(seen)), max(count, len(seen))])
    parts, onset = 0, {}
    for i, (want, row) in enumerate(zip(reference["sequence"], seen)):
        if row["frame"] != i or row["pts"] != observation["probe"]["display"][i][0]:
            errors.append(["index", i])
        if not row["marks"]:
            unknown.append(["unreadable", i, i+1])
        elif len(want["links"]) != len(row["marks"]):
            errors.append(["source_count", i])
        parts += len(row["marks"])
        for (version, index, weight), (actual, idx, level) in zip(want["links"], row["marks"]):
            if (version != actual or idx != index or not 0 <= idx < reference["allowed"].get(actual, 0)
                    or not 1 <= weight <= 7 or abs(level-16-219*weight/7) > 15):
                errors.append(["source", i])
        if row["mae"] > 8:
            errors.append(["image", i])
        if set(row["layers"]) != set(want["layers"]) or not want["layers"]:
            unknown.append(["layers", i, i+1])
        for key, (amount, err, base) in row["layers"].items():
            if amount < 10 or err > 16 or base <= err:
                errors.append(["layer", i, key])
            else:
                onset.setdefault(key, i)
    a = observation["audio"]
    if a["mix"] != reference["mix"] or a["bed"] != reference["bed"]:
        errors.append(["mix"])
    bounds = [(i, min(n, i+4800)) for i in range(0, n, 4800)] + [(0, min(n, 24000)), (max(0, n-24000), n)]
    if [(w["start"], w["end"]) for w in a["windows"]] != bounds:
        unknown.append(["windows", 0, n])
    for w in a["windows"]:
        if w["total"] is not None and w["total"] >= -45 and (w["corr"] is None or w["corr"] < .94):
            errors.append(["correlation", w["start"]])
        if (w["end"]-w["start"] <= 4800 and w["voice"] is not None and w["voice"] >= -35
                and w["music"] is not None and w["voice"]-w["music"] < 9):
            errors.append(["masking", w["start"]])
    if len(a["events"]) != len(reference["events"]):
        unknown.append(["events", 0, n])
    for cue, ev in zip(reference["events"], a["events"]):
        if ([ev["sound"], ev["start"], ev["end"]] != cue[:3]
                or onset.get(cue[3], -1)*1600 != ev["start"] or ev["fx"] is None
                or (ev["error"] is not None and ev["error"] >= ev["fx"])):
            errors.append(["event", ev["start"]])
    if not a["silence"]:
        if (a["lag"] != 0 or (a["near"] and (a["near"]["0"] is None
                or any(x is not None and x > a["near"]["0"] for x in a["near"].values())))):
            errors.append(["offset"])
    if (a["peak"] >= 32767 or (a["error"] is not None and a["error"] > -32)
            or any(v is not None and v > -1 for v in [a["dbtp"], a["reference_dbtp"]])):
        errors.append(["levels"])
    result = "FAIL" if errors else "UNKNOWN" if unknown else "PASS"
    return dict(qc=result, clock=clock, images=len(seen), contributions=parts, onsets=onset,
                errors=errors[:20], unknown=unknown[:20], faults=len(errors), missing=len(unknown),
                report=digest(observation), reference=digest(reference), checker="numbered.av.1",
                production=False, K2="pending", publish=False, download=False)
