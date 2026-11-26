"""班末抽检纯函数：只从已复核且已结案的记录推导本期结论。"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict

from ..algorithm import closed_outcomes
from ..contracts import RefundEvidence
from .contracts import CaseAction, InspectionPolicy

CONCENTRATED = 'CONCENTRATED_MISJUDGMENT'
INSUFFICIENT = 'INSUFFICIENT_SAMPLE'
NORMAL = 'NORMAL'

REOPEN_CASE = 'REOPEN_CASE'
FOLLOWUP_ONLY = 'FOLLOWUP_ONLY'

DEFAULT_BATCH_PREFIX = 'shift'


def default_batch_id(as_of: int) -> str:
    return f'{DEFAULT_BATCH_PREFIX}-{as_of}'


def assess_group(sample_size: int, mismatches: int, policy: InspectionPolicy) -> str:
    # 结案样本不足时，仅凭几单错判不能断定整组有问题，避免误伤正常单。
    if sample_size < policy.min_group_sample:
        return INSUFFICIENT
    rate = mismatches / sample_size
    if mismatches >= policy.min_mismatches and rate >= policy.concentration_rate:
        return CONCENTRATED
    return NORMAL


def plan_case_action(row: RefundEvidence, verdict: str) -> CaseAction | None:
    if not row.mismatch:
        return None
    if verdict == CONCENTRATED:
        if row.refunded:
            # 已退款的单只留追记，不能再生成退款指令。
            return CaseAction(row.rma, row.shop, row.amount, True, True, FOLLOWUP_ONLY,
                              'ALREADY_REFUNDED_NO_REPAYMENT')
        # 同组集中错判且尚未退款的单纳入重开，重开走独立通道，不回占复核位。
        return CaseAction(row.rma, row.shop, row.amount, True, False, REOPEN_CASE,
                          'CONCENTRATED_MISJUDGMENT_REOPEN')
    if verdict == INSUFFICIENT:
        reason = 'SMALL_SAMPLE_NO_GROUP_VERDICT'
    else:
        reason = 'ISOLATED_MISMATCH_FOLLOWUP'
    return CaseAction(row.rma, row.shop, row.amount, True, row.refunded, FOLLOWUP_ONLY, reason)


def build_conclusion(records, *, as_of, batch_id=None, period_id=None, policy=None):
    """根据当前可见记录构建抽检结论，不做任何缓存或状态修改。"""
    if type(as_of) is not int or not 0 <= as_of <= 10_000_000:
        raise ValueError('INVALID_AS_OF')
    if batch_id is not None and (not isinstance(batch_id, str) or not batch_id.strip()):
        raise ValueError('INVALID_BATCH_ID')
    policy = policy or InspectionPolicy()
    policy.validate()
    batch_id = batch_id or default_batch_id(as_of)
    period_id = period_id or batch_id

    # 抽检对象只能取自已复核且已结案的记录；冲突版本与窗口外记录继续沿用复盘排除规则。
    eligible, exclusions = closed_outcomes(records, as_of)

    grouped = defaultdict(list)
    for row in eligible:
        grouped[row.shop].append(row)

    findings = []
    actions = []
    for group in sorted(grouped):
        members = grouped[group]
        sample_size = len(members)
        mismatches = sum(row.mismatch for row in members)
        verdict = assess_group(sample_size, mismatches, policy)
        group_actions = []
        for row in sorted(members, key=lambda item: item.rma):
            action = plan_case_action(row, verdict)
            if action is not None:
                group_actions.append(action)
        reopen = [action for action in group_actions if action.disposition == REOPEN_CASE]
        followup = [action for action in group_actions if action.disposition == FOLLOWUP_ONLY]
        findings.append({
            'group': group,
            'sample_size': sample_size,
            'mismatches': mismatches,
            'mismatch_rate': mismatches / sample_size,
            'verdict': verdict,
            'reopen_count': len(reopen),
            'followup_count': len(followup),
        })
        actions.extend(group_actions)

    reopen_actions = [action for action in actions if action.disposition == REOPEN_CASE]
    followup_actions = [action for action in actions if action.disposition == FOLLOWUP_ONLY]
    return {
        'kind': 'shift_inspection',
        'batch_id': batch_id,
        'period_id': period_id,
        'as_of': as_of,
        'policy': {
            'min_group_sample': policy.min_group_sample,
            'concentration_rate': policy.concentration_rate,
            'min_mismatches': policy.min_mismatches,
        },
        'sample_size': len(eligible),
        'group_count': len(findings),
        'group_findings': findings,
        'case_actions': [asdict(action) for action in sorted(actions, key=lambda item: (item.shop, item.rma))],
        'reopen_count': len(reopen_actions),
        'followup_count': len(followup_actions),
        'reopened_cents': sum(action.amount_cents for action in reopen_actions),
        # 重开走独立通道，恒不占用当班复核位。
        'desk_slots_consumed': 0,
        'suppressed_reopen_count': 0,
        'immutable': False,
        'exclusions': exclusions,
    }
