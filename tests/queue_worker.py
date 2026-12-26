"""Independent lightweight loopback client. Receives only one role binding and local port."""

import http.client
import json
import os
import sys
import time
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from barlink_studio.workers.window import LeaseWindow


def main():
    setup = json.loads(sys.stdin.readline())
    assert set(setup) == ({"role", "instance", "bearer", "port", "evidence", "hold"} |
                          ({"handle"} if setup["hold"] else set()))
    assert "psycopg" not in sys.modules and not any(k.upper().startswith("PG") for k in os.environ)

    def post(op, data):
        msg = dict(op=op, data=data, role=setup["role"], instance=setup["instance"])
        conn = http.client.HTTPConnection("127.0.0.1", setup["port"], timeout=6)
        try:
            conn.request("POST", "/work", json.dumps(msg), {"Authorization": setup["bearer"]})
            reply = conn.getresponse()
            assert reply.status == 200
            return json.loads(reply.read(4096))
        finally:
            conn.close()

    start = time.monotonic()
    grant = post("claim", dict(request=str(uuid4())))
    clock = LeaseWindow.start(start, grant, 90)
    stamp = {k: grant[k] for k in ("task", "attempt", "version", "lease")}
    if setup["hold"]:
        import msvcrt
        assert clock.active(time.monotonic())
        fd = msvcrt.open_osfhandle(setup["handle"], os.O_WRONLY | os.O_BINARY)
        assert os.write(fd,b"synthetic-v1")==12
        os.fsync(fd)
        print(json.dumps(dict(attempt=grant["attempt"], version=grant["version"])), flush=True)
        # Simulate an unresponsive process. No media, work or further side effects.
        assert sys.stdin.readline().strip() == "exit"
        os.close(fd)
        return
    assert clock.active(time.monotonic())
    sent = time.monotonic()
    ack = post("progress", dict(stamp, request=str(uuid4()), progress=50, evidence=setup["evidence"]))
    assert clock.confirm(sent, time.monotonic(), ack)
    final = dict(stamp, request=str(uuid4()), result="ok", evidence=setup["evidence"])
    done = post("finish", final)
    assert post("finish", final) == done and done["recorded"] == "DONE"
    print(json.dumps(dict(attempt=grant["attempt"], version=grant["version"], duplicate=True,
                          no_driver="psycopg" not in sys.modules)))


if __name__ == "__main__":
    main()
