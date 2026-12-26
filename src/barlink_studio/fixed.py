"""Trusted local catalogue. No path or activation bit originates in a Worker request."""
import hashlib
import json
import re
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import MappingProxyType

from .volume import fingerprint, identify, plain, read_pin, require


def identity(path, folder=False):
    st = plain(path, folder)
    return hashlib.sha256(str((st.st_dev, st.st_ino, st.st_birthtime_ns)).encode()).hexdigest()


def safe_key(key):
    require(type(key) is str and 0 < len(key) <= 512)
    parts = PurePosixPath(key)
    require(parts.parts and not parts.is_absolute() and parts.as_posix() == key)
    for part in parts.parts:
        require(re.fullmatch(r"[-_a-zA-Z0-9. ()]+", part) and not part.endswith((".", " "))
                and not part.startswith(" ") and not re.fullmatch(
                    r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])", part.split(".")[0]))
    return key


@dataclass(frozen=True)
class Entry:
    name: str
    role: str
    version: str
    source: str
    key: str
    size: int
    sha256: str
    identity: str
    readable: bool
    isolated: bool
    production: bool


class Catalogue:
    """Server supplies a pinned digest and root from independent deployment configuration."""

    def __init__(self, root, snapshot, expected):
        require(type(snapshot) is bytes and hashlib.sha256(snapshot).hexdigest() == expected)
        data = json.loads(snapshot)
        require(set(data) == {"volume", "folder", "entries", "aliases"})
        self.root = Path(root)
        self.digest = expected
        self.volume = data["volume"]
        self.folder = data["folder"]
        entries = {}
        seen = set()
        for row in data["entries"]:
            item = Entry(**row)
            require(item.name not in entries and safe_key(item.key).casefold() not in seen)
            require(all(re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", v)
                        for v in (item.name, item.role, item.version, item.source)))
            require(type(item.size) is int and item.size > 0 and item.production is False
                    and type(item.readable) is bool and type(item.isolated) is bool
                    and re.fullmatch("[0-9a-f]{64}", item.sha256))
            require(not item.isolated or item.readable and item.role in
                    {"ace_weight", "ace_config", "ace_tensor", "ace_tokenizer"})
            entries[item.name] = item
            seen.add(item.key.casefold())
        aliases = data["aliases"]
        require(len(aliases) == 2 and set(aliases[0].values()) == set(aliases[1].values())
                and not set(aliases[0]).intersection(aliases[1]))
        for group in aliases:
            require(len(group) == len(set(group.values())) and
                    all(entries[v].role == "sound_effect" for v in group.values()))
        self.aliases = tuple(MappingProxyType(g) for g in aliases)
        self.entries = MappingProxyType(entries)
        self.verify()

    def verify(self):
        require(self.root.is_absolute() and self.root != Path(self.root.anchor)
                and fingerprint(identify(self.root.anchor)) == self.volume, "volume")
        for p in self.root.parents:
            plain(p, True)
        require(identity(self.root, True) == self.folder, "ownership")

    @contextmanager
    def resolve(self, name, role, revision, snapshot, *, purpose="read"):
        item = self.entries.get(name)
        require(item and item.role == role and item.version == revision and self.digest == snapshot)
        require(purpose == "audit" or purpose == "read" and item.readable
                or purpose == "music" and item.isolated, "denied")
        self.verify()
        path = self.root / item.key
        with ExitStack() as pins:
            for p in reversed(path.parents):
                if p == Path(path.anchor):
                    continue
                plain(p, True)
                pins.enter_context(read_pin(p, True))
            pins.enter_context(read_pin(path, False))
            require(identity(path) == item.identity and path.stat().st_size == item.size)
            with path.open("rb") as source:
                require(hashlib.file_digest(source, "sha256").hexdigest() == item.sha256, "checksum")
            self.verify()
            yield path
            require(identity(path) == item.identity)
            self.verify()
