"""Local Core probes and pair reviews. No listener or dispatch."""

from collections.abc import Mapping
from dataclasses import dataclass

from .business import review_pair
from .contracts import (
    DatabaseStatus, Health, Judgment, MediaStatus, PairReview, VisualEvidence,
    VisualRequest, WorkerRole,
)
from .infrastructure import DatabaseConfig, Incompatible, inspect_media
from .storage_db import database_state


@dataclass(frozen=True, slots=True)
class Preflight:
    declared_roles: tuple[WorkerRole, ...]
    media: MediaStatus


def preflight(settings: Mapping[str, str]) -> Preflight:
    """Report the declared topology, never the health of a live service."""
    return Preflight(tuple(WorkerRole), inspect_media(settings))


def check_pair(expected: VisualRequest, submitted: VisualRequest,
               authorized: frozenset[tuple[str, str]], evidence_id: str,
               records: Mapping[str, VisualEvidence]) -> PairReview:
    """Core owns expected, authorized and records. Callers may submit only a request and ID."""
    if type(submitted) is not VisualRequest or type(expected) is not VisualRequest:
        return PairReview(Judgment.UNKNOWN, "invalid_request")
    a, b = expected.context, submitted.context
    if (a.account, a.batch) != (b.account, b.batch):
        return PairReview(Judgment.UNKNOWN, "wrong_owner")
    if (a.task, a.output, a.attempt, a.execution) != (b.task, b.output, b.attempt, b.execution):
        return PairReview(Judgment.UNKNOWN, "stale_execution")
    if expected != submitted:
        return PairReview(Judgment.UNKNOWN, "scope_changed")
    if any((s.asset, s.version) not in authorized for s in (expected.left, expected.right)):
        return PairReview(Judgment.UNKNOWN, "not_authorized")
    record = records.get(evidence_id) if type(evidence_id) is str else None
    if type(record) is not VisualEvidence or record.evidence_id != evidence_id:
        record = None
    return review_pair(expected, record)


def probe(settings: dict, connect, *, migrate: bool = False) -> tuple[Health, str]:
    """Check base capability only. Queue readiness requires separate reconciliation."""
    if type(settings) is not dict or set(settings) - {"database", "media_volume_id"}:
        return Health(DatabaseStatus.INVALID), "invalid_config"
    media_id = settings.get("media_volume_id", "")
    if type(media_id) is not str or (media_id and not media_id.isalnum()):
        return Health(DatabaseStatus.INVALID), "invalid_config"
    media = inspect_media(settings)
    if "database" not in settings:
        return Health(DatabaseStatus.MISSING, media=media), "missing_database"
    try:
        config = DatabaseConfig(**settings["database"])
    except (ValueError, TypeError):
        return Health(DatabaseStatus.INVALID, media=media), "invalid_config"
    try:
        state = database_state(config, connect, migrate=migrate)
    except Incompatible as exc:
        return Health(DatabaseStatus.INCOMPATIBLE, media=media), str(exc)
    except ImportError:
        return Health(DatabaseStatus.NO_DRIVER, media=media), "driver_unavailable"
    except ConnectionError:
        return Health(DatabaseStatus.UNAVAILABLE, media=media), "database_unavailable"
    except Exception as exc:
        # Driver and server diagnostics may contain secrets or untrusted user data.
        state_code = getattr(exc, "sqlstate", None)
        if state_code not in ("42704", "42501", "42P01", "23514", "55P03", "57014"):
            state_code = None
        code = "migration_failed" if migrate else "database_check_failed"
        return Health(DatabaseStatus.ERROR, media=media, sqlstate=state_code), code
    return Health(DatabaseStatus.VERIFIED, state, media), "ok"
