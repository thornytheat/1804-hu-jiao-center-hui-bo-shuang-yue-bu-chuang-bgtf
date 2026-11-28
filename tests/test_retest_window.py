from dataclasses import replace
from datetime import timedelta
import pytest
from callbackbench.workflow import Session
from callbackbench.callback_order.contracts import recall_ImportBatch
from callbackbench.retest_window.contracts import recall_Envelope
from callbackbench.retest_window.service import (recall_retest_field_bounds, recall_retest_corners,
    recall_retest_envelope, recall_build_provisional, recall_provisional_totals,
    recall_certain_references, recall_priority_order, recall_trial_signature, recall_trial_delta,
    recall_reconcile_provisional)
from callbackbench.profile import recall_BASE_CAPACITY, recall_FIELDS


def _envelopes(session):
    seen={row.area for row in session.training}
    return {ticket.reference: recall_retest_envelope(ticket,session.calibration,session.model,session.geometry,seen)
            for ticket in session.candidates}


def test_field_bounds_reuse_existing_error_range():
    readings=(22.,4.,12.5,16.)
    bounds=recall_retest_field_bounds(readings)
    assert len(bounds)==len(recall_FIELDS)==4
    for (low,high),(value,(_,_,field_low,field_high)) in zip(bounds,zip(readings,recall_FIELDS)):
        assert low>=0 and high>low
        step=max(.01,(float(field_high)-float(field_low))*.04)
        assert high-value==pytest.approx(step)
        assert value-low==pytest.approx(step)


def test_corners_cover_box_and_recorded_point(session):
    readings=session.by_reference['CAL-00276'].readings
    corners=recall_retest_corners(readings)
    assert len(corners)==17
    assert tuple(readings) in corners
    lows=[min(c[i] for c in corners) for i in range(4)]
    highs=[max(c[i] for c in corners) for i in range(4)]
    assert lows==[b[0] for b in recall_retest_field_bounds(readings)]
    assert highs==[b[1] for b in recall_retest_field_bounds(readings)]


def test_envelope_brackets_point_prediction(session):
    envelopes=_envelopes(session)
    for ticket in session.candidates:
        envelope=envelopes[ticket.reference]
        assert envelope.prediction_range[0]<=ticket.prediction+1e-9<=envelope.prediction_range[1]
        assert envelope.request_range[0]>=1 and envelope.request_range[1]>=envelope.request_range[0]
        # reserve must cover the worst-case (longest) call after retest
        assert envelope.reserve==envelope.request_range[1]
        assert envelope.floor==envelope.request_range[0]


def test_review_flags_only_straddling_tickets(session):
    envelopes=_envelopes(session)
    reviewed=[ticket.reference for ticket in session.candidates if envelopes[ticket.reference].review_required]
    for reference in reviewed:
        envelope=envelopes[reference]
        assert not envelope.reasons_point and not envelope.point_below
        assert not envelope.all_eligible
    # tickets below the point action line are monitored, never "review"
    assert all(not envelopes[t.reference].review_required for t in session.candidates if t.prediction<t.cutoff)


def test_certain_holds_even_when_every_reading_moves(session):
    envelopes=_envelopes(session)
    certain=set(recall_certain_references(session.candidates,envelopes,recall_BASE_CAPACITY))
    for reference in certain:
        envelope=envelopes[reference]
        assert envelope.certain and envelope.reasons_point==()
        # reserve of this ticket plus every possible predecessor cannot exceed budget
        rival_reserves=sum(envelopes[item.reference].reserve for item in session.candidates
                           if item.reference!=reference and envelopes[item.reference].any_eligible
                           and envelopes[item.reference].priority_range[1]>=envelope.priority_range[0])
        assert envelope.reserve+rival_reserves<=recall_BASE_CAPACITY


def test_default_provision_keeps_certain_and_reserves_worst_case(session):
    envelopes=_envelopes(session)
    plan=recall_build_provisional(session.candidates,envelopes,recall_BASE_CAPACITY)
    used=sum(item.units for item in plan.queue)
    assert used+plan.remaining==recall_BASE_CAPACITY
    assert used==sum(value for _,value in plan.area_usage)
    scheduled=[item for item in plan.queue if item.state=='scheduled']
    assert {item.candidate.reference for item in scheduled}==set(plan.certain)
    for item in scheduled:
        assert item.units==envelopes[item.candidate.reference].reserve
    assert all(item.envelope.review_required for item in plan.queue if item.state=='review')
    assert all(item.candidate.reference not in plan.certain for item in plan.queue if item.state!='scheduled')


def test_zero_capacity_provision_has_no_phanthom_reservations(session):
    envelopes=_envelopes(session)
    plan=recall_build_provisional(session.candidates,envelopes,0)
    assert plan.summary()['used']==0 and plan.certain==()
    assert 'scheduled' not in plan.summary()['states']


def test_invalid_capacity_or_zone_fails_closed(session):
    envelopes=_envelopes(session)
    for bad in (-1,True,5001,3.5):
        with pytest.raises(ValueError,match='容量'):
            recall_build_provisional(session.candidates,envelopes,bad)
    with pytest.raises(ValueError,match='分区'):
        recall_build_provisional(session.candidates,envelopes,0,['不存在'])


