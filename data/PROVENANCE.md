# 支付对账数据来源与分级（v1.0 初稿）

> 状态：初稿。④字段映射待 D10 三账映射定稿；⑤注入清单待 D25 注入器落地。未填项写明待补齐节点，不留空白。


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
| olist_orders_dataset.csv | T1 真实 | 订单账主表 | 待 D10 | 不适用（原始数据） | 真实数据；与 payments 本属同一数据源，当"两方账"用是域映射；部分时间列有空值 |
| olist_order_items_dataset.csv | T1 真实 | 订单应收额 = Σ(price) + Σ(freight) | 待 D10 | 不适用 | 真实数据；存在无 items 明细的订单 |
| olist_order_payments_dataset.csv | T1 真实 | 支付账主表，实收额 = Σ(payment_value) | 待 D10 | 不适用 | 真实数据；一笔订单可多行（payment_sequential 复合键） |
| olist_customers_dataset.csv | T1 真实 | 客户维度（报告只显示 ID hash 前 8 位） | 待 D10 | 不适用 | 真实数据；customer_id 按订单唯一，customer_unique_id 才对应一个人 |
| olist_sellers_dataset.csv | T1 真实 | 卖家维度（可选） | 待 D10 | 不适用 | 真实数据 |
| olist_products_dataset.csv | T1 真实 | 品类维度（可选，用于分层统计） | 待 D10 | 不适用 | 真实数据；品类名存在空值 |
| olist_order_reviews_dataset.csv | T1 真实 | 不使用：与对账无关 | — | — | 真实数据，仅存档 |
| olist_geolocation_dataset.csv | T1 真实 | 不使用：58MB、无主键、与金额无关 | — | — | 真实数据，仅存档 |
| product_category_name_translation.csv | T1 真实 | 品类名映射（可选） | — | — | 真实数据 |
| gl_ledger | T2 派生 | 凭证账 | 入账日 = 支付日 + 账期；金额 = 实收 − 手续费 | 不适用 | 待 D14–D15 |
| batch_meta | T2 派生 | 按日批次号与汇总 | 按日聚合派生 | 不适用 | 待 D15 |
| refunds | T3 注入 | 退款记录 | — | 待 D25 | Olist 无退款表，全部合成 |