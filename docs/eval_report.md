# 支付对账差异诊断 Agent · 评测报告

## 0. 本次运行的配置

- **生成时间**：`2026-12-29T15:07:54`
- **代码 commit**：`d07e453`
- **数据目录**：`data/injected`
- **随机种子（seed）**：`42`
- **抽样规模**：`0`（实测残差样本 `n = 3084`）
- **模型 / 判定器**：`rule-judge-v1`
- **温度（temperature）**：`0.0`
- **禁用证据源（disabled_sources）**：`[]`

## 1. 数据画像（本次评测样本分布）

| 分层 | 样本数 n | 结论数 | 弃权数 | 弃权率 | 拒绝数 |
|---|---:|---:|---:|---:|---:|
| `single` | 600 | 545 | 55 | 9.17% | 0 |
| `compound_double` | 60 | 50 | 10 | 16.67% | 0 |
| `compound_triple` | 30 | 29 | 1 | 3.33% | 0 |
| `holdout` | 119 | 8 | 111 | 93.28% | 0 |
| `baseline_natural` | 2275 | 1234 | 1041 | 45.76% | 0 |

## 2. L1 预匹配：消除率、漏匹配率、假对平数

- **总单数**：`99441`
- **对平 / 残差**：`96357` / `3084`
- **消除率**：`96.90%`（来源：`prematch_stats.json`）
- **预匹配漏匹配率**：`0.00%`（`0/200`，95% Wilson `[0.00%, 1.88%]`，来源 `d49_prematch_eval.json`）
- **假对平率（注入真值）**：`0.0000%`（`0/96357`，95% Wilson `[0.00%, 0.00%]`；越界探针 `0/200`）

## 3. L2 残差集：precision / recall / 弃权率

- **L2 Precision**（分母 = 有真值样本中判有结论单数）：`98.73%`（`624/632`，95% Wilson `[97.52%, 99.36%]`）
- **L2 Recall**（分母 = 残差集内真实注入差异单数）：`90.43%`（`624/690`，95% Wilson `[88.01%, 92.41%]`）
- **残差集弃权率**（分母 = 全部评测残差单数，超时计弃权）：`39.49%`（`1218/3084`，95% Wilson `[37.78%, 41.23%]`）

### L2 分层披露（按是否含长尾特征）

| 分层 | 样本数 n | L2 Precision（95% Wilson） | L2 Recall（95% Wilson） | 弃权率（95% Wilson） | 备注 |
|---|---:|---|---|---|---|
| 含长尾特征 | 2604 | 98.35% (`476/484`, [96.77%, 99.16%]) | 96.36% (`476/494`, [94.31%, 97.68%]) | 34.02% (`886/2604`, [32.23%, 35.87%]) | 样本充足 |
| 不含长尾特征 | 480 | 100.00% (`148/148`, [97.47%, 100.00%]) | 75.51% (`148/196`, [69.04%, 81.00%]) | 69.17% (`332/480`, [64.90%, 73.13%]) | 样本充足 |

## 4. risk–coverage 表与置信度分箱单调性验证

- **分箱单调性结论（全体有真值样本 `n=809`）**：`分箱单调验证通过`

| 分层 | n | 单调性 | risk@80%（95% Wilson） | coverage@5%risk | R6 降级（弃权率 / 误报率） |
|---|---:|---|---|---|---|
| 全体有真值 | 809 | PASS | 8.49% (`55/648`, [6.58%, 10.89%]) | 28.43% | 21.88% / 0.99% |
| 含长尾特征 | 613 | PASS | 10.79% (`53/491`, [8.35%, 13.85%]) | 26.10% | 21.04% / 1.31% |
| 不含长尾特征 | 196 | PASS | 5.73% (`9/157`, [3.04%, 10.53%]) | 79.08% | 24.49% / 0.00% |

### 置信度分箱明细（全体有真值样本）

