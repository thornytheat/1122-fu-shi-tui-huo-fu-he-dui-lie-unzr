import pytest

from returnscope.return_replay import run_shift_inspection
from returnscope.return_replay.contracts import parse
from returnscope.return_replay.shift_inspection import ShiftInspectionLedger
from returnscope.return_replay.shift_inspection.algorithm import assess_group, build_conclusion
from returnscope.return_replay.shift_inspection.contracts import InspectionPolicy


def receipt(name='R1', shop='SX', **changes):
    base = dict(rma=name, shop=shop, score=.7, amount=3250, mismatch=True,
                reviewed=True, arrival=38, closed=42)
    return base | changes


def parsed(rows):
    return [parse(row) for row in rows]


def concentrated_rows(shop='SX', refunded=()):
    rows = []
    for index, name in enumerate(('A1', 'A2', 'A3', 'A4')):
        rows.append(receipt(name, shop=shop, mismatch=index < 2,
                            refunded=name in refunded))
    return rows


def test_sampling_pool_only_uses_reviewed_and_closed_records():
    rows = [
        receipt('R1'),
        receipt('R2', reviewed=False),
        receipt('R3', closed=61),
    ]
    conclusion = build_conclusion(parsed(rows), as_of=60)
    assert conclusion['sample_size'] == 1
    assert conclusion['exclusions'] == {'PENDING_INSPECTION': 1,
                                        'CLOSED_OUTSIDE_REPLAY_WINDOW': 1}


def test_conflicting_duplicate_versions_are_quarantined_before_sampling():
    rows = [receipt('R1'), receipt('R1', amount=9999), receipt('R2', mismatch=False)]
    conclusion = build_conclusion(parsed(rows), as_of=60)
    assert conclusion['sample_size'] == 1
    assert conclusion['exclusions'] == {'OUTCOME_DISAGREEMENT': 1}


def test_small_sample_with_mismatches_cannot_condemn_the_whole_group():
    rows = [receipt('R1'), receipt('R2'), receipt('R3', mismatch=False)]
    conclusion = build_conclusion(parsed(rows), as_of=60)
    finding = conclusion['group_findings'][0]
    assert finding['verdict'] == 'INSUFFICIENT_SAMPLE'
    assert conclusion['reopen_count'] == 0
    assert {action['reason'] for action in conclusion['case_actions']} == {'SMALL_SAMPLE_NO_GROUP_VERDICT'}


def test_concentrated_misjudgment_reopens_only_unrefunded_cases():
    rows = concentrated_rows(refunded={'A1'})
    conclusion = build_conclusion(parsed(rows), as_of=60)
    finding = conclusion['group_findings'][0]
    assert finding['verdict'] == 'CONCENTRATED_MISJUDGMENT'
    by_rma = {action['rma']: action for action in conclusion['case_actions']}
    assert by_rma['A1']['disposition'] == 'FOLLOWUP_ONLY'
    assert by_rma['A1']['reason'] == 'ALREADY_REFUNDED_NO_REPAYMENT'
    assert by_rma['A2']['disposition'] == 'REOPEN_CASE'
    assert by_rma['A2']['desk_slot'] is None
    # 已退款单不再产生任何资金动作，重开金额只含未退款单。
    assert conclusion['reopened_cents'] == 3250
    assert conclusion['desk_slots_consumed'] == 0


def test_normal_group_keeps_isolated_mismatch_as_followup_without_reopen():
    rows = [receipt(f'R{i}', mismatch=(i == 1)) for i in range(1, 6)]
    conclusion = build_conclusion(parsed(rows), as_of=60)
    assert conclusion['group_findings'][0]['verdict'] == 'NORMAL'
    assert conclusion['reopen_count'] == 0
    assert conclusion['followup_count'] == 1
    assert conclusion['case_actions'][0]['reason'] == 'ISOLATED_MISMATCH_FOLLOWUP'


