# 预匹配规则

## 1. 目标与判据

- 输入：全量订单（`data/orders.parquet` / `payments.parquet` / `gl_ledger.parquet` / `batch_meta.parquet`）
- 输出：`data/residual.parquet`（残差单）+ `data/prematch_stats.json`（统计）
- 判据（设计文档 W2）：消除率 ≥ 85%（目标 90%）；假对平 < 消除量 × 1%

## 2. 判定顺序（冻结，不许改顺序）

一笔单必须依次通过 P1 → P2 → P3 → R1 → R2 → R3 → R4 → R5，**第一个不通过的项即归因**，之后的规则不再检查。

| 序号 | 规则 | 判定字段 | 判定条件（不满足则进残差） |
|---|---|---|---|
| P1 | 前置·明细 | `orders.has_items` | 必须为 True |
| P2 | 前置·支付 | `payments.has_payment` | 必须为 True |
| P3 | 前置·状态 | `orders.order_status` | 不得属于 `preconditions.exclude_status`（canceled / unavailable） |
| R1 | 单号精确 | `order_id` | 三账都存在（P1/P2 已隐含，此处仅做显式断言） |
| R2 | 金额 | `receivable_cents` vs `received_cents` | `|应收 − 实收| ≤ order_vs_payment_tolerance_cents` |
| R3 | 金额·凭证 | `gl.amount_cents` vs `received_cents` | `|入账 − 实收| ≤ ledger_vs_payment_tolerance_cents`（0） |
| R4 | 时间·外部 | `pay_date` vs `order_date` | `|支付日 − 订单日| ≤ order_to_pay_days` |
| R5 | 时间·账期 | `entry_date` vs `pay_date` | `入账日 − 支付日 == ledger_offset_days`（精确） |

## 3. 残差归因枚举

`residual.parquet` 的 `reason` 字段只允许取这 7 个值：

| reason | 含义 | 交给 Agent 时的提示 |
|---|---|---|
| `gap_no_items` | 订单无 items 明细 | 缺应收额证据，需查是否取消/作废 |
| `gap_no_payment` | 订单无支付记录 | 缺实收证据 |
| `status_void` | 订单已作废/不可用，但仍保留支付 | 查是否已退款、是否有冲正凭证（D23 发现，P3 接入） |
| `amount_mismatch` | 应收 ≠ 实收（超容差） | 查运费/优惠券/手续费/重复扣款 |
| `ledger_amount_mismatch` | 入账额 ≠ 实收（超容差） | 查手续费/分期扣费/部分退款 |
| `time_out_of_window` | 付款延迟超窗口 | 查是否跨日切单 |
| `ledger_offset_mismatch` | 入账日 ≠ 支付日 + N | 查凭证账期/切日边界 |

## 4. 参数与依据

| 参数 | 值 | 依据 |
|---|---|---|
| order_vs_payment_tolerance_cents | 1 | 跨表分位舍入；实测仅 273 笔差 1 分 |
| ledger_vs_payment_tolerance_cents | 0 | 凭证派生，恒等 |
| order_to_pay_days | 3 | 网格实验见 `docs/prematch_grid.md`：0 天 80.99%、1 天 93.10%、2 天 95.96%、3 天 97.71%、5 天 98.35%、7 天 98.40%；放宽到 5 天只 +0.64pp 且新增 637 笔长尾延迟单 |
| ledger_offset_days | 1 | 与 build 的 period_days 一致；给窗口会吞掉“跨日切单”注入 |

## 5. 实测结果（来源：`prematch_stats.json`）

- 判平 97166 / 99441，残差 2275（2.29%），**消除率 97.71%**
- 残差构成：
  - `gap_no_items` 775
  - `gap_no_payment` 1
  - `status_void` 467（P3 接入后从「已对平」转出）
  - `amount_mismatch` 301
  - `time_out_of_window` 731
  - 凭证两条规则 `ledger_amount_mismatch`、`ledger_offset_mismatch` 均为 **0**：基准派生下入账额恒等于实收、账期恒为 T+1；它们的价值在注入后体现（分期手续费触发 R3、跨日切单触发 R5）。
- 口径变化：P3 接入前为 97627 / 1814 / **98.18%**；接入后作废单转入残差，消除率降 0.47pp，仍高于 85% 判据与 90% 目标。
- 复现方式：`python -m pipeline.prematch`；改 `configs/prematch.yaml` 后重跑即可对比同一口径。

## 6. 实现清单

1. 从 `configs/prematch.yaml` 读参数，**代码里不出现魔数**。
2. 启动时断言：config 的 `ledger_offset_days` == `data/build_stats.json` 的 `params.period_days`，不一致直接报错退出（否则全量单会被判残差）。
3. N/A 处理：`Int64` 的 NA 参与比较前先 `fillna(False)`，禁止让 NA 传染布尔结果。
4. 输出 `residual.parquet` 字段：`order_id, reason, receivable_cents, received_cents, amount_cents, order_date, pay_date, entry_date, n_items, n_payments`。
5. 输出 `prematch_stats.json` 字段：`total, matched, residual, elimination_rate, by_reason{...}, false_match_sample_ids`。

## 7. 风险与待办

- **假对平**：消除量 97627 × 1% ≈ 976 笔为告警线；抽 20 条人工核对，可疑特征记 NOTES。
- **273 笔“差 1 分”**：跑出 stats 后看这 273 笔的订单状态与 payment_type 分布，再决定容差是否保留。
- **注入必须真的进残差**：的跨日切单（入账日 −1 天）靠 R5 精确匹配被抓；改 config 前先验证注入单仍落在残差集。
- 以上数字为估算，`prematch_stats.json` 生成后回填本文 §5。