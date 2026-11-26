"""班末抽检台账：批次幂等、结论不可变、重开不重复占复核位。"""
from __future__ import annotations

from threading import Lock


class ShiftInspectionLedger:
    """进程内结论台账。

    - 同一抽检批次重跑：直接回传已出具结论，不重复出结论。
    - 已出具结论不因晚到的结案记录重写：再次出具只可能产生新批次。
    - 已被任一批次重开的单据，后续批次只能追记，不能再次重开（重开不回占复核位）。
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._conclusions: dict[str, dict] = {}
        self._reopened: set[tuple[str, str]] = set()

    def issue(self, conclusion: dict) -> dict:
        batch_id = conclusion['batch_id']
        with self._lock:
            existing = self._conclusions.get(batch_id)
            if existing is not None:
                # 同批重跑不重复出结论，原样回传，且不改变既有重开占用。
                return existing
            stored = self._freeze(conclusion)
            self._conclusions[batch_id] = stored
            for action in stored['case_actions']:
                if action['disposition'] == 'REOPEN_CASE':
                    self._reopened.add((action['shop'], action['rma']))
            return stored

    def _freeze(self, conclusion: dict) -> dict:
        suppressed = []
        case_actions = []
        for action in conclusion['case_actions']:
            key = (action['shop'], action['rma'])
            if action['disposition'] == 'REOPEN_CASE' and key in self._reopened:
                # 该单已在更早批次重开并占用过重开通道，本次只追记，不重复占复核位。
                suppressed.append({**action, 'disposition': 'FOLLOWUP_ONLY',
                                   'reason': 'REOPEN_ALREADY_ISSUED'})
                continue
            case_actions.append(dict(action))
        if suppressed:
            case_actions.extend(suppressed)
            case_actions.sort(key=lambda item: (item['shop'], item['rma']))
        reopen = [action for action in case_actions if action['disposition'] == 'REOPEN_CASE']
        followup = [action for action in case_actions if action['disposition'] == 'FOLLOWUP_ONLY']
        return {
            **conclusion,
            'case_actions': case_actions,
            'reopen_count': len(reopen),
            'followup_count': len(followup),
            'reopened_cents': sum(action['amount_cents'] for action in reopen),
            'suppressed_reopen_count': len(suppressed),
            'desk_slots_consumed': 0,
            'immutable': True,
        }

    def get(self, batch_id: str) -> dict | None:
        with self._lock:
            stored = self._conclusions.get(batch_id)
            return dict(stored) if stored is not None else None

    @property
    def issued_batches(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._conclusions))

    def is_reopened(self, shop: str, rma: str) -> bool:
        with self._lock:
            return (shop, rma) in self._reopened
