"""班末抽检服务：逐行隔离字段错误，并委托台账保证幂等与结论不可变。"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from typing import Any

from ..contracts import InvalidRow, RefundEvidence, parse
from .algorithm import build_conclusion
from .contracts import InspectionPolicy


@dataclass(frozen=True, slots=True)
class InspectionRejection:
    line: int
    field: str
    code: str


def validate(rows: Iterable[Mapping[str, Any]]) -> tuple[list[RefundEvidence], list[InspectionRejection]]:
    accepted = []
    rejected = []
    for line, raw in enumerate(rows, 1):
        try:
            accepted.append(parse(raw))
        except InvalidRow as issue:
            rejected.append(InspectionRejection(line, issue.field, issue.code))
    return accepted, rejected


def run_shift_inspection(rows, ledger, *, as_of, batch_id=None, period_id=None, policy=None):
    """对原始台账行执行班末抽检，结论写入并锁定在台账中。"""
    accepted, rejected = validate(rows)
    conclusion = build_conclusion(
        accepted, as_of=as_of, batch_id=batch_id, period_id=period_id,
        policy=policy or InspectionPolicy(),
    )
    stored = ledger.issue(conclusion)
    return {
        **stored,
        'rejected_count': len(rejected),
        'errors': [asdict(error) for error in rejected],
    }