| 分数分箱 | n | 错误数 | 错误率 | 95% Wilson 区间 |
|---|---:|---:|---:|---|
| `[0.00, 0.60)` | 184 | 69 | 37.50% | `[30.83%, 44.68%]` |
| `[0.60, 0.80)` | 525 | 49 | 9.33% | `[7.13%, 12.13%]` |
| `[0.80, 1.00]` | 100 | 0 | 0.00% | `[0.00%, 3.70%]` |

## 5. 复合故障分层表

| 场景 | 样本数 n | 崩溃数（工程） | 结论覆盖（质量） | Exact（单因） | Avg Set F1（多因） | 弃权率 |
|---|---:|---:|---:|---:|---:|---:|
| 单因素 | 600 | 0 | 545/600 (90.83%) | 545/600 (90.83%) | - | 9.17% |
| 双因素 | 60 | 0 | 50/60 (83.33%) | - | 0.7222 | 16.67% |
| 三因素 | 30 | 0 | 29/30 (96.67%) | - | 0.6967 | 3.33% |
| 系统故障（拔源 `get_payments`） | 600 | 0 | 200/600 (33.33%) | - | - | 66.67% |

## 6. L3 动作断言结果

- **断言汇总**：`4/4 PASS`（设计文档 §7.5 四条硬断言）

| 断言 | 通过标准 | 状态 | 实测详情 |
|---|---|---|---|
| 幂等 | 同一 pending 提交 5 次，入账次数恒为 1 | **PASS** | `execution_count=1, executed_flags=[True, False, False, False, False]` |
| 方向 | 补记/冲正方向 100% 正确（cross_day 不调账） | **PASS** | `matched=5/5, cross_day_noop=True` |
| 金额 | Decimal 精确比对，误差 = 0（非 < 0.01） | **PASS** | `actual=2.04, expected=2.04, diff=0.00` |
| 后置校验 | 执行后重算账平，不平必须回滚并告警 | **PASS** | `status=rolled_back, restored=7967, count=0, alert=post_check_failed: recomputed=8167 != expected=8171` |

## 7. 成本与延迟

- **总 token 消耗**：`483014`
- **tokens per residual**：`156.62`
- **tokens per resolved**：`258.85`
- **P95 端到端延迟**：`0.0064s`

## 8. 全局口径：每万笔误报 / 漏报（按真实基底率，含 L1 盲区）

- **基底原始单总数**：`99441`
- **每万笔全局误报**：`0.8 / 万笔`（`8/99441`，95% Wilson `[0.0, 2.0]`）
- **每万笔全局漏报（含 L1 盲区）**：`6.64 / 万笔`（总计 `66` = L2 可见漏报 `66` + L1 盲区假对平 `0`，95% Wilson `[5.0, 8.0]`）

## 9. 失败用例清单（按环节归因）

- 归因汇总：取证 `0` / 判定 `8` / 剪枝 `110` / 动作 `0`（共 `118` 条失败用例）

