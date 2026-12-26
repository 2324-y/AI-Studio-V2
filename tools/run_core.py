"""Local one-shot check, explicit migration, or foreground Core with a stop pipe."""

import json
import os
import sys
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from barlink_studio.contracts import DatabaseStatus, Health
from barlink_studio.core import probe


def connect(**params):
    import psycopg

    return psycopg.connect(**params)


def unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate setting")
    return obj


def settings():
    # No command-line secrets, DSNs, service files or inherited PostgreSQL settings.
    if any(k.upper().startswith("PG") for k in os.environ):
        raise ValueError("unexpected environment")
    if sys.stdin.isatty():
        return {}
    raw = sys.stdin.buffer.readline(8193)
    if len(raw) > 8192:
        raise ValueError("oversized configuration")
    return json.loads(raw, object_pairs_hook=unique) if raw else {}


def main(command):
    trace = uuid4().hex

    def emit(event, code, **values):
        print(json.dumps(dict(trace_id=trace, module_name="core", event=event,
                              error_code=code, **values)), flush=True)

    if command not in (["start"], ["check"], ["migrate"]):
        emit("rejected", "invalid_command")
        return 2
    try:
        config = settings()
    except (ValueError, RecursionError, OSError):
        health, code = Health(DatabaseStatus.INVALID), "invalid_config"
    else:
        health, code = probe(config, connect, migrate=command == ["migrate"])
        del config
    ready = health.database is DatabaseStatus.VERIFIED
    state = health.state
    emit(command[0], code, alive=True, database=health.database, base_ok=ready,
         sqlstate=health.sqlstate,
         mode=state.mode if state else None, revision=state.revision if state else None,
         resources="unassessed", media=health.media, media_enabled=False,
         accepting=False, dispatch=False, business="disabled", listening=False)
    if not ready:
        return 2
    if command == ["start"]:
        # No control socket. Losing the parent pipe is a request to close.
        try:
            line = sys.stdin.buffer.readline(32)
        except (KeyboardInterrupt, OSError):
            line = b""
        if line and line.strip() != b"stop":
            emit("exit", "invalid_control")
            return 2
        emit("exit", "ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
