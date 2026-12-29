# 支付对账数据来源与分级（v1.0 定稿）

> 状态：定稿。④字段映射见 §3；⑤注入清单（`seed=42`，共 809 笔）`MANIFEST.sha256` 为 `7f9cd75f2c522a6df2bc78cfb619581762c987c030aa42ccd2ae621fe34ef8fe`，同 seed 逐字节可复现。


## 1. 总声明
- ① 来源：Kaggle「Brazilian E-Commerce Public Dataset by Olist」 https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce
- ① 获取日期：2026-11-28
- ② 许可证：CC BY-NC-SA 4.0（非商用）。不得声称本项目用于任何商业场景。
- ③ 行数 / 字段清单：见 `docs/data_profile.md`，由 `python -m pipeline.profile_raw` 生成，本文件不复写数字。
- 数据底本：`data/raw/` 下 9 个 CSV 为唯一底本；`data/` 除本文件外不入库。


三句必须如实写的话（设计文档 §5.2，不改写）：

1. 订单账与支付账是真实数据，但它们不是真实的对账关系——Olist 里这两张表本来就是一体的，把它当"两方账"是域映射，不是事实。
2. 凭证账完全是派生的，它的分布是人为设计的，不代表任何真实财务系统。
3. 数据集为巴西电商场景（BRL 计价），与本地的对账业务形态不同，只借结构与分布，不借业务含义。

## 2. 按表分级

| 表 | 等级 | 用途 | ④ 字段映射 | ⑤ 注入 | ⑥ 已知失真 |
|---|---|---|---|---|---|
| olist_orders_dataset.csv | T1 真实 | 订单账主表 | 见 §3 | 不适用（原始数据） | 真实数据；与 payments 本属同一数据源，当"两方账"用是域映射；部分时间列有空值 |
| olist_order_items_dataset.csv | T1 真实 | 订单应收额 = Σ(price) + Σ(freight) | 见 §3 | 不适用 | 真实数据；存在无 items 明细的订单 |
| olist_order_payments_dataset.csv | T1 真实 | 支付账唯一来源，一行一笔支付；实收额 = Σ(payment_value) | 见 §3 | 不适用 | 真实数据；一笔订单可多行（payment_sequential 复合键）；`not_defined` 支付方式 3 行，按原值保留不改写 |
| olist_customers_dataset.csv | T1 真实 | 客户维度（报告只显示 ID hash 前 8 位） | 见 §3 | 不适用 | 真实数据；customer_id 按订单唯一，customer_unique_id 才对应一个人 |
| olist_sellers_dataset.csv | T1 真实 | 卖家维度（可选） | 见 §3 | 不适用 | 真实数据 |
| olist_products_dataset.csv | T1 真实 | 品类维度（可选，用于分层统计） | 见 §3 | 不适用 | 真实数据；品类名存在空值 |
| olist_order_reviews_dataset.csv | T1 真实 | 不使用：与对账无关 | — | — | 真实数据，仅存档 |
| olist_geolocation_dataset.csv | T1 真实 | 不使用：58MB、无主键、与金额无关 | — | — | 真实数据，仅存档 |
| product_category_name_translation.csv | T1 真实 | 品类名映射（可选） | — | — | 真实数据 |
| order_items | T2 派生 | **订单行表，应收额唯一真源**：一行一件商品（price / freight / 件号） | 见 §3 | 不适用（派生自 CSV） | 只做金额 Decimal→分；行数与原 CSV 一致（112650）；注入不改这张表 |
| payment_lines | T2 派生 | **支付行表，支付账唯一真源**：一行一笔支付（含 sequential / 方式 / 期数 / 金额 / 支付日） | 见 §3 | injector 会改（组合支付拆行、重复扣款加行） | 派生规则只有两条：金额 Decimal→分、支付日按订单代理时间挂到每行；行数与原 CSV 一致（103886） |
| gl_ledger | T2 派生 | 凭证账 | 见 §3 | 不适用 | 全量派生：入账日 = 支付日 + 1 天（period_days），金额 = 实收（fee_rate = 0）；分布完全由派生规则决定，不代表任何真实财务系统 |
| batch_meta | T2 派生 | 按日批次号与汇总 | 见 §3 | 不适用 | 按入账日聚合派生：批次号 GL-YYYYMMDD，金额为当日入账合计；"批次"是构造概念，不是真实批次 |
| refunds | T3 注入 | 退款记录 | 见 §3 | `injector/generate.py`（`seed=42`，`MANIFEST.sha256=7f9cd75f…`） | Olist 无退款表，全部合成 |


## 3. 字段映射（三账口径）

