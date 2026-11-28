from collections import Counter
from itertools import product
from math import ceil

from .contracts import recall_Envelope, recall_RetestPlacement, recall_RetestPlan
from ..callback_slots.rules import recall_demand_and_limits
from ..profile import recall_AREA_NAMES, recall_FIELDS
from ..reach_signals.contracts import recall_Signals
from ..reach_signals.derivations import recall_derive
from ..reach_signals.service import recall_support_check

recall_WEAK_CALIBRATION = frozenset({'NO_LABELS', 'SINGLE_CLASS', 'LOW_SUPPORT'})


def recall_retest_field_bounds(readings):
    """Reuse the existing per-field perturbation error range for pending retests."""
    bounds = []
    for value, (_, _, low, high) in zip(readings, recall_FIELDS, strict=True):
        span = float(high)-float(low)
        step = max(.01, span*.04)
        bounds.append((max(0., value-step), value+step))
    return tuple(bounds)


def recall_retest_corners(readings):
    """Every joint reading inside the error box, plus the recorded point."""
    bounds = recall_retest_field_bounds(readings)
    corners = [tuple(corner) for corner in product(*bounds)]
    corners.append(tuple(readings))
    return tuple(corners)


def recall_readings(ticket):
    return tuple(field['raw'] for field in ticket.signals)


def recall_retest_envelope(ticket, mapping, model, geometry, seen_areas):
    """Bound a pending-retest ticket along the existing reading error range.

    ``ticket`` is a ``recall_Candidate`` whose point forecast is already
    calibrated. The envelope rescores the existing model over every corner of
    the reading error box, so no new model is introduced.
    """
    readings = recall_readings(ticket)
    corners = recall_retest_corners(readings)
    predictions = []
    cutoffs = []
    requests = []
    priorities = []
    reasons_possible = set()
    corner_reasons = []
    eligible = []
    point_reasons_sorted = tuple(sorted(ticket.reasons))
    for corner in corners:
        number = recall_derive(corner)
        raw_prediction = model.predict(number)
        prediction = mapping.apply(raw_prediction)
        band = mapping.band(raw_prediction)
        request, _, cutoff, priority, errors = recall_demand_and_limits(corner, prediction, band)
        support = recall_support_check(
            recall_Signals(ticket.reference, ticket.area, number, corner, None, False), geometry, seen_areas)
        reasons = tuple(errors)+support.reasons
        if mapping.status in recall_WEAK_CALIBRATION:
            reasons += ('CALIBRATION_REVIEW',)
        predictions.append(prediction)
        cutoffs.append(cutoff)
        requests.append(request)
        priorities.append(priority)
        reasons_possible.update(reasons)
        corner_reasons.append(tuple(sorted(reasons)))
        eligible.append((not reasons) and prediction >= cutoff)

    dip_possible = any(prediction < cutoff for prediction, cutoff in zip(predictions, cutoffs))
    eligibility_flip = any(reasons != point_reasons_sorted for reasons in corner_reasons)
    all_eligible = all(eligible)
    any_eligible = any(eligible)

    prediction_range = (min(predictions), max(predictions))
    cutoff_range = (min(cutoffs), max(cutoffs))
    request_range = (max(1, ceil(min(requests))), max(1, ceil(max(requests))))
    priority_range = (min(priorities), max(priorities))
    reserve = request_range[1]
    floor = request_range[0]

    return recall_Envelope(
        reference=ticket.reference, area=ticket.area,
        point_prediction=ticket.prediction, point_cutoff=ticket.cutoff,
        point_request=ticket.request, point_priority=ticket.priority, point_deadline=ticket.deadline,
        prediction_range=prediction_range, cutoff_range=cutoff_range,
        request_range=request_range, priority_range=priority_range,
        reasons_point=ticket.reasons, reasons_possible=tuple(sorted(reasons_possible)),
        point_below=ticket.prediction < ticket.cutoff,
        dip_possible=dip_possible, eligibility_flip=eligibility_flip,
        all_eligible=all_eligible, any_eligible=any_eligible,
        reserve=reserve, floor=floor, source_revision=ticket.source_revision, variants=len(corners))


def recall_priority_order(ticket):
    """Deterministic risk order used when an ambiguous batch must be batched."""
    return (bool(ticket.reasons), -ticket.priority, ticket.deadline, ticket.reference)


def recall_possible_predecessors(candidates, envelopes, reference, scope):
    """Tickets that could be ranked ahead of ``reference`` under any retest reading."""
    target = envelopes[reference]
    prefix = []
    for ticket in candidates:
        if ticket.reference == reference or ticket.area in scope:
            continue
        rival = envelopes[ticket.reference]
        if rival.any_eligible and rival.priority_range[1] >= target.priority_range[0]:
            prefix.append(ticket.reference)
    return tuple(prefix)


def recall_certain_references(candidates, envelopes, budget, excluded=()):
    """References guaranteed a slot in this batch for every allowed reading.

    A ticket is certain when its worst-case reserve, together with the worst-case
    reserve of every ticket that could ever outrank it, still fits the budget.
    Certain tickets are taken in deterministic priority order and must also keep
    the cumulative reservation inside the budget, so they never crowd each other
    out when reads land differently.
    """
    scope = set(excluded)
    certain = []
    reserved = 0
    for ticket in sorted(candidates, key=recall_priority_order):
        envelope = envelopes[ticket.reference]
        if not envelope.certain or ticket.area in scope:
            continue
        prefix = recall_possible_predecessors(candidates, envelopes, ticket.reference, scope)
        burden = envelope.reserve + sum(envelopes[reference].reserve for reference in prefix)
        if burden <= budget and reserved+envelope.reserve <= budget:
            certain.append(ticket.reference)
            reserved += envelope.reserve
    return tuple(sorted(certain))


