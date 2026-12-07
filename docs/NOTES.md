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