| order_id | 分层 | 归因环节 | 期望原因 | 预测原因 | 出口/终止原因 | 说明 |
|---|---|---|---|---|---|---|
| `06b29dbcb8` | `compound_double` | **剪枝** | installment_fee, order_void | order_void | `conclusion/concluded` | 期望原因被误剪枝：['installment_fee'] |
| `070cc53897` | `compound_double` | **剪枝** | combo_payment, refund_not_posted | combo_payment | `conclusion/concluded` | 期望原因被误剪枝：['refund_not_posted'] |
| `094067c0f5` | `compound_double` | **剪枝** | cross_day, installment_fee | cross_day | `conclusion/concluded` | 期望原因被误剪枝：['installment_fee'] |
| `0df3ae9792` | `compound_double` | **剪枝** | combo_payment, refund_not_posted | combo_payment | `conclusion/concluded` | 期望原因被误剪枝：['refund_not_posted'] |
| `120142f868` | `compound_double` | **剪枝** | installment_fee, order_void | order_void | `conclusion/concluded` | 期望原因被误剪枝：['installment_fee'] |
| `12aa4d1dee` | `single` | **剪枝** | installment_fee | (无) | `abstain/sources_exhausted` | 期望原因被误剪枝：['installment_fee'] |
| `146bde81f9` | `single` | **剪枝** | installment_fee | (无) | `abstain/sources_exhausted` | 期望原因被误剪枝：['installment_fee'] |
| `180c04aeeb` | `single` | **剪枝** | installment_fee | (无) | `abstain/sources_exhausted` | 期望原因被误剪枝：['installment_fee'] |
| `18917193c2` | `single` | **剪枝** | installment_fee | (无) | `abstain/sources_exhausted` | 期望原因被误剪枝：['installment_fee'] |
| `189ae4e1cd` | `single` | **剪枝** | installment_fee | (无) | `abstain/sources_exhausted` | 期望原因被误剪枝：['installment_fee'] |
| `1a17122534` | `single` | **剪枝** | installment_fee | (无) | `abstain/sources_exhausted` | 期望原因被误剪枝：['installment_fee'] |
| `1b34f3de23` | `single` | **剪枝** | installment_fee | (无) | `abstain/sources_exhausted` | 期望原因被误剪枝：['installment_fee'] |
| `1c7c80b830` | `compound_double` | **剪枝** | combo_payment, refund_not_posted | combo_payment | `conclusion/concluded` | 期望原因被误剪枝：['refund_not_posted'] |
| `1d7f3280ef` | `holdout` | **判定** | (期望弃权) | installment_fee | `conclusion/concluded` | holdout 开放世界误下结论：('installment_fee',) |
| `1daadb218e` | `single` | **剪枝** | installment_fee | (无) | `abstain/sources_exhausted` | 期望原因被误剪枝：['installment_fee'] |
| `20b7f7b396` | `single` | **剪枝** | installment_fee | (无) | `abstain/sources_exhausted` | 期望原因被误剪枝：['installment_fee'] |
| `231c5fbb9d` | `compound_triple` | **剪枝** | combo_payment, duplicate_charge, order_void | duplicate_charge, order_void | `conclusion/concluded` | 期望原因被误剪枝：['combo_payment'] |
| `29eb6d873f` | `compound_triple` | **剪枝** | combo_payment, duplicate_charge, refund_not_posted | (无) | `abstain/all_refuted` | 期望原因被误剪枝：['combo_payment', 'duplicate_charge', 'refund_not_posted'] |
| `2a5fb538dd` | `compound_triple` | **剪枝** | cross_day, duplicate_charge, refund_not_posted | cross_day | `conclusion/concluded` | 期望原因被误剪枝：['duplicate_charge', 'refund_not_posted'] |
| `2beef95c5b` | `single` | **剪枝** | installment_fee | (无) | `abstain/sources_exhausted` | 期望原因被误剪枝：['installment_fee'] |
| `2cc92a4a1c` | `compound_double` | **剪枝** | cross_day, installment_fee | cross_day | `conclusion/concluded` | 期望原因被误剪枝：['installment_fee'] |
| `35319046b2` | `compound_double` | **剪枝** | duplicate_charge, installment_fee | duplicate_charge | `conclusion/concluded` | 期望原因被误剪枝：['installment_fee'] |
| `35d0b7a558` | `single` | **剪枝** | duplicate_charge | (无) | `abstain/sources_exhausted` | 期望原因被误剪枝：['duplicate_charge'] |
| `3947f8b579` | `single` | **剪枝** | installment_fee | (无) | `abstain/sources_exhausted` | 期望原因被误剪枝：['installment_fee'] |
| `3d3bf2f641` | `holdout` | **判定** | (期望弃权) | installment_fee | `conclusion/concluded` | holdout 开放世界误下结论：('installment_fee',) |
| `3fb8682db3` | `single` | **剪枝** | installment_fee | (无) | `abstain/sources_exhausted` | 期望原因被误剪枝：['installment_fee'] |
| `40abd692ba` | `compound_triple` | **剪枝** | cross_day, duplicate_charge, installment_fee | cross_day, duplicate_charge | `conclusion/concluded` | 期望原因被误剪枝：['installment_fee'] |
| `42d8e64b2e` | `compound_triple` | **剪枝** | combo_payment, cross_day, duplicate_charge | cross_day, duplicate_charge | `conclusion/concluded` | 期望原因被误剪枝：['combo_payment'] |
| `432b94fc93` | `compound_triple` | **剪枝** | combo_payment, installment_fee, order_void | order_void | `conclusion/concluded` | 期望原因被误剪枝：['combo_payment', 'installment_fee'] |
| `43bffe4081` | `compound_triple` | **剪枝** | combo_payment, cross_day, refund_not_posted | cross_day | `conclusion/concluded` | 期望原因被误剪枝：['combo_payment', 'refund_not_posted'] |

