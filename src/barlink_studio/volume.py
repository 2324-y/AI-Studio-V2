"""Fail-closed NTFS binding. Only server-generated UUIDs address flat objects."""

import ctypes as c
import hashlib
import json
import os
import re
import shutil
import stat
import struct
from contextlib import contextmanager
from ctypes import wintypes as w
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID


class Refused(Exception):
    """A closed set of client-safe reasons."""


def require(test, code="invalid"):
    if not test:
        raise Refused(code)


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _check(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


def _api(name, result, *types):
    fn = getattr(c.WinDLL("kernel32", use_last_error=True), name)
    fn.argtypes = types
    fn.restype = result
    return fn


D, H, W, P = w.DWORD, w.HANDLE, w.LPCWSTR, c.c_void_p


@contextmanager
def _handle(path, access=0, flags=0, share=3):
    handle = _api("CreateFileW", H, W, D, D, P, D, D, H)(str(path), access, share, None, 3, flags, None)
    _check(handle != H(-1).value)
    try:
        yield handle
    finally:
        _check(_api("CloseHandle", w.BOOL, H)(handle))


def identify(mount):
    """Match the audited device number, single extent, NT device, GUID and serial."""
    require(type(mount) is str and len(mount) == 3 and Path(mount).anchor == mount, "volume")
    vol, fs, dev, label = (c.create_unicode_buffer(512) for _ in range(4))
    serial, attrs, mx = D(), D(), D()
    _check(_api("GetVolumeNameForVolumeMountPointW", int, W, P, D)(mount, vol, 512))
    _check(_api("GetVolumeInformationW", int, W, P, D, P, P, P, P, D)(
        mount, label, 512, c.byref(serial), c.byref(mx), c.byref(attrs), fs, 512))
    require(fs.value == "NTFS" and not attrs.value & 0x80000, "volume")
    with _handle(mount, flags=0x02000000, share=7) as handle:
        _check(0 < _api("GetFinalPathNameByHandleW", D, H, P, D, D)(handle, dev, 512, 2) < 512)
    with _handle(vol.value.rstrip(chr(92)), share=7) as handle:
        def query(code):
            buf, length = c.create_string_buffer(512), D()
            _check(_api("DeviceIoControl", int, H, D, P, D, P, D, P, P)(
                handle, code, None, 0, buf, 512, c.byref(length), None))
            return buf.raw[:length.value]

        kind, disk, part = struct.unpack("<III", query(0x2d1080))
        count, number, offset, length = struct.unpack_from("<I4xI4xqq", query(0x560000))
    require(kind == 7 and disk == number and count == 1, "volume")
    return dict(guid=vol.value.casefold(), device=dev.value.rstrip(chr(92)), serial=serial.value,
                disk=disk, part=part, offset=offset, length=length, label=label.value)


def file_id(info):
    return f"{info.st_dev}.{info.st_ino}.{info.st_birthtime_ns}"


def plain(path, folder=False):
    info = path.lstat()
    require(not info.st_file_attributes & 0x400 and path.resolve(strict=True) == path, "redirect")
    require(stat.S_ISDIR(info.st_mode) if folder else
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "redirect")
    return info


@dataclass(frozen=True)
class Volume:
    volume_id: UUID
    root: Path
    identity: dict
    device: str
    root_id: str
    marker: str
    purpose: str = "media"

    @property
    def filesystem(self):
        return self.identity["guid"]

    @property
    def binding(self):
        return fingerprint([self.volume_id.hex, self.identity, self.root_id, str(self.root),
                            self.device, self.marker, self.purpose])

    def verify(self):
        testing = self.purpose == "test"
        require(self.purpose in {"test", "media"} and self.root.parent == Path(self.root.anchor)
                and self.root.is_absolute() and self.root.name not in ("", ".", "..")
                and re.fullmatch(r"Barlink-DEV03-[0-9a-f]{32}" if testing else
                                 r"Barlink-Media-[0-9a-f]{32}", self.root.name), "volume")
        require(identify(self.root.anchor) == self.identity and
                file_id(plain(self.root, True)) == self.root_id, "volume")
        marker = self.root / ("test.id" if testing else "media.id")
        require(plain(marker).st_size <= 256 and marker.read_bytes() ==
                (self.purpose + ":" + self.marker).encode(), "marker")

    def register(self, db):
        self.verify()
        db.execute("""INSERT INTO studio.volumes(volume_id,filesystem,device,binding,purpose)
                      VALUES (%s,%s,%s,%s,%s) ON CONFLICT(volume_id) DO NOTHING""",
                   (self.volume_id, self.filesystem, self.device, self.binding, self.purpose))
        self.bound(db)

    def bound(self, db):
        self.verify()
        row = db.execute("""SELECT filesystem,device,binding,purpose FROM studio.volumes
            WHERE volume_id=%s AND enabled""", (self.volume_id,)).fetchone()
        require(row == (self.filesystem, self.device, self.binding, self.purpose), "volume")

    def free(self):
        self.verify()
        return shutil.disk_usage(self.root).free

    @contextmanager
    def target(self, key):
        require(type(key) is UUID, "invalid_key")
        with _handle(self.root, flags=0x02200000):
            self.verify()
            yield self.root / key.hex

    @contextmanager
    def read(self, key, expected):
        with self.target(key) as path:
            require(file_id(plain(path)) == expected, "ownership")
            with path.open("rb") as stream:
                require(file_id(os.fstat(stream.fileno())) == expected, "ownership")
                yield stream

    def authority(self):
        auth=getattr(self,"_media",None)
        require(type(auth) is MediaAuthority, "volume")
        auth.check(self)
        return auth

    def check_service(self, db, core, run):
        auth=self.authority()
        require(type(core.epoch) is UUID and auth.database==core.config.instance and auth.run==run
                and callable(getattr(self,"allocation_gate",None)), "volume")
        identity=db.execute("""SELECT current_database(),current_setting('cluster_name'),current_user,
            session_user,current_setting('server_version_num')::int/10000,epoch
            FROM studio.queue_runtime WHERE singleton FOR SHARE""").fetchone()
        require(identity==(auth.database,auth.database,"studio_auth","studio_auth",16,core.epoch),"ownership")
        self.bound(db)
        require(db.execute("""SELECT run FROM studio.delivery_root WHERE database_name=current_database()
            AND volume=%s AND binding=%s""",(self.volume_id,self.binding)).fetchall()==[(run,)],"volume")

    def start_file(self,key,ident,origin):
        auth=self.authority()
        require(type(key) is UUID and type(ident) is str and origin["kind"] in ("upload","render"))
        with self.target(key) as path, read_pin(auth.journal,True):
            require(file_id(plain(path))==ident and path.stat().st_size==0, "ownership")
            evidence(auth.journal/(key.hex+".open"),dict(run=str(auth.run),binding=self.binding,
                volume=str(self.volume_id),key=str(key),id=ident,origin=origin))

    def registration(self,key):
        auth=self.authority()
        require(type(key) is UUID)
        with read_pin(auth.journal,True):
            path=auth.journal/(key.hex+".open")
            with read_pin(path,False):
                require(plain(path).st_size<=4096)
                record=json.loads(path.read_bytes())
            require(record["key"]==str(key) and record["binding"]==self.binding
                    and record["volume"]==str(self.volume_id) and record["run"]==str(auth.run), "ownership")
            return record

    def confirm_writer(self,key,fact):
        auth=self.authority()
        opened=self.registration(key)
        require(opened["id"]==fact["id"] and type(fact["size"]) is int and fact["size"]>0
                and re.fullmatch("[0-9a-f]{64}",fact["sha"]),"ownership")
        with read_pin(auth.journal,True):
            evidence(auth.journal/(key.hex+".writer"),dict(opened=opened,entity=fact))

    def writer_record(self,key):
        opened=self.registration(key)
        auth=self.authority()
        with read_pin(auth.journal,True):
            path=auth.journal/(key.hex+".writer")
            with read_pin(path,False):
                require(plain(path).st_size<=4096)
                rec=json.loads(path.read_bytes())
        require(rec["opened"]==opened and rec["entity"]["id"]==opened["id"],"conflict")
        return rec

    def register_file(self,key,ident,size,checksum):
        auth=self.authority()
        record=self.writer_record(key)
        opened=record["opened"]
        require(record["entity"]==dict(id=ident,size=size,sha=checksum),"conflict")
        require(opened["id"]==ident and type(size) is int and size>0, "ownership")
        with self.target(key) as path, read_pin(path,False), self.read(key,ident) as src:
            require(plain(path).st_size==size and hashlib.file_digest(src,"sha256").hexdigest()==checksum,
                    "hash_mismatch")
            with read_pin(auth.journal,True):
                auth.check(self)
                evidence(auth.journal/(key.hex+".closed"),dict(opened=opened,
                         entity=dict(id=ident,size=size,sha=checksum)))

    def write_identity(self, key, owner, upload, position, size, checksum, epoch):
        auth = self.authority()
        require(all(type(v) is UUID and v.int for v in (key,owner,upload,epoch)), "ownership")
        return dict(key=str(key),owner=str(owner),upload=str(upload),position=position,
                    size=size,sha=checksum,epoch=str(epoch),run=str(auth.run),binding=self.binding)

    def plan_write(self,key,owner,upload,position,size,checksum):
        auth = self.authority()
        require(owner in auth.owners, "ownership")
        marker = self.write_identity(key,owner,upload,position,size,checksum,self._writer_epoch)
        with read_pin(auth.journal, True):
            evidence(auth.journal/(key.hex+".intent"),marker)

    def unopened(self,key,owner,upload,position,size,checksum,epoch):
        auth = self.authority()
        expected = self.write_identity(key,owner,upload,position,size,checksum,epoch)
        with read_pin(auth.journal, True), self.target(key) as path:
            plan = auth.journal/(key.hex+".intent")
            with read_pin(plan,False):
                require(plain(plan).st_size<=4096 and json.loads(plan.read_bytes())==expected,"ownership")
            for p in [path]+[auth.journal/(key.hex+suffix)
                             for suffix in (".enter",".open",".writer",".closed")]:
                try:
                    p.lstat()
                except FileNotFoundError:
                    continue
                return False
            auth.check(self)
            return True

    def create(self, key, read, size, checksum, *, intent=None, recheck=None):
        media = self.purpose == "media"
        if media:
            require(type(intent) is dict and set(intent) == {"upload", "owner", "position"}
                    and type(intent["position"]) is int and intent["position"] >= -1
                    and all(type(intent[k]) is str and re.fullmatch(
                        "[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}", intent[k])
                        for k in ("owner", "upload")), "ownership")
            intent = dict(intent)
            owner = UUID(intent["owner"])
            epoch = getattr(self, "_writer_epoch", None)
            def authorized():
                require(type(epoch) is UUID and epoch.int and self._writer_epoch == epoch
                        and UUID(intent["upload"]).int and owner in self.authority().owners, "ownership")
            authorized()
        with self.target(key) as path:
            if media:
                authorized()
                if recheck is not None:
                    recheck()
                    marker = self.write_identity(key,owner,UUID(intent["upload"]),intent["position"],
                                                 size,checksum,epoch)
                    journal = self.authority().journal
                    with read_pin(journal,True):
                        plan = journal/(key.hex+".intent")
                        with read_pin(plan,False):
                            require(plain(plan).st_size<=4096 and json.loads(plan.read_bytes())==marker,"ownership")
                        authorized()
                        evidence(journal/(key.hex+".enter"),marker)
            with path.open("xb") as stream:
                identity = file_id(os.fstat(stream.fileno()))
                if media:
                    self.start_file(key,identity,dict(kind="upload",size=size,sha=checksum,
                                    epoch=str(epoch),**intent))
                    authorized()
                def source(amount):
                    data = read(amount)
                    if media:
                        require(self._writer_epoch == epoch and owner in self._media.owners,"ownership")
                    return data
                value = hash_stream(source, size, stream)
                require(value == checksum, "hash_mismatch")
                stream.flush()
                os.fsync(stream.fileno())
            require(file_id(plain(path)) == identity and path.stat().st_size == size, "ownership")
            if media:
                authorized()
                self.confirm_writer(key,dict(id=identity,size=size,sha=checksum))
                self.register_file(key,identity,size,checksum)
                if recheck is not None:
                    recheck()
            return identity

    def discard(self, key, expected, *, expected_content=None, authorize=None):
        # Delete by the verified handle. Busy, denied and unknown propagate.
        import msvcrt

        with self.target(key) as path:
            require(file_id(plain(path)) == expected, "ownership")
            with _handle(path, 0x80010000, 0x00200000, 0) as handle:
                copy = H()
                proc = H(-1)
                _check(_api("DuplicateHandle", int, H, H, H, P, D, w.BOOL, D)(
                    proc, handle, proc, c.byref(copy), 0, False, 2))
                with os.fdopen(msvcrt.open_osfhandle(copy.value, os.O_RDONLY | os.O_BINARY), "rb") as stream:
                    info = os.fstat(stream.fileno())
                    require(file_id(info) == expected and info.st_nlink == 1, "ownership")
                    if expected_content is not None:
                        require(info.st_size == expected_content["size"] and
                                hashlib.file_digest(stream, "sha256").hexdigest() == expected_content["sha"],
                                "ownership")
                        self.verify()
                        authorize()
                        require(os.fstat(stream.fileno()).st_nlink == 1, "ownership")
                delete = w.BOOL(True)
                _check(_api("SetFileInformationByHandle", int, H, D, P, D)(
                    handle, 4, c.byref(delete), c.sizeof(delete)))
            self.verify()
            try:
                path.lstat()
            except FileNotFoundError:
                return
            raise Refused("busy")



@contextmanager
def read_pin(path, folder):
    """Keep the directory chain stable and deny write/delete sharing for pinned files."""
    with _handle(path, 0 if folder else 0x80000000,
                 flags=0x00200000 | (0x02000000 if folder else 0), share=3 if folder else 1) as pinned:
        yield pinned


def hash_stream(read, size, sink=None):
    result = hashlib.sha256()
    while size:
        block = read(min(65536, size))
        require(type(block) is bytes and 0 < len(block) <= min(size, 65536), "length")
        if sink is not None:
            require(sink.write(block) == len(block), "write")
        result.update(block)
        size -= len(block)
    return result.hexdigest()


@dataclass(frozen=True)
class MediaAuthority:
    """Installed only by the supervisor, never constructed from an HTTP body."""
    database: str
    run: UUID
    binding: str
    marker_id: str
    cache: Path
    cache_id: str
    journal: Path
    journal_id: str
    release: str
    current: object
    owners: frozenset
    directory: bool = False

    def check(self, vol):
        require(type(vol) is Volume and vol.purpose=="media" and self.binding==vol.binding
                and vol.root.name=="Barlink-Media-"+vol.volume_id.hex
                and type(self.run) is UUID and self.run.int and re.fullmatch("bl01_[0-9a-f]{24}",self.database)
                and re.fullmatch("[a-f0-9]{64}",self.release), "volume")
        vol.verify()
        require(file_id(plain(vol.root/"media.id"))==self.marker_id, "marker")
        require(self.cache.parent==Path(vol.root.anchor) and self.cache.name=="Barlink-Cache-"+vol.volume_id.hex
                and self.journal.is_absolute() and self.journal.anchor!=vol.root.anchor
                and self.journal.name=="registry-"+self.run.hex
                and file_id(plain(self.cache,True))==self.cache_id
                and file_id(plain(self.journal,True))==self.journal_id, "ownership")
        require(type(self.owners) is frozenset and (self.owners or self.directory is True) and all(type(k) is UUID and k.int for k in self.owners),"ownership")
        require(callable(self.current) and self.current() is True, "closed")


def evidence(path, data):
    """Exclusive write, immutable exact replay. A torn receipt blocks re-entry."""
    payload=json.dumps(data,sort_keys=True,separators=(",",":"),allow_nan=False).encode()
    require(0<len(payload)<=4096)
    try:
        with path.open("xb") as out:
            require(out.write(payload)==len(payload))
            out.flush()
            os.fsync(out.fileno())
    except FileExistsError:
        pass
    with read_pin(path,False):
        require(plain(path).st_size==len(payload) and path.read_bytes()==payload,"conflict")
