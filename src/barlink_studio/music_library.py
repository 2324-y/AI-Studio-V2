"""Core only. One immutable decision per voice, authorization and intent in a batch."""
from threading import Lock

from .cut_contract import fingerprint, number, pack, require, shape, token, unpack
from .mix_contract import source_key, track_entry
from .music_bridge import intention


class Library:
    def __init__(self, catalogue, manifest, expected):
        data = unpack(manifest)
        shape(data, "revision library tracks")
        require(data["revision"] == 1 and data["library"] == catalogue.digest
                and fingerprint(data) == expected, "snapshot")
        self.catalogue = catalogue
        self.digest = expected
        self._tracks = {}
        for track in data["tracks"]:
            shape(track, "id version sha256 purpose style energy start end scope qc approved")
            name = token(track["id"])
            require(name not in self._tracks and track["purpose"] == "opening_music")
            number(track["start"], 0, 0)
            number(track["end"], 1, 192000)
            for key in ("version", "style", "scope", "energy"):
                token(track[key])
            track_entry(catalogue, track)
            self._tracks[name] = pack(track)
        self._cache = {}
        self._lock = Lock()

    @property
    def decisions(self):
        return len(self._cache)

    def select(self, scope, style, *, required=False, access="local", approved=None):
        """Legacy explicit requests are never reinterpreted as a library search."""
        if style in ("existing", "mystery", "showcase"):
            legacy = intention(style, approved=approved)
            require(not legacy["generate"], "generation_deferred")
            return legacy
        require(approved is None and access == "local" and type(required) is bool)
        token(style)
        if style == "none":
            require(not required and not intention("none")["generate"])
        key = dict(voice=source_key(scope), authorization=self.digest, access=access,
                   style=style, required=required)
        cache_id = fingerprint(key)
        with self._lock:
            if cache_id not in self._cache:
                n = scope["voice"]["samples"]
                target = min(n, 192000)
                choices = [unpack(v) for v in self._tracks.values()]
                eligible = [t for t in choices if t["scope"] == access and t["style"] == style
                            and t["approved"] is True and t["qc"] == "pass" and t["end"] >= target]
                if style == "none":
                    reason = "not_requested"
                elif n < 19200:
                    reason = "too_short"
                elif not eligible:
                    reason = "no_match"
                else:
                    reason = "matched"
                selected = min(eligible, key=lambda t: (t["id"], t["version"])) if reason == "matched" else None
                require(selected or not required, reason)
                self._cache[cache_id] = pack(dict(key=key, reason=reason, track=selected,
                                                  library=self.catalogue.digest, production=False))
            return self._cache[cache_id]
