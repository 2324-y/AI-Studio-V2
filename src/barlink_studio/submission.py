"""Versioned, deterministic draft inputs. No queue, admission or public commit route."""

import hashlib
import json
from dataclasses import dataclass
from uuid import UUID

from .accounts import record_activity, session_owner
from .capacity import lock_draft, touch
from .storage_db import read_mode
from .volume import hash_stream, plain, require


def targets(voices, count):
    require(type(count) is int and 1 <= count <= 20 and
            (len(voices) == 1 or len(voices) == count), "count_limit")
    return voices * count if len(voices) == 1 else voices


def _ids(seq, allowed):
    require(type(seq) is list and all(type(v) is str and v in allowed for v in seq), "denied")
    require(len(set(seq)) == len(seq), "invalid")
    return sorted(seq)


def authorization(plan, voices, visuals):
    """References are immutable upload version IDs, never paths, digests or mutable names."""
    require(type(plan) is dict and set(plan) == {"count", "groups", "rules"})
    require(type(plan["groups"]) is list and type(plan["rules"]) is list)
    order = targets(voices, plan["count"])
    pools = {v: set() for v in voices}
    groups, rules = [], []
    for item in plan["groups"]:
        require(type(item) is dict and set(item) == {"voices", "visuals"})
        ids = _ids(item["voices"], pools)
        allowed = _ids(item["visuals"], visuals)
        groups.append(dict(voices=ids, visuals=allowed))
        for voice in ids:
            pools[voice].update(allowed)
    seen = set()
    for item in plan["rules"]:
        require(type(item) is dict and set(item) == {"voice", "add", "exclude"})
        voice = item["voice"]
        require(type(voice) is str and voice in pools and voice not in seen, "denied")
        seen.add(voice)
        add, exclude = _ids(item["add"], visuals), _ids(item["exclude"], visuals)
        pools[voice].update(add)
        pools[voice].difference_update(exclude)
        rules.append(dict(voice=voice, add=add, exclude=exclude))
    require(all(pools.values()), "empty_pool")
    normalized = dict(count=len(order), groups=sorted(groups, key=_canonical),
                      rules=sorted(rules, key=_canonical))
    return normalized, order, {v: sorted(ids) for v, ids in pools.items()}


def _canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf8")


@dataclass(frozen=True)
class Preview:
    payload: bytes
    checksum: str
    identities: tuple

    def public(self):
        body = json.loads(self.payload)
        return dict(revision=body["revision"], targets=body["targets"])


def narration_order(rows):
    # Keep the global asset lock order. Narrations follow server acquisition time.
    voices = [(row[-1], str(row[0]), str(row[1])) for row in rows if row[2] == "NARRATION"]
    return [version for _, _, version in sorted(voices)]


def _inputs(db, service, owner, draft):
    service.volume.bound(db)
    rows = db.execute("""SELECT asset_id,id,role,state,expected,total,samples,rate,volume_id,created
          FROM studio.uploads WHERE draft_id=%s AND owner_id=%s ORDER BY asset_id,id FOR UPDATE""",
                      (draft, owner)).fetchall()
    require(not any(r[3] in ("RECEIVING", "PREPARED") for r in rows), "incomplete")
    valid = [r for r in rows if r[3] == "VALID"]
    require(valid and all(r[8] == service.volume.volume_id for r in valid), "denied")
    data = {}
    for asset, version, role, _, checksum, size, samples, rate, volume, created in valid:
        if role != "VISUAL":
            require(samples and rate and samples > 0 and rate > 0, "timeline")
        if role == "NARRATION":
            require(samples <= service.limits.seconds * rate, "duration")
        data[str(version)] = dict(asset=str(asset), version=str(version), sha256=checksum,
            size=size, role=role, samples=samples, rate=rate, volume=str(volume))
    voices = narration_order(valid)
    visuals = [v for v, x in data.items() if x["role"] == "VISUAL"]
    require(len({data[v]["sha256"] for v in visuals}) == len(visuals), "duplicate_visual")
    require(len(visuals) <= service.limits.visuals, "count_limit")
    return data, voices, visuals