def test_assessment_thresholds_guard_against_few_case_judgements():
    policy = InspectionPolicy()
    assert assess_group(3, 2, policy) == 'INSUFFICIENT_SAMPLE'
    assert assess_group(4, 2, policy) == 'CONCENTRATED_MISJUDGMENT'
    assert assess_group(4, 1, policy) == 'NORMAL'
    assert assess_group(10, 4, policy) == 'NORMAL'


def test_ledger_makes_same_batch_rerun_idempotent():
    ledger = ShiftInspectionLedger()
    first = run_shift_inspection(concentrated_rows(), ledger, as_of=60, batch_id='night-1')
    second = run_shift_inspection(concentrated_rows(), ledger, as_of=60, batch_id='night-1')
    assert first == second
    assert ledger.issued_batches == ('night-1',)


def test_issued_conclusion_is_not_rewritten_by_late_closed_records():
    ledger = ShiftInspectionLedger()
    base = concentrated_rows()
    first = run_shift_inspection(base, ledger, as_of=60, batch_id='night-1')
    with_late = base + [receipt('LATE', closed=60, amount=8888)]
    rerun = run_shift_inspection(with_late, ledger, as_of=60, batch_id='night-1')
    assert rerun == first
    assert rerun['sample_size'] == 4
    assert ledger.get('night-1')['immutable'] is True


def test_reopened_case_does_not_consume_a_desk_slot_or_reopen_twice():
    ledger = ShiftInspectionLedger()
    run_shift_inspection(concentrated_rows(), ledger, as_of=60, batch_id='night-1')
    next_batch = run_shift_inspection(concentrated_rows(), ledger, as_of=90, batch_id='night-2')
    assert next_batch['desk_slots_consumed'] == 0
    assert next_batch['reopen_count'] == 0
    assert next_batch['suppressed_reopen_count'] == 2
    assert all(action['disposition'] == 'FOLLOWUP_ONLY' for action in next_batch['case_actions'])
    assert ledger.is_reopened('SX', 'A1')
    assert ledger.is_reopened('SX', 'A2')


def test_invalid_policy_and_as_of_are_rejected():
    for bad_policy in (
        InspectionPolicy(min_group_sample=0),
        InspectionPolicy(min_mismatches=0),
        InspectionPolicy(concentration_rate=0),
        InspectionPolicy(concentration_rate=1.2),
    ):
        with pytest.raises(ValueError, match='INVALID_INSPECTION_POLICY'):
            build_conclusion(parsed(concentrated_rows()), as_of=60, policy=bad_policy)
    with pytest.raises(ValueError, match='INVALID_AS_OF'):
        build_conclusion([], as_of=-1)
    with pytest.raises(ValueError, match='INVALID_BATCH_ID'):
        build_conclusion([], as_of=60, batch_id=' ')


def test_invalid_rows_are_isolated_with_line_numbers():
    result = run_shift_inspection([receipt(), {'rma': 'BAD'}], ShiftInspectionLedger(),
                                  as_of=60, batch_id='night-1')
    assert result['sample_size'] == 1
    assert result['rejected_count'] == 1
    assert result['errors'][0]['line'] == 2
    assert result['errors'][0]['code'] == 'EXPECTED_NONEMPTY_TEXT'


def test_refunded_flag_defaults_to_false_for_legacy_rows():
    legacy = parse(receipt())
    assert legacy.refunded is False
    flagged = parse(receipt(refunded=True))
    assert flagged.refunded is True
    with pytest.raises(Exception):
        parse(receipt(refunded='yes'))


def test_default_batch_id_is_deterministic_per_period():
    first = build_conclusion(parsed(concentrated_rows()), as_of=140)
    second = build_conclusion(parsed(concentrated_rows()), as_of=140)
    assert first['batch_id'] == second['batch_id'] == 'shift-140'
    assert first['period_id'] == 'shift-140'
