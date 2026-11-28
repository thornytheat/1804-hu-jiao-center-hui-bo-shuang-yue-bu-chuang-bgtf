from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class recall_Envelope:
    """A ticket's dialing window while its retest reading is still pending.

    Bounds reuse the existing per-field perturbation span, so a pending retest
    reading is assumed to land inside the same error range the model already
    reports for measurement uncertainty. ``reserve`` is the worst-case
    (longest-call) minutes; ``floor`` is the shortest the call can get.
    """

    reference: str
    area: str
    point_prediction: float
    point_cutoff: float
    point_request: int
    point_priority: float
    point_deadline: int
    prediction_range: tuple[float, float]
    cutoff_range: tuple[float, float]
    request_range: tuple[int, int]
    priority_range: tuple[float, float]
    reasons_point: tuple[str, ...]
    reasons_possible: tuple[str, ...]
    point_below: bool
    dip_possible: bool
    eligibility_flip: bool
    all_eligible: bool
    any_eligible: bool
    reserve: int
    floor: int
    source_revision: int
    variants: int

    @property
    def point_clear(self):
        return not self.reasons_point and not self.point_below

    @property
    def review_required(self):
        """Clears the action line today, but a pending retest could not."""
        return self.point_clear and not self.all_eligible

    @property
    def certain(self):
        """Stable eligibility: every possible retest clears the action line."""
        return self.point_clear and self.all_eligible

    def public(self):
        return {'reference': self.reference, 'area': self.area,
                'point_prediction': round(float(self.point_prediction), 6),
                'point_cutoff': round(float(self.point_cutoff), 6),
                'point_request': int(self.point_request),
                'point_priority': round(float(self.point_priority), 8),
                'point_deadline': int(self.point_deadline),
                'prediction_range': [float(self.prediction_range[0]), float(self.prediction_range[1])],
                'cutoff_range': [float(self.cutoff_range[0]), float(self.cutoff_range[1])],
                'request_range': [int(self.request_range[0]), int(self.request_range[1])],
                'priority_range': [float(self.priority_range[0]), float(self.priority_range[1])],
                'reasons_at_point': list(self.reasons_point),
                'reasons_possible': list(self.reasons_possible),
                'point_below': bool(self.point_below), 'dip_possible': bool(self.dip_possible),
                'eligibility_flip': bool(self.eligibility_flip),
                'all_eligible': bool(self.all_eligible), 'any_eligible': bool(self.any_eligible),
                'review_required': bool(self.review_required),
                'reserve': int(self.reserve), 'floor': int(self.floor),
                'source_revision': int(self.source_revision), 'variants': int(self.variants)}


@dataclass(frozen=True, slots=True)
class recall_RetestPlacement:
    candidate: object
    envelope: recall_Envelope
    state: str
    units: int
    position: int | None
    resolution: tuple[str, ...]

    @property
    def reserve(self):
        return self.envelope.reserve

    def public(self):
        return {**self.candidate.public(), 'state': self.state, 'units': self.units,
                'position': self.position, 'resolution': self.resolution,
                'reserve': int(self.envelope.reserve), 'floor': int(self.envelope.floor),
                'prediction_range': [float(self.envelope.prediction_range[0]), float(self.envelope.prediction_range[1])],
                'cutoff_range': [float(self.envelope.cutoff_range[0]), float(self.envelope.cutoff_range[1])],
                'request_range': [int(self.envelope.request_range[0]), int(self.envelope.request_range[1])],
                'review_required': bool(self.envelope.review_required)}


@dataclass(frozen=True, slots=True)
class recall_RetestPlan:
    budget: int
    remaining: int
    queue: tuple[recall_RetestPlacement, ...]
    area_usage: tuple[tuple[str, int], ...]
    certain: tuple[str, ...]

    def summary(self):
        recall_totals = {}
        for recall_item in self.queue:
            recall_totals[recall_item.state] = recall_totals.get(recall_item.state, 0) + 1
        return {'capacity': self.budget, 'used': self.budget-self.remaining, 'remaining': self.remaining,
                'states': recall_totals, 'by_area': dict(self.area_usage), 'total': len(self.queue),
                'certain': list(self.certain), 'mode': 'provisional'}
