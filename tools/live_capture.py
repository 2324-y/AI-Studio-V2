"""Correlate the held candidate with QC and publish. No grant or DB access."""
from contextlib import contextmanager
import os
import ctypes
import hashlib
from uuid import uuid4

from barlink_studio.volume import file_id, plain, read_pin, require
from live_io import add


@contextmanager
def observe_candidate(path, entity, record, binding):
    """One Windows deny-write/delete handle, including both DB commits.

    This is local evidence. The service still checks the pinned file digest in
    each transaction. An incomplete observation never certifies publication.
    """
    span = uuid4().hex
    ordinal = 0
    with read_pin(path, False) as pin, path.open("rb") as stream:
        # The handle value is process-local. Export a span-scoped tag only.
        identity = hashlib.sha256(f"{span}:{os.getpid()}:{pin}".encode()).hexdigest()
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        def mark(event, **facts):
            nonlocal ordinal
            state = os.fstat(stream.fileno())
            flags = ctypes.c_ulong()
            require(kernel.GetHandleInformation(ctypes.c_void_p(pin), ctypes.byref(flags)), "ownership")
            require(file_id(state) == file_id(plain(path)) == entity["id"]
                    and state.st_nlink == 1 and state.st_size == entity["size"], "ownership")
            ordinal += 1
            add(record, dict(span=span, ordinal=ordinal, event=event,
                             links=state.st_nlink, pin_tag=identity, observed_id=file_id(state),
                             observed_bytes=state.st_size, **facts))

        mark("hold", binding=binding, candidate_sha=entity["sha"], access="read", share="read")
        try:
            yield mark
        except BaseException as exc:
            mark("interrupted", reason=type(exc).__name__)
            raise
        else:
            mark("end")
