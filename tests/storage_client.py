"""In-process WSGI and isolated native fixtures shared by the DEV-03 stages."""

import hashlib
import io
import json
import secrets
import struct
import subprocess
import sys
import wave
import zlib
from uuid import UUID, uuid4

from auth_client import request, ORIGIN
from barlink_studio.accounts import Accounts
from barlink_studio.auth_api import AuthAPI, COOKIE
from barlink_studio.capacity import Limits
from barlink_studio.draft_api import DraftAPI
from barlink_studio.drafts import Drafts
from barlink_studio.media_probe import Probe


def sha(data):
    return hashlib.sha256(data).hexdigest()


def wav(samples=1100, rate=8000):
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setparams((1, 2, rate, samples, "NONE", ""))
        # Preserve actual silent edges.
        f.writeframes(bytes(2*(samples//4)) + b"\x40\x01"*(samples//2) +
                      bytes(2*(samples-samples//2-samples//4)))
    return out.getvalue()


def png(number):
    def chunk(code, data):
        return struct.pack(">I", len(data)) + code + data + struct.pack(">I", zlib.crc32(code+data))
    pixels = (b"\x00" + bytes((number, 35, 130))*16)*16
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">2I5B", 16, 16, 8, 2, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))


def login(auth, name, value):
    status, body, hdr = request(auth, "login", dict(username=name, password=value))
    assert status == 200
    return (hdr["Set-Cookie"].split(";")[0].split("=")[1], body["csrf"])


def initiate(config, connect, db, vol, directory, check, block):
    binaries = json.loads((directory / "tools.json").read_bytes())
    calls = []

    def observe(name, code, size):
        calls.append((name, code, size))

    probe = Probe(binaries, observe)
    for exe in ("ffmpeg", "ffprobe"):
        version = probe.call(exe, ["-version"]).decode().splitlines()[0].split()[2]
        check(exe, version.startswith("6.0"), "native-tool", version=version, rc=calls[-1][1])
    limits = Limits(2097152, 8388608, 128*1024**2, block)
    accounts = Accounts(config, connect)
    auth = AuthAPI(accounts, ORIGIN)
    service = Drafts(config, connect, vol, limits, probe)
    app = DraftAPI(service, ORIGIN)
    users = []
    for i in range(3):
        name, value = secrets.token_hex(10), secrets.token_hex(10)
        code = request(auth, "register", dict(username=name, password=value))[0]
        assert code == 201
        if i == 2:
            db.execute("UPDATE studio.accounts SET role='admin' WHERE login_name=%s", (name,))
        pair = login(auth, name, value)
        users.append((name, value, pair, accounts.current(pair[0]).user_id))
    return app, auth, users, calls


def call(app, session, op, data=None, raw=None, override=None, reader=None):
    t, csrf = session
    stream = raw is not None
    body = raw if stream else json.dumps(data or {}, default=str).encode()
    env = {"REQUEST_METHOD": "PUT" if stream else "POST", "wsgi.url_scheme": "https",
           "HTTP_HOST": "studio.invalid", "PATH_INFO": "/v2/drafts/" + op,
           "HTTP_ORIGIN": ORIGIN, "CONTENT_TYPE": "application/octet-stream" if stream
           else "application/json", "CONTENT_LENGTH": str(len(body)),
           "wsgi.input": reader if reader else io.BytesIO(body)}
    if t:
        env["HTTP_COOKIE"] = COOKIE + "=" + t
    if csrf:
        env["HTTP_X_CSRF_TOKEN"] = csrf
    if stream:
        env.update(HTTP_X_DRAFT=str(data["draft"]), HTTP_X_UPLOAD=str(data["upload"]),
                   HTTP_X_OFFSET=str(data["offset"]), HTTP_X_SHA256=sha(raw))
    env.update(override or {})
    headers = {}

    def receive(status, pairs):
        headers.update(pairs)
        headers["status"] = int(status.split()[0])

    result = json.loads(b"".join(app(env, receive)))
    status = headers["status"]
    assert headers["Cache-Control"] == "no-store"
    if status != 200:
        assert set(result) == {"error"} and len(result["error"]) <= 32
    return status, result


def ok(app, session, op, data=None, raw=None):
    status, response = call(app, session, op, data, raw)
    if status != 200:
        raise AssertionError(op+"_"+response["error"])
    return response


def descriptor(draft, data, role, suffix, old=None):
    return dict(draft=draft, request=uuid4(), size=len(data), checksum=sha(data),
                role=role, suffix=suffix, replaces=old)


def send(app, session, draft, data, role, suffix, old=None, *, finish=True):
    item = descriptor(draft, data, role, suffix, old)
    uid = ok(app, session, "open", item)["upload"]
    obj = dict(draft=draft, upload=uid)
    step = app.service.limits.block
    for start in range(0, len(data), step):
        ok(app, session, "chunk", dict(obj, offset=start), data[start:start+step])
    if finish:
        return ok(app, session, "finish", obj)
    return obj


def restart(directory, config, token, vol, draft, upload, stage="progress"):
    # Start from the on-disk modules and a new libpq connection. Secrets travel in stdin only.
    code = """
import sys,json,psycopg,ctypes
from uuid import UUID
from pathlib import Path
assert not ctypes.windll.shell32.IsUserAnAdmin()
sys.path.insert(0,sys.argv[1])
from barlink_studio.infrastructure import DatabaseConfig
from barlink_studio.drafts import Drafts
from barlink_studio.capacity import Limits
from barlink_studio.volume import Volume
from barlink_studio.media_probe import Probe
cfg,t,v,d,u,action=json.load(sys.stdin)
v['root']=Path(v['root'])
v['volume_id']=UUID(v['volume_id'])
service=Drafts(DatabaseConfig(*cfg),psycopg.connect,Volume(**v),
    Limits(2097152,8388608,128*1024**2,1024),Probe(json.loads(Path('tools.json').read_bytes())))
result=getattr(service,action)(t,UUID(d),UUID(u))
print(json.dumps([result['state'],result['offset']]))
"""
    result = subprocess.run([sys.executable, "-I", "-B", "-c", code,
                             str(directory.parents[2] / "System_studio_v2" / "src")],
                            input=json.dumps([[config.instance, config.port, config.password],
                                              token, vars(vol), draft, upload, stage], default=str).encode(),
                            capture_output=True, timeout=18, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode or result.stderr:
        raise AssertionError("child_" + stage)
    return json.loads(result.stdout)


def snapshot(db, vol):
    # Only equality of row/file sets is exported. No database contents in evidence.
    result = []
    for name in ("volumes", "accounts", "sessions", "login_limits", "audit", "drafts",
                 "uploads", "objects", "input_refs", "snapshots", "schema_version", "runtime"):
        result.append(db.execute("SELECT md5(coalesce(string_agg(x::text,'' ORDER BY x::text),'')) "
                                 "FROM studio." + name + " x").fetchone()[0])
    disk = [(f.name, f.stat().st_ino, f.stat().st_size, sha(f.read_bytes()))
            for f in sorted(vol.root.iterdir())]
    return result, disk
