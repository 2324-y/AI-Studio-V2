"""The ownership boundary for a single submission."""

from dataclasses import dataclass

from .contracts import Execution, Judgment, Origin, PairReview, VisualEvidence, VisualRequest


@dataclass(frozen=True, slots=True)
class BatchScope:
    owner_user_id: str
    batch_id: str

    def __post_init__(self) -> None:
        for value in (self.owner_user_id, self.batch_id):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Both owner_user_id and batch_id are required")


def review_pair(request: VisualRequest, evidence: VisualEvidence | None) -> PairReview:
    """Compare canonical inputs. A negative decision requires full positive coverage."""
    a, b = request.left, request.right
    if a.source == b.source and a.frames.overlaps(b.frames):
        return PairReview(Judgment.MATCH, "source_overlap")
    if evidence is None:
        return PairReview(Judgment.UNKNOWN, "missing_evidence")
    if evidence.request != request:
        return PairReview(Judgment.UNKNOWN, "scope_changed")
    if evidence.origin is not Origin.OBSERVATION:
        return PairReview(Judgment.UNKNOWN, "non_production")
    if evidence.status is not Execution.SUCCESS:
        return PairReview(Judgment.UNKNOWN, evidence.status.value)
    if evidence.judgment is Judgment.MATCH:
        return PairReview(Judgment.MATCH, "visual_conflict")
    if evidence.judgment is Judgment.UNKNOWN:
        return PairReview(Judgment.UNKNOWN, "inconclusive")
    if evidence.matches is not None:
        return PairReview(Judgment.UNKNOWN, "contradictory")
    if evidence.checked != request.ranges:
        return PairReview(Judgment.UNKNOWN, "unchecked_range")
    if evidence.excluded != request.ranges or not evidence.basis:
        return PairReview(Judgment.UNKNOWN, "unproven_exclusion")
    return PairReview(Judgment.DISTINCT, "pair_checked")