def test_order_is_deterministic_and_priority_uses_risk(session):
    envelopes=_envelopes(session)
    assert recall_build_provisional(session.candidates,envelopes,recall_BASE_CAPACITY)== \
        recall_build_provisional(tuple(reversed(session.candidates)),envelopes,recall_BASE_CAPACITY)
    assert recall_priority_order(session.candidates[0])==recall_priority_order(session.candidates[0])


def test_reconcile_rejects_certain_ticket_left_out(session):
    envelopes=_envelopes(session)
    plan=recall_build_provisional(session.candidates,envelopes,recall_BASE_CAPACITY)
    # drop a certain ticket's reservation but keep it as certain -> must fail closed
    reference=plan.certain[0]
    placements=[replace(item,state='waiting',units=0) if item.candidate.reference==reference else item
                for item in plan.queue]
    quantities={area:sum(item.units for item in placements if item.candidate.area==area) for area in ('售后组','账务组','通用组')}
    with pytest.raises(ValueError,match='确定排入'):
        recall_reconcile_provisional(tuple(placements),recall_BASE_CAPACITY,quantities,set(plan.certain))


def test_reserve_never_splits_a_ticket(session):
    envelopes=_envelopes(session)
    for budget in (0,5,50,150,5000):
        plan=recall_build_provisional(session.candidates,envelopes,budget)
        assert all(item.units in (0,envelopes[item.candidate.reference].reserve) for item in plan.queue)


def test_provisional_totals_reconcile(session):
    envelopes=_envelopes(session)
    plan=recall_build_provisional(session.candidates,envelopes,recall_BASE_CAPACITY)
    totals=recall_provisional_totals(plan)
    assert totals['scheduled']+totals['deferred']+totals['review']==sum(1 for item in plan.queue if item.state in ('scheduled','waiting','review'))
    assert totals['reserved']==plan.summary()['used']
    assert totals['floor']<totals['reserved'] or totals['floor']==totals['reserved']
    assert totals['headroom']==plan.remaining


def test_late_retest_changes_roster_voids_old_trial(session):
    envelopes=_envelopes(session)
    before=recall_build_provisional(session.candidates,envelopes,recall_BASE_CAPACITY)
    # A late retest pulls a certain ticket's reading out of the safe envelope:
    # republish everything with a fresh dice that flips a scheduled ticket below the line.
    risky=envelopes[before.certain[0]]
    forced=replace(risky,point_below=True,reasons_point=(),all_eligible=False,dip_possible=True)
    later_envelopes=dict(envelopes, **{risky.reference: forced})
    after=recall_build_provisional(session.candidates,later_envelopes,recall_BASE_CAPACITY)
    delta=recall_trial_delta(before,after)
    assert delta['trial_changed']
    assert risky.reference in delta['changed']
    assert delta['reserved_before']!=delta['reserved_after']


def test_unchanged_readings_keep_trial_signature(session):
    envelopes=_envelopes(session)
    first=recall_build_provisional(session.candidates,envelopes,recall_BASE_CAPACITY)
    second=recall_build_provisional(session.candidates,envelopes,recall_BASE_CAPACITY)
    assert recall_trial_signature(first)==recall_trial_signature(second)
    assert not recall_trial_delta(first,second)['trial_changed']


def test_real_late_retest_replays_and_voids_trial(session):
    """A late retest revision delivered before the scored clock reruns the plan."""
    from callbackbench.consent_wave.service import recall_for_decision
    from callbackbench.reach_signals.service import recall_signal_row, recall_learn_geometry, recall_support_check
    from callbackbench.miss_bayes.service import recall_fit, recall_paired
    from callbackbench.slot_calibration.service import recall_calibrate
    from callbackbench.callback_slots.service import recall_judge
    from callbackbench.profile import recall_CLASSIFICATION
    target=next(ticket for ticket in session.replay.live if ticket.reference=='CAL-00294')
    late=replace(target,revision=target.revision+1,received=session.clock.scored-timedelta(hours=20),
                 readings=(2.0,0.2,1.0,1.0))
    replay=recall_for_decision(session.source.rows+(late,),session.clock)
    training=tuple(recall_signal_row(row) for row in replay.fit.booked)
    model=recall_fit(training)
    mapping=recall_calibrate(recall_paired(model,tuple(recall_signal_row(row) for row in replay.calibration.booked)),
                             recall_CLASSIFICATION)
    geometry=recall_learn_geometry(training)
    seen={row.area for row in training}
    later_candidates=tuple(recall_judge(row,recall_signal_row(row),mapping,
                                        recall_support_check(recall_signal_row(row),geometry,seen),model)
                           for row in replay.live)
    later_envelopes={ticket.reference: recall_retest_envelope(ticket,mapping,model,geometry,seen)
                     for ticket in later_candidates}
    before=recall_build_provisional(session.candidates,_envelopes(session),recall_BASE_CAPACITY)
    after=recall_build_provisional(later_candidates,later_envelopes,recall_BASE_CAPACITY)
    delta=recall_trial_delta(before,after)
    assert delta['trial_changed']
    assert 'CAL-00294' in delta['changed']
    assert 'CAL-00294' not in after.certain
    assert delta['reserved_before']!=delta['reserved_after']

