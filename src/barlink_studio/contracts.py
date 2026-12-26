"""Shared vocabulary only. No infrastructure or application imports."""

from dataclasses import dataclass
from enum import StrEnum


class WorkerRole(StrEnum):
    ANALYSIS = "analysis"
    RENDER = "render"
    MUSIC = "music"
    CLEANUP = "cleanup"


class MediaStatus(StrEnum):
    UNCONFIGURED = "unconfigured"
    UNVERIFIED = "unverified"


class RunMode(StrEnum):
    NORMAL = "NORMAL"
    STOP = "STOP"
    MAINTENANCE = "MAINTENANCE"
    DRAINING = "DRAINING"


@dataclass(frozen=True, slots=True)
class RuntimeState:
    mode: RunMode
    revision: int

    def __post_init__(self):
        if type(self.mode) is not RunMode or type(self.revision) is not int or self.revision < 1:
            raise ValueError("invalid persistent state")


class DatabaseStatus(StrEnum):
    MISSING = "missing"
    INVALID = "invalid_config"
    UNAVAILABLE = "connection_failed"
    ERROR = "operation_failed"
    NO_DRIVER = "driver_missing"
    INCOMPATIBLE = "incompatible"
    VERIFIED = "verified"


@dataclass(frozen=True, slots=True)
class Health:
    database: DatabaseStatus
    state: RuntimeState | None = None
    media: MediaStatus = MediaStatus.UNCONFIGURED
    sqlstate: str | None = None

    def __post_init__(self):
        if (type(self.database) is not DatabaseStatus or type(self.media) is not MediaStatus
                or (self.database is DatabaseStatus.VERIFIED) != (type(self.state) is RuntimeState)):
            raise ValueError("inconsistent health")


class Execution(StrEnum):
    SUCCESS = "success"
    NOT_READY = "not_ready"
    TIMEOUT = "timeout"
    FAILED = "failed"


class Judgment(StrEnum):
    MATCH = "MATCH"
    DISTINCT = "DISTINCT"
    UNKNOWN = "UNKNOWN"


class Location(StrEnum):
    ABSENT = "absent"
    PARTIAL = "partial"
    FAILED = "failed"
    EXACT = "exact"


class Origin(StrEnum):
    OBSERVATION = "observation"
    TEST = "test"
    TRUTH = "truth"


def _ids(*values):
    for value in values:
        if (type(value) is not str or not value.isascii() or not 1 <= len(value) <= 128
                or not all(c.isalnum() or c in "_-" for c in value)):
            raise ValueError("expected opaque identifier")


@dataclass(frozen=True, slots=True)
class TaskContext:
    account: str
    batch: str
    output: str
    task: str
    attempt: str
    execution: int
    plan: str
    allowlist: str

    def __post_init__(self):
        _ids(self.account, self.batch, self.output, self.task, self.attempt,
             self.plan, self.allowlist)
        if type(self.execution) is not int or self.execution < 1:
            raise ValueError("execution version")


@dataclass(frozen=True, slots=True)
class Frames:
    """Ordered disjoint half-open intervals of original display frames."""

    spans: tuple[tuple[int, int], ...]

    def __post_init__(self):
        if type(self.spans) is not tuple or not self.spans:
            raise ValueError("empty range")
        previous = 0
        for item in self.spans:
            if type(item) is not tuple or len(item) != 2:
                raise ValueError("expected frame pair")
            start, end = item
            if type(start) is not int or type(end) is not int or not previous <= start < end:
                raise ValueError("invalid display frames")
            previous = end

    def overlaps(self, other: "Frames") -> bool:
        j = 0
        for start, end in self.spans:
            while j < len(other.spans) and other.spans[j][1] <= start:
                j += 1
            if j == len(other.spans):
                return False
            if other.spans[j][0] < end:
                return True
        return False


@dataclass(frozen=True, slots=True)
class Selection:
    asset: str
    version: str
    source: str
    mapping: str
    frames: Frames

    def __post_init__(self):
        _ids(self.asset, self.version, self.source, self.mapping)
        if type(self.frames) is not Frames:
            raise ValueError("missing contribution map")


@dataclass(frozen=True, slots=True)
class Pair:
    left: Frames
    right: Frames

    def __post_init__(self):
        if type(self.left) is not Frames or type(self.right) is not Frames:
            raise ValueError("both sides required")


@dataclass(frozen=True, slots=True)
class VisualRequest:
    context: TaskContext
    left: Selection
    right: Selection
    algorithm: str
    preprocessing: str

    def __post_init__(self):
        _ids(self.algorithm, self.preprocessing)
        if (type(self.context) is not TaskContext or type(self.left) is not Selection
                or type(self.right) is not Selection):
            raise ValueError("invalid request")

    @property
    def ranges(self) -> Pair:
        return Pair(self.left.frames, self.right.frames)


@dataclass(frozen=True, slots=True)
class VisualEvidence:
    request: VisualRequest
    evidence_id: str
    status: Execution
    judgment: Judgment
    reason: str
    origin: Origin
    checked: Pair | None = None
    matches: Pair | None = None
    location: Location = Location.ABSENT
    excluded: Pair | None = None
    basis: str | None = None

    def __post_init__(self):
        _ids(self.evidence_id, self.reason)
        if self.basis is not None:
            _ids(self.basis)
        for value, kind in ((self.request, VisualRequest), (self.status, Execution),
                            (self.judgment, Judgment), (self.origin, Origin),
                            (self.location, Location)):
            if type(value) is not kind:
                raise ValueError("invalid evidence")
        for item in (self.checked, self.matches, self.excluded):
            if item is not None and type(item) is not Pair:
                raise ValueError("invalid coverage")
        if (self.location is Location.ABSENT) != (self.matches is None):
            raise ValueError("inconsistent localization")


@dataclass(frozen=True, slots=True)
class PairReview:
    """Only a pair-level observation. There is no production issuer in DEV-01."""

    judgment: Judgment
    reason: str

    @property
    def publishable(self) -> bool:
        return False

    @property
    def can_trim(self) -> bool:
        return False
