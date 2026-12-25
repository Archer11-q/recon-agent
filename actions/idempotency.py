"""动作层幂等键与数据模型。

幂等键只取 (diff_id, action_type, amount:.2f, target_ledger) ，不含时间戳：
    - 同一笔差异的同一笔补记/冲正，无论重试多少次、隔多久重试，业务语义完全相同，必须映射到同一个键；
    - 若混入时间戳或随机数，重试就会生成新键，幂等彻底失效。

全额铁律（AGENTS.md）：
    - 内部只存整数分 amount_cents：格式化两位小数时用 Decimal 精确除 100，禁止 float 中间态。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from decimal import Decimal

POST = "post"        # 补记：增加目标账本金额
REVERSE = "reverse"  # 冲正：扣减目标账本金额
VALID_ACTION_TYPES = (POST, REVERSE)


def cents_to_decimal(amount_cents: int) -> Decimal:
    """整数分 → 定长两位小数 Decimal；拒绝非正整数与 bool。"""
    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
        raise ValueError(f"amount_cents 必须是整数分，收到：{amount_cents!r}")
    if amount_cents <= 0:
        raise ValueError(f"动作金额必须为正整数分（方向由 action_type 表达），收到：{amount_cents}")
    return (Decimal(amount_cents) / Decimal(100)).quantize(Decimal("0.01"))


def make_idempotency_key(
        diff_id: str,
        action_type: str,
        amount_cents: int,
        target_ledger: str,
) -> str:
    """按设计文档 §6 构造确定性幂等键：sha256(f'{diff_id}|{action_type}|{amount:.2f}|{target_ledger}')。"""
    if not diff_id or not diff_id.strip():
        raise ValueError("diff_id 不能为空")
    if action_type not in VALID_ACTION_TYPES:
        raise ValueError(f"action_type 只能是 {VALID_ACTION_TYPES}，收到：{action_type!r}")
    if not target_ledger or not target_ledger.strip():
        raise ValueError("target_ledger 不能为空")

    amount = cents_to_decimal(amount_cents)
    payload = f"{diff_id.strip()}|{action_type}|{amount:.2f}|{target_ledger.strip()}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PendingAction:
    """待确认/待执行的补记或冲正动作（两段式提交的第一段）。"""

    diff_id: str
    order_id: str
    action_type: str
    amount_cents: int
    target_ledger: str
    idempotency_key: str
    reason: str = ""

    @classmethod
    def create(
            cls,
            *,
            diff_id: str,
            order_id: str,
            action_type: str,
            amount_cents: int,
            target_ledger: str,
            reason: str = "",
    ) -> PendingAction:
        """统一工厂：创建即校验并计算幂等键，避免调用方手填错误。"""
        if not order_id or not order_id.strip():
            raise ValueError("order_id 不能为空")
        key = make_idempotency_key(diff_id, action_type, amount_cents, target_ledger)
        return cls(
            diff_id=diff_id.strip(),
            order_id=order_id.strip(),
            action_type=action_type,
            amount_cents=amount_cents,
            target_ledger=target_ledger.strip(),
            idempotency_key=key,
            reason=reason,
        )


@dataclass(frozen=True)
class ActionResult:
    """动作执行回执：首次真实入账 executed=True；重复提交命中唯一索引 executed=False。"""

    idempotency_key: str
    diff_id: str
    order_id: str
    action_type: str
    amount_cents: int
    target_ledger: str
    executed: bool
    status: str
    balance_cents: int
    alert: str = ""  # 后置校验不平回滚时的告警详情