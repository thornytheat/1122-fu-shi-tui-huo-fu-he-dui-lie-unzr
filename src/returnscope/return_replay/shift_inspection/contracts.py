"""班末抽检的策略与处置结构。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class InspectionPolicy:
    # 同一商品组至少要有多少已复核且已结案样本，才允许下达集中错判结论。
    min_group_sample: int = 4
    # 样本充足时，错判率达到该阈值才判定为集中错判。
    concentration_rate: float = 0.5
    # 至少命中的错判单数，避免低基数下的偶然波动。
    min_mismatches: int = 2

    def validate(self) -> None:
        if type(self.min_group_sample) is not int or self.min_group_sample < 1:
            raise ValueError('INVALID_INSPECTION_POLICY')
        if type(self.min_mismatches) is not int or self.min_mismatches < 1:
            raise ValueError('INVALID_INSPECTION_POLICY')
        if not 0 < self.concentration_rate <= 1:
            raise ValueError('INVALID_INSPECTION_POLICY')


@dataclass(frozen=True, slots=True)
class CaseAction:
    """抽检对单条结案记录给出的处置，只描述意图，不直接触发支付。"""

    rma: str
    shop: str
    amount_cents: int
    mismatch: bool
    refunded: bool
    disposition: str
    reason: str
    # 重开不回占复核位，因此没有 desk_slot；该字段恒为 None 以显式表达。
    desk_slot: None = None