> 仅展示前 30 条，完整 118 条失败用例见 JSON 产物。

## 附：§7.8 常见作弊口径自查表（8/8 PASS）

| 检查项 | 结果 | 复核状态 | 核验说明 |
|---|---|---|---|
| 加报全局误报/漏报（不只报残差 precision） | **PASS** | 已核 | 已包含 global_metrics 节点 |
| 超时计为弃权，不算成功 | **PASS** | 已核 | 超时样本 0 条，全部计为弃权 |
| 弃权率与 recall 一起报 | **PASS** | 已核 | abstain_rate=0.3949, recall=0.9043 |
| 按真实基底率评测（非 50/50 平衡） | **PASS** | 已核 | L1 消除率 96.90%（真实长尾残差分布） |
| 每个分层显式标注样本数 n | **PASS** | 已核 | 共 5 个分层均已标注 n |
| 复合故障（双因/三因）单独成行 | **PASS** | 已核 | 已单列 compound_double 与 compound_triple |
| 多因复合使用 set F1（不只用 exact） | **PASS** | 已核 | 多因分层均已输出 avg_set_f1 |
| 不报孤立 ECE 单数指标 | **PASS** | 已核 | 未输出孤立 ECE 单数 |

## 附：真实 LLM（`deepseek-chat`）vs `rule-judge-v1` 同样本对照（n=120，seed=42）

> 采样：6 类单因各 10 条（60）+ 双因复合（20）+ 三因复合（10）+ 3 类 holdout 各 10 条（30），来源 `data/llm_benchmark_stats.json`。

| 指标 | `rule-judge-v1` | `deepseek-chat` |
|---|---:|---:|
| L2 Precision | **97.59%** (`81/83`) | 88.06% (`59/67`) |
| L2 Recall | **90.00%** (`81/90`) | 65.56% (`59/90`) |
| 弃权率 | 30.83% | 44.17% |
| 单因 Exact (`n=60`) | **88.33%** | 56.67% |
| 双因 Avg Set F1 (`n=20`) | **0.7833** | 0.6834 |
| 三因 Avg Set F1 (`n=10`) | **0.6700** | 0.4600 |
| Holdout 弃权率 (`n=30`) | **93.33%** | 73.33% |
| tokens per residual | 169.21 | **905.92** |
| tokens per resolved | 244.64 | **1622.55** |
| P95 延迟 | **0.0058s** | **1.6189s** |
| 估算成本（per residual / per resolved） | ¥0 | **¥0.00218 / ¥0.00390**（总计 `¥0.2616`） |

- **逐笔胜负与强弱结论**：LLM 胜规则 `2` 笔｜规则胜 LLM `32` 笔。规则在精确日期偏移（`cross_day`）、整数分算术、Holdout 守底线、成本与延迟（快 ~280 倍）上全面领先；DeepSeek 在 2 笔规则硬阈值漏判的边界/复合单（含 1 笔双因 `duplicate_charge + installment_fee`）上反超规则，验证了「确定性规则主干 + LLM 仅兜底规则弃权疑难单」的架构合理性。
