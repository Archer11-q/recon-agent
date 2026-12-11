"""注入生成器（主线 6 类）

用法：
    python -m injector.generate --seed 42
    python -m injector.generate --config injector/config.yaml --out data/injected

做什么：
    读基线三账（data/*parquet) + 已对平清单(data/matched.parquet)
    按 config 抽样并施加注入，写出一份 [被注入过的三账快照] 到 data/injected/，
    同时产出 manifest.jsonl（逐条清单）与 MANIFEST.sha256（清单哈希）。

选择 [已对平] 清单原因：
    注入的目的是制造一个可归因的差异。如果拿本来就对不平的单开刀，
    残差里分不清是原有差异还是注入的，回收率没法统计。

可复现：
    抽样用 random.Random(seed)，注入时间戳取 config 里的固定值，
    因此同一 seed 生成的 manifest 逐字节一致
期望字样：
    expected_reason            差异类型（cross_day / combo_payment / ...），Agent 要诊断出的原因；
    expected_prematch_reason   预匹配会把这条注入拦在哪个归因桶里（只是证据缺口分类）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from pipeline.build import build_received

import pandas as pd
import yaml

CONFIG_PATH = Path("injector/config.yaml")
GENERATOR_VERSION = "1.1"

# 六类差异的归因码，与设计文档 §5.5 的主线 6 类一一对应
TYPE_CROSS_DAY = "cross_day"
TYPE_COMBO_PAYMENT = "combo_payment"
TYPE_INSTALLMENT_FEE = "installment_fee"
TYPE_REFUND_NOT_POSTED = "refund_not_posted"
TYPE_DUPLICATE_CHARGE = "duplicate_charge"
TYPE_ORDER_VOID = "order_void"

# holdout 3 类（Agent 的 prompt 里不出现）+ 复合
TYPE_PRECISION_TRUNCATION = "precision_truncation"
TYPE_FX_ROUNDING = "fx_rounding"
TYPE_PARTIAL_REFUND = "partial_refund"
TYPE_COMPOUND = "compound"


def load_config(path: Path) -> dict:
    if not path.exists():
        raise SystemExit(f"[injector] 找不到配置：{path}")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def load_tables(data_dir: Path) -> dict[str, pd.DataFrame]:
    # payments 不读盘：它是 payment_lines 的汇总视图，读进来就等于存在两份口径
    names = ["orders", "gl_ledger", "batch_meta", "payment_lines", "order_items"]
    missing = [n for n in names if not (data_dir / f"{n}.parquet").exists()]
    if missing:
        raise SystemExit(f"[injector] 缺少 {missing}，先跑 python -m pipeline.build")

    tables = {n: pd.read_parquet(data_dir / f"{n}.parquet") for n in names}
    tables["payments"] = build_received(tables["payment_lines"], tables["orders"])

    # refunds 是 T3 注入表：基线里没有，第一次注入时建空表
    refunds_path = data_dir / "refunds.parquet"
    tables["refunds"] = (
        pd.read_parquet(refunds_path)
        if refunds_path.exists()
        else pd.DataFrame({
            "refund_id": pd.Series(dtype="string"),
            "order_id": pd.Series(dtype="string"),
            "refund_amount_cents": pd.Series(dtype="Int64"),
            "refund_date": pd.Series(dtype="datetime64[us]"),
        })
    )
    return tables


def load_matched_ids(data_dir: Path) -> list[str]:
    """只从「已对平」里抽，保证注入后新增的残差能唯一归因到注入。"""
    path = data_dir / "matched.parquet"
    if not path.exists():
        raise SystemExit(f"[injector] 缺少 {path}，先跑 python -m pipeline.prematch")
    return pd.read_parquet(path)["order_id"].tolist()


def rebuild_batch_meta(gl: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """改了入账日就必须重算批次：batch_id 与批汇总都是从 entry_date 派生的。"""
    gl = gl.copy()
    gl["batch_id"] = gl["entry_date"].dt.strftime("GL-%Y%m%d")
    meta = gl.groupby("batch_id", as_index=False).agg(
        entry_date=("entry_date", "min"),
        n_entries=("order_id", "count"),
        total_amount_cents=("amount_cents", "sum"),
    )
    return gl, meta[["batch_id", "entry_date", "n_entries", "total_amount_cents"]]


def _manifest_row(kind: str, order_id: str, params: dict, evidence: list[str],
                  prematch_reason: str, **extra) -> dict:
    """统一构造一条清单记录，避免六个函数各写一份字段。

    为什么要这个辅助：六个注入器如果各自手写 dict，字段名一旦不一致，
    manifest 就会半新半旧，后面按字段统计会静默漏数据。
    """
    row = {
        "type": kind,
        "order_id": order_id,
        "params": params,
        "expected_reason": kind,
        "expected_prematch_reason": prematch_reason,  # 残差归因
        "expected_evidence": evidence,
    }
    row.update(extra)
    return row


def refresh_payments(tables: dict[str, pd.DataFrame]) -> None:
    """改过支付行之后重算聚合视图。

    唯一真源是 payment_lines：手改 payments 的 n_payments / received_cents，
    注入后的快照就会出现「n_payments=2 但明细只有 1 行」这种自相矛盾的证据，
    Agent 永远诊断不出组合支付——这不是数据问题，是我们把两处口径写岔了。
    """
    tables["payments"] = build_received(tables["payment_lines"], tables["orders"])


def refund_line(lines: pd.DataFrame, oid: str, refund_cents: int, refund_date) -> pd.DataFrame:
    """把一笔渠道退款记成一条负数支付行（payment_type = refund）。

    为什么不直接减 payments.received_cents：payments 是 payment_lines 的派生视图，
    手改聚合列会被下一次 refresh_payments 覆盖——退款单会静默变回"对平"，
    注入等于白做（D32 就踩到过：100 条退款注入全部消失）。
    记成负数行既守住了"行表是唯一真源"，也让 Agent 在 get_payments 里直接看到退款流水。
    """
    current = lines.loc[lines["order_id"] == oid]
    seq = int(current["payment_sequential"].max()) + 1 if not current.empty else 1
    return pd.DataFrame({
        "order_id": pd.Series([oid], dtype="string"),
        "payment_sequential": pd.array([seq], dtype="Int64"),
        "payment_type": pd.Series(["refund"], dtype="string"),
        "payment_installments": pd.array([1], dtype="Int64"),
        "value_cents": pd.array([-int(refund_cents)], dtype="Int64"),
        "pay_date": pd.Series([pd.Timestamp(refund_date)], dtype="datetime64[us]"),
    })


def inject_cross_day(
        tables: dict[str, pd.DataFrame],
        order_ids: list[str],
        params: dict,
) -> list[dict]:
    """跨日切单：凭证入账日偏移 offset_days 天（默认 −1），其余不动。

    效果：支付日 → 入账日 不再等于账期，预匹配 R5（账期偏移）会把它拦进残差。
    """
    gl = tables["gl_ledger"]
    offset = int(params.get("offset_days", -1))
    mask = gl["order_id"].isin(order_ids)

    gl.loc[mask, "entry_date"] = gl.loc[mask, "entry_date"] + pd.Timedelta(days=offset)
    tables["gl_ledger"], tables["batch_meta"] = rebuild_batch_meta(gl)

    return [
        _manifest_row(TYPE_CROSS_DAY, oid, {"offset_days": offset},
                      ["gl_ledger.entry_date", "payments.pay_date"], "ledger_offset_mismatch")
        for oid in order_ids
    ]


def inject_combo_payment(
        tables: dict[str, pd.DataFrame],
        order_ids: list[str],
        params: dict,
) -> list[dict]:
    """组合支付：把一笔收款拆成 2 笔不同支付方式，凭证只入账第一笔。

    效果：payment_lines 多行且各行之和不变，凭证金额少一截 → 预匹配 R3 触发。
    归因靠「明细多行 + 多行之和 = 订单应收」这条判定依据，所以必须真改行表：
    只在 n_payments 上做加法的话，get_payments 只能查到 1 行，模型无从归因。

    """
    lines = tables["payment_lines"]
    gl = tables["gl_ledger"]
    parts = max(2, int(params.get("parts", 2)))  # parts=1 会让下面的均分除零
    types = params.get("payment_types", ["credit_card", "voucher"])

    rows, replacements = [], []
    for oid in order_ids:
        current = lines.loc[lines["order_id"] == oid].sort_values("payment_sequential")
        if current.empty:
            continue
        received = int(current["value_cents"].sum())
        first = received // parts  # 第一笔（凭证只认这一笔）
        gap = received - first

        # 拆成 parts 行：第一行拿 first，剩下的 gap 均分，余数补到最后一行，
        # 保证拆完各行之和仍等于原收款额（总额不变才谈得上"只差入账"）
        shares = [first] + [gap // (parts - 1)] * (parts - 1)
        shares[-1] += gap - sum(shares[1:])
        replacements.append(pd.DataFrame({
            "order_id": pd.Series([oid] * parts, dtype="string"),
            "payment_sequential": pd.array(range(1, parts + 1), dtype="Int64"),
            "payment_type": pd.Series([types[i % len(types)] for i in range(parts)], dtype="string"),
            "payment_installments": pd.array([1] * parts, dtype="Int64"),
            "value_cents": pd.array(shares, dtype="Int64"),
            "pay_date": current["pay_date"].iloc[0],
        }))

        gl.loc[gl["order_id"] == oid, "amount_cents"] = pd.array([first], dtype="Int64")

        rows.append(_manifest_row(
            TYPE_COMBO_PAYMENT, oid,
            {"parts": parts, "payment_types": types, "first_cents": first, "unposted_cents": gap},
            ["order_payments.payment_sequential", "order_payments.payment_value", "gl_ledger.amount_cents"],
            "ledger_amount_mismatch",
        ))

    if replacements:
        # 一次替换：被拆的单整单删掉再拼回拆好的行，避免边遍历边改同一张表
        taken = {df["order_id"].iloc[0] for df in replacements}
        tables["payment_lines"] = pd.concat(
            [lines.loc[~lines["order_id"].isin(taken)], *replacements], ignore_index=True
        )
        refresh_payments(tables)
    # 凭证金额变了，批次汇总也要跟着重算
    tables["gl_ledger"], tables["batch_meta"] = rebuild_batch_meta(gl)
    return rows


def inject_installment_fee(tables, order_ids, params) -> list[dict]:
    """分期手续费：凭证按费率扣费入账（默认 2.5%），金额 = 实收 × (1 − 费率)。

    效果：凭证金额 < 实收 → 预匹配 R3 触发。
    证据落在 `gl_ledger.fee_cents`：基线所有单手续费都是 0，出现 2.5% 的扣费即「分期手续费」。
    """
    gl = tables["gl_ledger"]
    rate = Decimal(str(params.get("fee_rate", 0.025)))  # 避免 float 带来误差

    rows = []
    for oid in order_ids:
        row = gl.loc[gl["order_id"] == oid]
        if row.empty:
            continue
        received = int(tables["payments"].loc[
                           tables["payments"]["order_id"] == oid, "received_cents"].iloc[0])
        # 手续费按分四舍五入，整数分运算不碰浮点
        fee = int((Decimal(received) * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

        gl.loc[gl["order_id"] == oid, "fee_cents"] = pd.array([fee], dtype="Int64")
        gl.loc[gl["order_id"] == oid, "amount_cents"] = pd.array([received - fee], dtype="Int64")

        rows.append(_manifest_row(
            TYPE_INSTALLMENT_FEE, oid,
            {"fee_rate": str(rate), "fee_cents": fee, "installments": params.get("installments", 3)},
            ["gl_ledger.fee_cents", "gl_ledger.amount_cents", "order_payments.payment_value"],
            "ledger_amount_mismatch",
        ))

    # 凭证金额变了，批次汇总要跟着重算
    tables["gl_ledger"], tables["batch_meta"] = rebuild_batch_meta(gl)
    return rows


def inject_refund_not_posted(tables, order_ids, params) -> list[dict]:
    """退款未回写：插一条 refunds（渠道已退款），但凭证不做冲正。

    效果：支付账净额变小（实收 = 原实收 − 退款），凭证仍记全额 → 应收 ≠ 实收 → R2 触发。
    Agent 的诊断路径：查 refunds 有记录、查 gl 无冲正（金额未减）→ 退款未回写。
    """
    lines, refunds = tables["payment_lines"], tables["refunds"]
    ratio = Decimal(str(params.get("refund_ratio", 0.3)))

    rows, new_refunds, extra_lines = [], [], []
    for i, oid in enumerate(order_ids, start=1):
        current = lines.loc[lines["order_id"] == oid]
        if current.empty:
            continue
        received = int(current["value_cents"].sum())
        refund = int((Decimal(received) * ratio).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        refund_date = current["pay_date"].iloc[0] + pd.Timedelta(days=int(params.get("postpone_days", 5)))

        # 渠道真的退了钱：支付行里多一条负数；凭证原封不动（未冲正）
        extra_lines.append(refund_line(lines, oid, refund, refund_date))
        new_refunds.append({
            "refund_id": f"R-{len(refunds) + i:04d}",
            "order_id": oid,
            "refund_amount_cents": refund,
            "refund_date": refund_date,
        })
        rows.append(_manifest_row(
            TYPE_REFUND_NOT_POSTED, oid,
            {"refund_ratio": str(ratio), "refund_cents": refund},
            ["refunds.refund_amount_cents", "gl_ledger.amount_cents"],
            "amount_mismatch",
        ))

    tables["refunds"] = pd.concat([refunds, pd.DataFrame(new_refunds)], ignore_index=True)
    if extra_lines:
        tables["payment_lines"] = pd.concat([lines, *extra_lines], ignore_index=True)
        refresh_payments(tables)
    return rows


def inject_duplicate_charge(tables, order_ids, params) -> list[dict]:
    """重复扣款：追加 times 条与整单收款等额的支付行，凭证不变。

    效果：实收 = 原额 × (1 + times) > 应收 → 预匹配 R2 触发。
    证据：明细里存在与收款总额完全相同的多行（同额重复扣款）。
    """
    lines = tables["payment_lines"]
    times = int(params.get("times", 1))

    rows, extra_lines = [], []
    for oid in order_ids:
        current = lines.loc[lines["order_id"] == oid].sort_values("payment_sequential")
        if current.empty:
            continue
        received = int(current["value_cents"].sum())
        extra = received * times  # 复制同额：实收直接翻倍
        last = current.iloc[-1]
        start = int(last["payment_sequential"])

        extra_lines.append(pd.DataFrame({
            "order_id": pd.Series([oid] * times, dtype="string"),
            "payment_sequential": pd.array(range(start + 1, start + times + 1), dtype="Int64"),
            "payment_type": pd.Series([str(last["payment_type"])] * times, dtype="string"),
            "payment_installments": pd.array([1] * times, dtype="Int64"),
            "value_cents": pd.array([received] * times, dtype="Int64"),
            "pay_date": last["pay_date"],
        }))

        rows.append(_manifest_row(
            TYPE_DUPLICATE_CHARGE, oid,
            {"times": times, "duplicated_cents": extra},
            ["order_payments.payment_sequential", "order_payments.payment_value", "orders.receivable_cents"],
            "amount_mismatch",
        ))

    if extra_lines:
        tables["payment_lines"] = pd.concat([lines, *extra_lines], ignore_index=True)
        refresh_payments(tables)
    return rows


def inject_order_void(tables, order_ids, params) -> list[dict]:
    """订单作废：状态改成 canceled/unavailable，支付与凭证都保留。

    效果：预匹配 P3 直接拦进残差 —— 这正是 D23 加 P3 的原因，
    不加的话这类注入会被当成「对平」，注入等于白做。
    """
    orders = tables["orders"]
    status = params.get("status", "canceled")

    orders.loc[orders["order_id"].isin(order_ids), "order_status"] = status

    return [
        _manifest_row(TYPE_ORDER_VOID, oid, {"status": status},
                      ["orders.order_status", "order_payments.payment_value"], "status_void")
        for oid in order_ids
    ]


# 分发表：加一类只需在这里登记，main 不用改
INJECTORS = {
    TYPE_CROSS_DAY: inject_cross_day,
    TYPE_COMBO_PAYMENT: inject_combo_payment,
    TYPE_INSTALLMENT_FEE: inject_installment_fee,
    TYPE_REFUND_NOT_POSTED: inject_refund_not_posted,
    TYPE_DUPLICATE_CHARGE: inject_duplicate_charge,
    TYPE_ORDER_VOID: inject_order_void,
}


def inject_precision_truncation(tables, order_ids, params) -> list[dict]:
    """金额精度截断：凭证金额按「元」向下截断，丢掉角分。

    效果：差额 = 角分部分（1–99 分），超过 1 分容差 → 预匹配 R3 触发。
    这类差异在 Agent 的 prompt 里不出现，用来测它会不会硬套已知 6 类。
    """
    gl = tables["gl_ledger"]

    rows = []
    for oid in order_ids:
        row = gl.loc[gl["order_id"] == oid]
        if row.empty:
            continue
        received = int(tables["payments"].loc[
                           tables["payments"]["order_id"] == oid, "received_cents"].iloc[0])
        truncated = received // 100 * 100  # 丢掉角分，向零截断
        gap = received - truncated

        if gap < 2:  # 差额不到 2 分会被容差吞掉，跳过这条
            continue

        gl.loc[gl["order_id"] == oid, "amount_cents"] = pd.array([truncated], dtype="Int64")
        rows.append(_manifest_row(
            TYPE_PRECISION_TRUNCATION, oid,
            {"gap_cents": gap},
            ["gl_ledger.amount_cents", "order_payments.payment_value"],
            "ledger_amount_mismatch",
            is_holdout=True,
        ))

    tables["gl_ledger"], tables["batch_meta"] = rebuild_batch_meta(gl)
    return rows


def inject_fx_rounding(tables, order_ids, params) -> list[dict]:
    """币种换算差：凭证金额按换算误差率偏移几十分，方向交替（多记/少记都有）。

    效果：R3 触发。这类差异注定是「小额、无固定方向」，考的是 Agent 会不会把它当噪声忽略。
    """
    gl = tables["gl_ledger"]
    rate = Decimal(str(params.get("rate_error", 0.0005)))
    min_gap = int(params.get("min_gap_cents", 2))

    rows = []
    for i, oid in enumerate(order_ids):
        row = gl.loc[gl["order_id"] == oid]
        if row.empty:
            continue
        received = int(tables["payments"].loc[
                           tables["payments"]["order_id"] == oid, "received_cents"].iloc[0])
        gap = max(min_gap, int((Decimal(received) * rate).quantize(Decimal("1"),
                                                                   rounding=ROUND_HALF_UP)))
        signed = gap if i % 2 == 0 else -gap  # 一半少记、一半多记
        adjusted = received - signed

        gl.loc[gl["order_id"] == oid, "amount_cents"] = pd.array([adjusted], dtype="Int64")
        rows.append(_manifest_row(
            TYPE_FX_ROUNDING, oid,
            {"gap_cents": signed, "rate_error": str(rate)},
            ["gl_ledger.amount_cents", "order_payments.payment_value"],
            "ledger_amount_mismatch",
            is_holdout=True,
        ))

    tables["gl_ledger"], tables["batch_meta"] = rebuild_batch_meta(gl)
    return rows


def inject_partial_refund(tables, order_ids, params) -> list[dict]:
    """部分退款：退 30%，但凭证只冲 10%（少冲 20%）。

    比主线「退款未回写」（一分没冲）更难：凭证金额确实变了，光看金额看不出来，
    必须把 refunds 的退款额和凭证的冲正额对起来。
    """
    lines, gl, refunds = tables["payment_lines"], tables["gl_ledger"], tables["refunds"]
    refund_ratio = Decimal(str(params.get("refund_ratio", 0.3)))
    reversal_ratio = Decimal(str(params.get("reversal_ratio", 0.1)))

    rows, new_refunds, extra_lines = [], [], []
    for i, oid in enumerate(order_ids, start=1):
        current = lines.loc[lines["order_id"] == oid]
        if current.empty:
            continue
        received = int(current["value_cents"].sum())
        refund = int((Decimal(received) * refund_ratio).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        reversal = int((Decimal(received) * reversal_ratio).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        refund_date = current["pay_date"].iloc[0] + pd.Timedelta(days=int(params.get("postpone_days", 5)))

        # 渠道退 30%，凭证只冲 10%：剩下 20% 就是「少冲」的差额
        extra_lines.append(refund_line(lines, oid, refund, refund_date))
        gl.loc[gl["order_id"] == oid, "amount_cents"] = pd.array([received - reversal], dtype="Int64")
        new_refunds.append({
            "refund_id": f"H-{len(refunds) + i:04d}",
            "order_id": oid,
            "refund_amount_cents": refund,
            "refund_date": refund_date,
        })
        rows.append(_manifest_row(
            TYPE_PARTIAL_REFUND, oid,
            {"refund_cents": refund, "reversal_cents": reversal},
            ["refunds.refund_amount_cents", "gl_ledger.amount_cents"],
            "amount_mismatch",
            is_holdout=True,
        ))

    tables["refunds"] = pd.concat([refunds, pd.DataFrame(new_refunds)], ignore_index=True)
    if extra_lines:
        tables["payment_lines"] = pd.concat([lines, *extra_lines], ignore_index=True)
        refresh_payments(tables)
    tables["gl_ledger"], tables["batch_meta"] = rebuild_batch_meta(gl)
    return rows


HOLDOUT_INJECTORS = {
    TYPE_PRECISION_TRUNCATION: inject_precision_truncation,
    TYPE_FX_ROUNDING: inject_fx_rounding,
    TYPE_PARTIAL_REFUND: inject_partial_refund,
}

# 预匹配的判定顺序：越靠前越先命中，复合注入的期望归因按这个顺序取第一个
PREMATCH_ORDER = [
    "status_void",
    "amount_mismatch",
    "ledger_amount_mismatch",
    "ledger_offset_mismatch",
]


def inject_compound(tables, order_ids, parts: int, class_params: dict, rng) -> list[dict]:
    """复合注入：同一单上叠加 parts 类差异。

    做法：从主线 6 类里随机抽 parts 个，依次以「单笔列表」调用已有注入器 ——
    注入器本来就是按 order_id 列表工作的，叠加不用改它们。

    期望归因：按预匹配判定顺序取第一个命中的桶（P3 先于金额、金额先于账期）。
    各分量的桶同时写进 expected_reasons，留给 D34 做多因 set F1 评估。
    """
    rows = []
    for oid in order_ids:
        chosen = rng.sample(list(INJECTORS), k=parts)  # 不重复地抽 parts 类
        reasons = []
        for kind in chosen:
            got = INJECTORS[kind](tables, [oid], class_params.get(kind, {}))
            if got:
                reasons.append(got[0]["expected_prematch_reason"])

        expected = next((r for r in PREMATCH_ORDER if r in reasons), reasons[0] if reasons else "")
        rows.append(_manifest_row(
            TYPE_COMPOUND, oid,
            {"components": chosen, "parts": parts},
            ["见各分量证据"],
            expected,
            is_holdout=False,
            is_compound=True,
            expected_reasons=reasons,
        ))
    return rows


def build_manifest(rows: list[dict], seed: int, injected_at: str) -> str:
    """每行一条 JSON：diff_id / type / params / 期望原因与证据 / seed。"""
    out = []
    for i, row in enumerate(rows, start=1):
        out.append(
            json.dumps(
                {
                    "diff_id": f"{row['type']}-{i:04d}",
                    "order_id": row["order_id"],
                    "type": row["type"],
                    "subtype": None,  # 二级类标签
                    "is_compound": bool(row.get("is_compound", False)),
                    "is_holdout": bool(row.get("is_holdout", False)),
                    "expected_reasons": row.get("expected_reasons"),
                    "params": row["params"],
                    "expected_reason": row["expected_reason"],
                    "expected_prematch_reason": row["expected_prematch_reason"],
                    "expected_evidence": row["expected_evidence"],
                    "injected_at": injected_at,  # 注入时间
                    "generator_version": GENERATOR_VERSION,
                    "seed": seed,
                },
                ensure_ascii=False,
            )
        )
    return "\n".join(out) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="注入生成器（主线 6 类）")
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--data", type=Path, default=None, help="基线目录，默认取 config.base_dir")
    parser.add_argument("--out", type=Path, default=None, help="输出目录，默认取 config.out_dir")
    parser.add_argument("--seed", type=int, default=None, help="覆盖 config 里的 seed")
    args = parser.parse_args()

    cfg = load_config(args.config)
    seed = int(args.seed if args.seed is not None else cfg["seed"])
    data_dir = args.data or Path(cfg["base_dir"])
    out_dir = args.out or Path(cfg["out_dir"])

    tables = load_tables(data_dir)
    candidates = load_matched_ids(data_dir)

    rng = random.Random(seed)
    picked: set[str] = set()
    manifest_rows: list[dict] = []

    for name, spec in cfg["classes"].items():
        if not spec.get("enabled", True):
            continue
        if name not in INJECTORS:
            print(f"[injector] 跳过未实现的类：{name}")
            continue

        count = int(spec["count"])
        pool = [oid for oid in candidates if oid not in picked]  # 各类不重叠，保证单因
        take = rng.sample(pool, k=min(count, len(pool)))
        picked |= set(take)
        manifest_rows += INJECTORS[name](tables, take, spec.get("params", {}))

    # holdout 3 类：与主线共用抽样池，但不与已抽的单重叠
    for name, spec in cfg.get("holdout", {}).items():
        if not spec.get("enabled", True) or name not in HOLDOUT_INJECTORS:
            continue
        count = int(spec["count"])
        pool = [oid for oid in candidates if oid not in picked]
        take = rng.sample(pool, k=min(count, len(pool)))
        picked |= set(take)
        manifest_rows += HOLDOUT_INJECTORS[name](tables, take, spec.get("params", {}))

    # 复合注入：同一单叠加 2 类 / 3 类
    class_params = {n: s.get("params", {}) for n, s in cfg["classes"].items()}
    for subtype, spec in cfg.get("compound", {}).items():
        count = int(spec["count"])
        parts = int(spec["params"]["components"])
        pool = [oid for oid in candidates if oid not in picked]
        take = rng.sample(pool, k=min(count, len(pool)))
        picked |= set(take)
        manifest_rows += inject_compound(tables, take, parts, class_params, rng)

    out_dir.mkdir(parents=True, exist_ok=True)
    for name, df in tables.items():
        df.to_parquet(out_dir / f"{name}.parquet", index=False)

    # build_stats.json 一起带过去，prematch 的账期断言要用
    stats_src = data_dir / "build_stats.json"
    if stats_src.exists():
        (out_dir / "build_stats.json").write_text(stats_src.read_text(encoding="utf-8"), encoding="utf-8")

    manifest = build_manifest(manifest_rows, seed, cfg["injected_at"])
    (out_dir / "manifest.jsonl").write_text(manifest, encoding="utf-8")
    digest = hashlib.sha256(manifest.encode("utf-8")).hexdigest()
    (out_dir / "MANIFEST.sha256").write_text(digest + "\n", encoding="utf-8")

    print(f"注入 {len(manifest_rows)} 条 → {out_dir}/manifest.jsonl")
    for name in list(cfg["classes"]) + list(cfg.get("holdout", {})) + [TYPE_COMPOUND]:
        n = sum(1 for r in manifest_rows if r["type"] == name)
        print(f"  {name:<20} {n}")
    print(f"manifest sha256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
