"""Private isolated resource reader. Worker receives no Catalogue or paths."""
from .cut_contract import require, sha
from .fixed import Catalogue


def visual_roles():
    return {"F01": "typeface", "F02": "typeface", "E01": "sparkle",
            **{f"I{i:02}": "icon_mask" for i in range(1, 19)},
            **{i: "effect_pcm" for i in ("P046", "P051", "P059")}}


class Artwork:
    """Construct only with a Core-pinned candidate digest, never a Worker-supplied root."""

    def __init__(self, root, snapshot, expected, entitlement):
        require(entitlement == "render.isolated.1", "role")
        self._catalogue = cat = Catalogue(root, snapshot, expected)
        self.digest = expected
        self._keys = {}
        require(len(cat.entries) == len(visual_roles()) and not any(cat.aliases), "snapshot")
        for name, row in cat.entries.items():
            label = row.source
            require(label not in self._keys and row.role == visual_roles().get(label)
                    and row.readable and not row.isolated and not row.production
                    and row.version.startswith("graphics-v2-")
                    and name == "preview." + row.role + "." + row.sha256[:24], "permission")
            require(row.size <= 2**21 and row.key.endswith(
                {"typeface": ".ttf", "icon_mask": ".png", "sparkle": ".png",
                 "effect_pcm": ".pcm"}[row.role]), "format")
            self._keys[label] = name
        require(set(self._keys) == set(visual_roles()), "incomplete")

    def read(self, label, role):
        require(label in self._keys and visual_roles()[label] == role, "denied")
        key = self._keys[label]
        cat = self._catalogue
        row = cat.entries[key]
        with cat.resolve(key, role, row.version, self.digest) as path:
            data = path.read_bytes()
            require(sha(data) == row.sha256, "checksum")
        if role == 'effect_pcm':
            from struct import iter_unpack
            require(len(data) % 2 == 0 and all(-32768 < value < 32767 for (value,) in
                                                iter_unpack('<h', data)), 'full_scale')
        return data
