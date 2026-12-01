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