def assign(service, token, draft, plan):
    with service.locked(token, draft) as (db, owner, row):
        _, voices, visuals = _inputs(db, service, owner, draft)
        normalized, _, pools = authorization(plan, voices, visuals)
        if row[2] != normalized:
            db.execute("UPDATE studio.drafts SET plan=%s::jsonb WHERE id=%s",
                       (_canonical(normalized).decode(), draft))
            touch(db, draft)
        return pools


def _build(db, service, token, draft):
    mode = read_mode(db, lock=True)
    require(mode.mode == "NORMAL", "closed")
    owner = session_owner(db, token)
    revision, _, plan, state, live = lock_draft(db, owner, draft)
    require(state == "OPEN" and live, "closed")
    data, voices, visuals = _inputs(db, service, owner, draft)
    _, order, pools = authorization(plan, voices, visuals)
    require(not db.execute("""SELECT 1 FROM studio.objects o JOIN studio.uploads u ON u.id=o.upload_id
         WHERE u.draft_id=%s AND (o.state='WRITING' OR NOT o.exited)""", (draft,)).fetchone(), "busy")
    facts = db.execute("""SELECT u.id,o.key,o.file_id,o.bytes,o.checksum
        FROM studio.uploads u JOIN studio.objects o ON o.upload_id=u.id
        WHERE u.owner_id=%s AND u.draft_id=%s AND u.state='VALID' AND o.position=-1
        AND o.state='VALID' AND o.exited ORDER BY u.asset_id FOR UPDATE OF o""",
                       (owner, draft)).fetchall()
    require(len(facts) == len(data), "stale")
    stamps = []
    for version, key, identity, size, checksum in facts:
        item = data[str(version)]
        require(size == item["size"] and checksum == item["sha256"], "stale")
        with service.volume.read(key, identity) as src:
            info = plain(service.volume.root / key.hex)
            require(info.st_size == size, "length")
            stamps.append((key, identity, size, info.st_mtime_ns, checksum))
    session_owner(db, token)
    require(db.execute("""SELECT activity+interval '12 hours'>clock_timestamp()
                        FROM studio.drafts WHERE id=%s""", (draft,)).fetchone()[0], "closed")
    def ref(v):
        return {"asset": data[v]["asset"], "version": v}
    outputs = [dict(number=i, narration=ref(v), samples=data[v]["samples"], rate=data[v]["rate"],
                    allowed=[ref(f) for f in pools[v]]) for i, v in enumerate(order, 1)]
    payload = _canonical(dict(contract="studio.input.v1", owner=str(owner), draft=str(draft),
                              revision=revision, mode_revision=mode.revision,
                              assets=list(data.values()), targets=outputs))
    return Preview(payload, hashlib.sha256(payload).hexdigest(), tuple(stamps))


def preview(service, token, draft):
    with service.transaction() as db:
        result = _build(db, service, token, draft)
    for key, identity, size, _, checksum in result.identities:
        with service.volume.read(key, identity) as f:
            require(hash_stream(f.read, size) == checksum and not f.read(1), "hash_mismatch")
    with service.transaction() as db:
        require(_build(db, service, token, draft) == result, "stale")
    return result


def freeze(db, service, token, draft, expected):
    """For the caller's open Core transaction only. No commit, FIFO or account-slot decision."""
    require(not db.autocommit and type(expected) is Preview, "invalid")
    fresh = _build(db, service, token, draft)
    require(fresh == expected, "stale")
    body = json.loads(fresh.payload)
    owner = session_owner(db, token)
    db.execute("""INSERT INTO studio.snapshots(draft_id,owner_id,revision,payload,checksum)
                  VALUES (%s,%s,%s,%s,%s)""", (draft, owner, body["revision"],
                                                fresh.payload, fresh.checksum))
    for asset in body["assets"]:
        db.execute("""INSERT INTO studio.input_refs(draft_id,asset_id,version)
                      VALUES (%s,%s,%s)""", (draft, UUID(asset["asset"]), UUID(asset["version"])))
    session_owner(db, token)
    require(db.execute("""UPDATE studio.drafts SET state='ACCEPTED' WHERE id=%s AND state='OPEN'
         AND owner_id=%s AND activity+interval '12 hours'>clock_timestamp()""",
                       (draft, owner)).rowcount == 1, "closed")
    record_activity(db, owner)
    return fresh.checksum
