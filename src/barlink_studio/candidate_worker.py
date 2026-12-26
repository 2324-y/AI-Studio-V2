"""Render-process adapter. Only accepts the capability issued by its supervisor."""
import hashlib
import subprocess
from uuid import UUID

from .candidate_qc import frames
from .volume import file_id, plain, read_pin, require


def encode(ff, stream, video_sha, root, directory_id, key, mix, samples, ceiling, current, *, opened=None, closed=None):
    frames(samples)
    require(type(key) is UUID and len(mix) == samples*2 and current())
    with read_pin(root, True), read_pin(stream, False):
        require(file_id(plain(root, True)) == directory_id)
        plain(stream)
        with stream.open("rb") as src:
            require(hashlib.file_digest(src, "sha256").hexdigest() == video_sha)
        path = root / key.hex
        # Exclusive creation, keep the NTFS non-delete-sharing descriptor open.
        # The muxer needs a seekable file for the MP4 index. Only our new empty file can be reopened.
        with path.open("xb") as handle:
            entity = file_id(plain(path))
            require(current() and path.stat().st_size == 0)
            if opened is not None:
                opened(key,entity)
            result = subprocess.run([ff, "-nostdin", "-xerror", "-v", "error", "-y", "-i", stream,
                "-f", "s16le", "-ar", "48000", "-ac", "1", "-i", "pipe:0",
                "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
                "-b:a", "160k", "-ar", "48000", "-movie_timescale", "48000",
                "-video_track_timescale", "90000", "-map_metadata", "-1",
                "-metadata", "comment="+key.hex, "-movflags", "+faststart",
                "-fs", str(ceiling), "-f", "mp4", path], input=mix, capture_output=True,
                timeout=35, creationflags=subprocess.CREATE_NO_WINDOW)
            require(not result.returncode and not result.stderr and current(), "mux")
            require(entity == file_id(plain(path)) and 0 < path.stat().st_size <= ceiling)
        with read_pin(path, False), path.open("rb") as final:
            require(entity == file_id(plain(path)))
            result=dict(id=entity, size=path.stat().st_size, sha=hashlib.file_digest(final, "sha256").hexdigest())
            if closed is not None:
                closed(key,result)
            return result