def recall_review_reasons(envelope):
    reasons = []
    if envelope.dip_possible:
        reasons.append('RETEST_BELOW_THRESHOLD')
    if envelope.eligibility_flip:
        reasons.append('RETEST_ELIGIBILITY_FLIP')
    return tuple(reasons) or ('RETEST_UNSTABLE',)


def recall_build_provisional(candidates, envelopes, budget, excluded=()):
    """Assemble the dial-first queue while retest readings are still pending."""
    if not isinstance(budget, int) or isinstance(budget, bool) or not 0 <= budget <= 5000:
        raise ValueError('可用容量须为 0 至 5000 的整数')
    recall_pool = tuple(candidates)
    scope = set(excluded)
    if scope.difference(recall_AREA_NAMES):
        raise ValueError('不可用分区不存在')
    certain = set(recall_certain_references(recall_pool, envelopes, budget, scope))
    remaining = budget
    quantities = Counter()
    placements = []
    sequence = 0
    for ticket in sorted(recall_pool, key=recall_priority_order):
        envelope = envelopes.get(ticket.reference)
        if envelope is None:
            raise ValueError('缺少复测范围')
        if envelope.reasons_point:
            placement = recall_RetestPlacement(ticket, envelope, 'manual', 0, None, envelope.reasons_point)
        elif ticket.area in scope:
            placement = recall_RetestPlacement(ticket, envelope, 'held', 0, None, ('AREA_UNAVAILABLE',))
        elif envelope.point_below:
            placement = recall_RetestPlacement(ticket, envelope, 'monitor', 0, None, ('BELOW_ACTION_THRESHOLD',))
        elif envelope.review_required:
            placement = recall_RetestPlacement(ticket, envelope, 'review', 0, None, recall_review_reasons(envelope))
        elif ticket.reference in certain and envelope.reserve <= remaining:
            sequence += 1
            remaining -= envelope.reserve
            quantities[ticket.area] += envelope.reserve
            placement = recall_RetestPlacement(ticket, envelope, 'scheduled', envelope.reserve, sequence,
                                               ('CAPACITY_RESERVED', 'RETEST_SAFE_BATCH'))
        else:
            placement = recall_RetestPlacement(ticket, envelope, 'waiting', 0, None, ('BATCH_UNCERTAIN',))
        placements.append(placement)
    return recall_reconcile_provisional(placements, budget, quantities, certain)


def recall_reconcile_provisional(placements, budget, quantities, certain):
    booked = sum(item.units for item in placements)
    identifiers = {item.candidate.reference for item in placements}
    if len(identifiers) != len(placements):
        raise ValueError('方案中存在重复单号')
    if booked != sum(quantities.values()) or not 0 <= booked <= budget:
        raise ValueError('方案容量不守恒')
    for item in placements:
        if (item.state == 'scheduled') != (item.units > 0):
            raise ValueError('单据状态与预留量冲突')
        if item.units and item.units != item.envelope.reserve:
            raise ValueError('预留分钟未覆盖复测后可能变长的话务')
    missing = certain.difference(identifiers)
    if missing:
        raise ValueError('确定排入的单据不在方案中')
    for item in placements:
        if item.candidate.reference in certain and item.state != 'scheduled':
            raise ValueError('确定排入的单据被挤出了本批')
    return recall_RetestPlan(budget, budget-booked, tuple(placements),
                             tuple((area, quantities[area]) for area in recall_AREA_NAMES),
                             tuple(sorted(certain)))


def recall_provisional_totals(plan):
    """Batch split plus the headroom the supervisor can keep after reserving."""
    scheduled = [item for item in plan.queue if item.state == 'scheduled']
    deferred = [item for item in plan.queue if item.state == 'waiting']
    review = [item for item in plan.queue if item.state == 'review']
    return {'scheduled': len(scheduled), 'deferred': len(deferred), 'review': len(review),
            'reserved': sum(item.units for item in scheduled),
            'floor': sum(item.envelope.floor for item in scheduled),
            'headroom': plan.remaining}


def recall_trial_signature(plan):
    """Digest of the roster and reserved minutes this trial computes.

    A late retest record that changes either the roster (references/states) or
    the reserved minutes produces a different signature, so the old trial is
    void while retained receipts stay queryable.
    """
    from hashlib import sha256
    from ..contact_log.wire import recall_canonical_json
    rows = [[item.candidate.reference, item.state, item.units] for item in plan.queue]
    return sha256(recall_canonical_json(rows).encode()).hexdigest()


def recall_trial_delta(before, after):
    """Explain what a late retest changed between two trial computations."""
    prior = {item.candidate.reference: item for item in before.queue}
    current = {item.candidate.reference: item for item in after.queue}
    roster = sorted(set(prior).symmetric_difference(current))
    changed = sorted(reference for reference in set(prior).intersection(current)
                     if prior[reference].state != current[reference].state
                     or prior[reference].units != current[reference].units)
    return {'trial_changed': recall_trial_signature(before) != recall_trial_signature(after),
            'roster': roster, 'changed': changed,
            'reserved_before': sum(item.units for item in before.queue),
            'reserved_after': sum(item.units for item in after.queue)}