| 账 | 源表 | 主键 | 金额字段（Decimal） | 时间字段 | 连接键 | 等级 |
|---|---|---|---|---|---|---|
| 订单行 order_items | order_items | order_id + order_item_id | 每行 price / freight（转分） | — | order_id | 数据 T1 |
| 订单账 orders（视图） | order_items 按 order_id 聚合 + orders 主表 | order_id（一单一行） | 应收额 = Σ(price_cents) + Σ(freight_cents) | 订单日 = order_purchase_timestamp | order_id | T1 真实 / 金额 T2 派生 |
| 支付行 payment_lines | order_payments | order_id + payment_sequential | 每行 payment_value（转分） | 支付日 = orders.order_approved_at，空则回退 order_purchase_timestamp（代理字段） | order_id | 数据 T1 / 时间字段 T2 代理 |
| 支付账 payments（视图） | payment_lines 按 order_id 聚合 | order_id（一单一行） | 实收额 = Σ(value_cents)；n_payments = 行数 | pay_date 取该单支付行的 min | order_id | T2 派生视图（不是独立数据源） |
| 凭证账 gl_ledger | 由支付账派生 | order_id + entry_date（按 order 级聚合后派生，一单一行凭证） | 入账额 = 实收额 × (1 − fee_rate_base)，fee_rate_base 基准取 0 | 入账日 = 支付日 + period_days（基准 T+1，参数进 config） | order_id | T2 派生 |
| batch_meta | 由 gl_ledger 按日聚合 | batch_id = GL-YYYYMMDD | 当日笔数、当日入账额合计 | 入账日 | — | T2 派生 |
| refunds | 注入器生成 | refund_id | refund_amount | refund_date | order_id | T3 注入 |

### 3.1 口径细节

1. 金额全程 Decimal：读取时字符串直接转 Decimal，不做 float 中间态；汇总从 Decimal("0.00") 起算。
2. 支付账"一笔订单多行"是常态：必须 Σ(payment_value) 后才能与订单应收比较；payment_sequential 只做主键组成，不进金额。
3. 应收额缺失是真实数据自带（部分订单无 items 明细）：聚合结果左连接回 orders，缺失标 gap，不计入残差分子。
4. 支付日无原生列 —— payments 只有（order_id, payment_sequential, payment_type, payment_installments, payment_value）五列。故支付日取 orders.order_approved_at；该列存在空值160 条（0.16%），空则回退 order_purchase_timestamp，回退条数必须在体检报告里报数。
5. 手续费只出现在注入侧：基准派生 fee_rate_base = 0。若基准就扣费，凭证侧恒小于实收，全量单都会判成差异、消除率会掉到 0；注入"分期手续费"时取 fee_rate = 2.5%，差值即注入差异。
6. 时间窗约束（D19 前置）：跨日切单注入是"入账日 − 1 天"，若预匹配时间窗取 ±3 天，这 1 天偏移会被当"对平"吞掉、注入不产生残差。D19 定参数时必须让这类单真的流入残差集，或改由 batch_meta 日汇总暴露。

7. **`payments.parquet` 是支付账的汇总视图，不是支付账本身**：真源是 `payment_lines.parquet`（一行一笔支付）。
   - 口径分工：预匹配这类「只看总额」的消费者读视图；`get_payments` 这类要明细的读行表。
   - 单一派生点：两张表都由 `pipeline.build.build_received()` 生成，注入器改完行表后调用同一个函数重算，不手改聚合列。
   - 支付日挂在每一行上（来自 orders 的代理时间），所以视图可以完全由行表派生；无支付的订单没有支付日。
8. **订单账同理**：`orders.receivable_cents` 由 `order_items.parquet` 聚合派生（D33），`get_items_total` 只认行表，
   不许拿订单账应收额兜底——否则"无明细"这条证据会被抹掉，工具也就退化成 `get_order` 的复述。

### 3.2 派生参数与产物（已落地）

| 参数 | 值 | 说明 |
|---|---|---|
| period_days | 1 | 入账日 = 支付日 + 1 天，`--period-days` 可覆盖 |
| fee_rate_base | 0 | 凭证金额 = 实收 × (1 − fee_rate)；注入"分期手续费"时才取 2.5% |
| batch_id | GL-YYYYMMDD | 由入账日生成 |

产物（`python -m pipeline.build`）：`data/orders.parquet`、`data/order_items.parquet`、`data/payment_lines.parquet`、`data/payments.parquet`、`data/gl_ledger.parquet`、`data/batch_meta.parquet`。金额一律 int64 分，`has_items` / `has_payment` 标 gap。

> **口径（D32 起定死）**：`payments.parquet` 是支付账的**汇总视图**，不是支付账本身——一行一单（`received_cents` / `n_payments` / `pay_date`），由 `payment_lines.parquet` 按 `order_id` 聚合派生。
> 真源是 `payment_lines.parquet`（一行一笔支付）。任何"支付明细"（支付方式、分期期数、每行金额、组合支付的拆行）只能查行表；
> 预匹配这类"只看总额"的消费者才读视图。两张表都由 `pipeline.build.build_received()` 生成，不存在第二套聚合逻辑。

## 4. 六项自检

| 项 | 落点 | 状态 |
|---|---|---|
| ① 来源 URL + 获取日期 | §1 | 已填 |
| ② 许可证 | §1 | 已填（CC BY-NC-SA 4.0） |
| ③ 行数 / 字段清单 | §1 → `docs/data_profile.md` | 已填（生成命令可复现） |
| ④ 字段映射 | §3 + §3.1 + §3.2 | 已填 |
| ⑤ 注入脚本路径 + seed + manifest 哈希 | §2 `refunds` 行 | 已填（`seed=42`，`7f9cd75f…`） |
| ⑥ 已知失真 | §1 三句话 + §2 逐表 | 已填 |
