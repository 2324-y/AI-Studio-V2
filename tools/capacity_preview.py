"""Read-only single-pool admission. No object or lease mutation and no start capability."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

M = 1024**2
LIMIT = 10240 * M
MARGIN = 10240 * M


def integer(n):
    return type(n) is int and 0 <= n < 2**63


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def demand(size, count, *, cache_mib=1344):
    check(type(cache_mib) is int and cache_mib in (1344,4096), "cache limit")
    check(integer(size) and 0 < size <= 1024*M and integer(count) and 1 <= count <= 20, "batch")
    return dict(parts=size, assembled=size, raw_cache=cache_mib*M, films=count*256*M,
                intermediate=256*M, pg_including_wal=512*M, evidence=512*M, exit=512*M,
                saved=count*256*M, client_temp=512*M)


def _measure(data, limit=LIMIT, *, cache_mib=1344):
    check(data["schema"] == "capacity/1" and data["source"].strip() and data["asof"].strip(),
          "ledger")
    check(datetime.fromisoformat(data["asof"]).tzinfo is not None, "timestamp")
    scope = demand(data["inputs"], data["targets"], cache_mib=cache_mib)
    volumes = data["volumes"]
    check(set(volumes) == set("CDEF") and all(integer(n) for n in volumes.values()), "volume")
    check(data["expected_binding"] == data["binding"] and data["binding"].strip(), "wrong_volume")
    allocations = {k: 0 for k in scope}
    used = dict.fromkeys(volumes, 0)
    held = dict(used)
    seen, settled = set(), set()
    pending = 0
    for row in data["objects"]:
        oid, device, n = row["id"], row["volume"], row["bytes"]
        check(oid.strip() and oid not in seen and device in used and integer(n), "duplicate_or_invalid")
        seen.add(oid)
        kind = row["kind"]
        check(kind in scope or kind == "legacy", "kind")
        if kind != "legacy":
            expected = {"pg_including_wal": "D", "evidence": "E"}.get(kind, "F")
            check(device == expected, "object_volume")
        state = row["state"]
        check(state in ("live", "pending", "failed", "deleted"), "state")
        if state == "deleted":
            tx = row["settlement"]
            check(row["absent"] is True and tx.strip() and tx not in settled, "deletion_unproven")
            settled.add(tx)
            continue
        used[device] += n
        if state != "live":
            pending += n
        elif kind != "legacy":
            allocations[kind] += n
            check(allocations[kind] <= scope[kind], "excess")
    check(len(seen) == len(data["inventory"]) and seen == set(data["inventory"]), "incomplete")
    # Reservations are a second view of the future byte demand. Never add them twice.
    remaining = {k: n-allocations[k] for k, n in scope.items()}
    for kind, n in remaining.items():
        held[{"pg_including_wal": "D", "evidence": "E"}.get(kind, "F")] += n
    reservations = data["reserved"]
    check(set(reservations) == {"uploads", "candidates"} and all(integer(n) for n in reservations.values()),
          "reservations")
    # During writes the DB may still charge the full object, even when partially materialised.
    overlap = (max(0, reservations["uploads"]-remaining["parts"]-remaining["assembled"]) +
               max(0, reservations["candidates"]-remaining["films"]))
    held["F"] += overlap
    peak = sum(used.values())+sum(held.values())
    server = peak-scope["saved"]-scope["client_temp"]
    # Exit and evidence may grow on different disks. Recheck the full exit allowance per disk.
    spare = {d: n-MARGIN-held[d]-(remaining["exit"] if d != "F" else 0) for d, n in volumes.items()}
    db_free = volumes["F"]-MARGIN-sum(reservations.values())
    unknown = data["unknown"]
    check(type(unknown) is list and all(isinstance(v, str) and v.strip() for v in unknown), "unknown")
    reasons = []
    if peak > limit:
        reasons.append("pool")
    if min(*spare.values(), db_free) < 0:
        reasons.append("disk")
    if unknown:
        reasons.append("unknown")
    return dict(source=data["source"], asof=data["asof"], binding=data["binding"], volumes=volumes,
                total=scope, used=used, live_credit=allocations, pending=pending,
                remaining=remaining, reserved=reservations, reservation_overlap=overlap,
                required=held, margin=spare, db_margin=db_free, peak=peak,
                server_only_delta=limit-server, pool_delta=limit-peak, limit=limit,
                unknown=unknown, status="BLOCKED" if reasons else "PASS",
                first=reasons[0] if reasons else None, reasons=reasons)


def assess(data):
    stamp = datetime.now(timezone.utc).isoformat()
    try:
        result = _measure(data)
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        result = dict(status="UNKNOWN", first=str(exc), unknown=["invalid_ledger"])
    return dict(result, checked=stamp, launch_authorized=False)


def unique(pairs):
    obj = dict(pairs)
    check(len(obj) == len(pairs), "duplicate_field")
    return obj


if __name__ == "__main__":
    try:
        result = assess(json.loads(Path(sys.argv[1]).read_bytes(), object_pairs_hook=unique))
    except (IndexError, OSError, ValueError):
        result = assess({})
    print(json.dumps(result, ensure_ascii=True, sort_keys=True))
    sys.exit(0 if result["status"] == "PASS" else 2)
