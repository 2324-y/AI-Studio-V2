"""Cleanup only against the exact, leased manifest issued by Core."""

import time
from uuid import UUID

from ..contracts import WorkerRole

ROLE = WorkerRole.CLEANUP


def clean_one(volume, call):
    """The launcher binds one trusted volume and a role-specific loopback call."""
    from ..volume import read_pin, require

    start = time.monotonic()
    grant = call("claim", {})
    if grant == {"waiting": True} and grant["waiting"] is True:
        return grant
    require(set(grant) == {"key","volume","binding","entity","generation","lease","window_ms"})
    require(grant["volume"] == str(volume.volume_id) and grant["binding"] == volume.binding)
    require(type(grant["generation"]) is int and grant["generation"] > 0 and volume.purpose in ("test","media"))
    for field in ("key", "lease"):
        value = grant[field]
        require(type(value) is str and len(value) == 36)
        try:
            require(str(UUID(value)) == value)
        except ValueError:
            require(False)
    key = UUID(grant["key"])
    tag = dict(key=str(key),lease=grant["lease"], generation=grant["generation"])
    cutoff = start + grant["window_ms"]/1000

    def authorize():
        require(time.monotonic() < cutoff)
        begin = time.monotonic()
        limit = call("arm", tag)["remaining_ms"]
        require(time.monotonic()+0.01 < min(cutoff,begin+limit/1000))

    fact = grant["entity"]
    try:
        with read_pin(volume.root, True), read_pin(volume.root/(volume.purpose+".id"), False):
            volume.verify()
            volume.discard(key, fact["id"], expected_content=fact, authorize=authorize)
    except Exception:
        call("failed", tag)
        raise
    # If this reply is lost, retry only the report. Never execute a second unlink.
    require(call("unlinked", tag)=={"state":"OBSERVED"})
    return call("removed", tag)
