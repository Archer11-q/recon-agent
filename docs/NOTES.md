# NOTES

## D13 · Decimal vs float（payments 全量求和）

- 数据：`data/raw/olist_order_payments_dataset.csv` → `payment_value`，103886 行
- 命令：`python -m pipeline.amount_precision`
- Decimal 精确求和：16008872.12
- float 朴素累加：16008872.119998764，差 -0.000001236（相对 7.72e-14）
- float64 交给 pandas 求和：16008872.120000001，差 +1e-9（相对 6.25e-17）

结论：全量求和的误差量级低（1e-6 元以下），聚合值"看起来一样"；但三点不能忽略——

1. `float_sum == decimal_sum` 为 False，等值判断直接失效；
2. 朴素累加（-1.2e-6）与 pandas 求和（+1e-9）结果不同，同一份数据两次求和会得到不同答案，取决于累加顺序/算法；
3. 逐笔层面 0.1 + 0.2 = 0.30000000000000004，判"金额相等"时必然错。

所以：金额读取即转 Decimal，比较用精确相等，不用 `abs(a-b) < 0.01` 这种容差兜底。

## D22 · 消除率初测（全量预匹配）

- 命令：`python -m pipeline.prematch` → `data/prematch_stats.json`
- 结果：总数 99441，对平 97627，残差 1814，**消除率 98.18%**
- 判据对照：消除率 ≥85%**通过**，且高于目标值 90%；残差规模 1.82% ≤10% **通过**
- 归因分布：`gap_no_items` 775 / `gap_no_payment` 1 / `amount_mismatch` 303 / `time_out_of_window` 735 / `ledger_*` 0
- R1 是否触发：**否**。98.18% 已过线，不做时间窗放宽或样本缩小；时间窗 3 天、金额容差 1 分的取值依据见
  `docs/prematch_rules.md §4`（±0 天 81.38% / ±1 天 93.55% / ±3 天 97.90% / ±7 天 98.59%）
- 口径提醒：本数字建立在“凭证账与支付账同源派生、尚无注入”的基线上。D25 注入后重跑，注入样本**不应该**被消掉，消除率会下降，届时以新的
  `prematch_stats.json` 为准

## D23 · 假对平抽查（R2）

- 命令：`python -m pipeline.audit_matched` → `docs/false_match_audit.md`
- 抽样方式：先用 `prematch_stats.json` 里的纯随机 20 条（seed=42）看过一遍，四类风险样本**一条都没抽到**——风险特征在总体里占比只有 0.47%~4.7%。改为分层抽样：作废单 5 / 差1分 5 / 延迟贴上限 5 / 多笔支付 5。
- 分层命中（P3 接入前快照）：`status_void` 461 笔中抽 5；`cent_boundary` 271 抽 5；`delay_at_limit` 1478 抽 5；`multi_payment` 2909 抽 5。
- 自动可疑点：**461 笔订单状态为 canceled/unavailable，但金额一致、延迟 0，被判成对平**。比例 461/97627 = 0.47%，低于 R2 的 1% 阈值（>976 笔才报警），但已占掉风险预算的一半。Olist 无退款表，无法判断这些作废单是否已退款，所以这 5 条只能判「存疑」，不能判「假对平」。
- **高风险发现**：D25 注入的「订单作废」类是 `order_status 改 canceled、保留支付`，金额与时间都不变，会被当前规则判成对平——**注入样本永远进不了残差集**，D25 之后消除率会虚高，W2 的注入判据等于白做。
  - 修法：预匹配加前置 P3「order_status ∈ {canceled, unavailable} 不判对平」，reason 记 `status_void`。
  - 影响估算：对平 97627→97166，残差 1814→2275，消除率 98.18%→97.71%（仍 ≥85%，判据不破）。
- 方法论：20 条样本 0 命中时 95% 置信上界约 15%，只能发现**系统性**问题；要证明假对平率 <1% 需样本量 ≥300。
- **风险修复**：
  - P3 已接入：`configs/prematch.yaml` 加 `preconditions.exclude_status: [canceled, unavailable]`，`prematch.py` 在前置段判定并归因 `status_void`，规则表 §2 已加 P3 行、§3 加枚举值。
  - 重跑结果：对平 97166，残差 2275，**消除率 97.71%**（判据 ≥85% 仍过，目标 90% 仍过）；`status_void` 467 笔全部进残差。
  - 467 的来源：被消掉的 461 笔 + 本来就因金额/时间进残差的 6 笔（P3 在金额之前，归因会从 `amount_mismatch`/`time_out_of_window` 转移到 `status_void`，所以那两个计数从 303/735 变成 301/731）。
  - 复核：重跑 `audit_matched` 后 `status_void` 全量为 **0**，抽样里再无作废单；`docs/false_match_audit.md` 的 20 条结论已填：20 条全部真对平（5 条差1分判"容差内"、5 条延迟 3 天判"窗口内"、5 条组合支付、5 条无风险特征），假对平 0。
  - 注意：D22 记录的 98.18% 已被本日 97.71% 取代，后续对外报数一律用 97.71%。