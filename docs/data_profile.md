# 原始数据探查（自动生成，勿手改）

- 生成命令：`python -m pipeline.profile_raw`
- 环境：Python 3.14.4 / pandas 3.1.1
- 数据目录：`data/raw/`
- 表数：9

## 汇总

| 文件 | 行数 | 列数 | 候选键 | 候选键唯一 | 候选键重复行数 | 含空值列数 |
|---|---|---|---|---|---|---|
| olist_customers_dataset.csv | 99441 | 5 | customer_id | 是 | 0 | 0 |
| olist_geolocation_dataset.csv | 1000163 | 5 | 无 | — | — | 0 |
| olist_order_items_dataset.csv | 112650 | 7 | order_id + order_item_id | 是 | 0 | 0 |
| olist_order_payments_dataset.csv | 103886 | 5 | order_id + payment_sequential | 是 | 0 | 0 |
| olist_order_reviews_dataset.csv | 99224 | 7 | 无 | — | — | 2 |
| olist_orders_dataset.csv | 99441 | 8 | order_id | 是 | 0 | 3 |
| olist_products_dataset.csv | 32951 | 9 | product_id | 是 | 0 | 8 |
| olist_sellers_dataset.csv | 3095 | 4 | seller_id | 是 | 0 | 0 |
| product_category_name_translation.csv | 71 | 2 | product_category_name | 是 | 0 | 0 |

## 逐表字段

### olist_customers_dataset.csv

- 行数：99441 · 列数：5 · 候选键：customer_id

| 列名 | dtype | 非空数 | 空值数 | 空值率 |
|---|---|---|---|---|
| customer_id | str | 99441 | 0 | 0.00% |
| customer_unique_id | str | 99441 | 0 | 0.00% |
| customer_zip_code_prefix | int64 | 99441 | 0 | 0.00% |
| customer_city | str | 99441 | 0 | 0.00% |
| customer_state | str | 99441 | 0 | 0.00% |

### olist_geolocation_dataset.csv

- 行数：1000163 · 列数：5 · 候选键：无

| 列名 | dtype | 非空数 | 空值数 | 空值率 |
|---|---|---|---|---|
| geolocation_zip_code_prefix | int64 | 1000163 | 0 | 0.00% |
| geolocation_lat | float64 | 1000163 | 0 | 0.00% |
| geolocation_lng | float64 | 1000163 | 0 | 0.00% |
| geolocation_city | str | 1000163 | 0 | 0.00% |
| geolocation_state | str | 1000163 | 0 | 0.00% |

### olist_order_items_dataset.csv

- 行数：112650 · 列数：7 · 候选键：order_id + order_item_id

| 列名 | dtype | 非空数 | 空值数 | 空值率 |
|---|---|---|---|---|
| order_id | str | 112650 | 0 | 0.00% |
| order_item_id | int64 | 112650 | 0 | 0.00% |
| product_id | str | 112650 | 0 | 0.00% |
| seller_id | str | 112650 | 0 | 0.00% |
| shipping_limit_date | str | 112650 | 0 | 0.00% |
| price | float64 | 112650 | 0 | 0.00% |
| freight_value | float64 | 112650 | 0 | 0.00% |

### olist_order_payments_dataset.csv

- 行数：103886 · 列数：5 · 候选键：order_id + payment_sequential

| 列名 | dtype | 非空数 | 空值数 | 空值率 |
|---|---|---|---|---|
| order_id | str | 103886 | 0 | 0.00% |
| payment_sequential | int64 | 103886 | 0 | 0.00% |
| payment_type | str | 103886 | 0 | 0.00% |
| payment_installments | int64 | 103886 | 0 | 0.00% |
| payment_value | float64 | 103886 | 0 | 0.00% |

### olist_order_reviews_dataset.csv

- 行数：99224 · 列数：7 · 候选键：无

| 列名 | dtype | 非空数 | 空值数 | 空值率 |
|---|---|---|---|---|
| review_id | str | 99224 | 0 | 0.00% |
| order_id | str | 99224 | 0 | 0.00% |
| review_score | int64 | 99224 | 0 | 0.00% |
| review_comment_title | str | 11568 | 87656 | 88.34% |
| review_comment_message | str | 40977 | 58247 | 58.70% |
| review_creation_date | str | 99224 | 0 | 0.00% |
| review_answer_timestamp | str | 99224 | 0 | 0.00% |

### olist_orders_dataset.csv

- 行数：99441 · 列数：8 · 候选键：order_id

| 列名 | dtype | 非空数 | 空值数 | 空值率 |
|---|---|---|---|---|
| order_id | str | 99441 | 0 | 0.00% |
| customer_id | str | 99441 | 0 | 0.00% |
| order_status | str | 99441 | 0 | 0.00% |
| order_purchase_timestamp | str | 99441 | 0 | 0.00% |
| order_approved_at | str | 99281 | 160 | 0.16% |
| order_delivered_carrier_date | str | 97658 | 1783 | 1.79% |
| order_delivered_customer_date | str | 96476 | 2965 | 2.98% |
| order_estimated_delivery_date | str | 99441 | 0 | 0.00% |

### olist_products_dataset.csv

- 行数：32951 · 列数：9 · 候选键：product_id

| 列名 | dtype | 非空数 | 空值数 | 空值率 |
|---|---|---|---|---|
| product_id | str | 32951 | 0 | 0.00% |
| product_category_name | str | 32341 | 610 | 1.85% |
| product_name_lenght | float64 | 32341 | 610 | 1.85% |
| product_description_lenght | float64 | 32341 | 610 | 1.85% |
| product_photos_qty | float64 | 32341 | 610 | 1.85% |
| product_weight_g | float64 | 32949 | 2 | 0.01% |
| product_length_cm | float64 | 32949 | 2 | 0.01% |
| product_height_cm | float64 | 32949 | 2 | 0.01% |
| product_width_cm | float64 | 32949 | 2 | 0.01% |

### olist_sellers_dataset.csv

- 行数：3095 · 列数：4 · 候选键：seller_id

| 列名 | dtype | 非空数 | 空值数 | 空值率 |
|---|---|---|---|---|
| seller_id | str | 3095 | 0 | 0.00% |
| seller_zip_code_prefix | int64 | 3095 | 0 | 0.00% |
| seller_city | str | 3095 | 0 | 0.00% |
| seller_state | str | 3095 | 0 | 0.00% |

### product_category_name_translation.csv

- 行数：71 · 列数：2 · 候选键：product_category_name

| 列名 | dtype | 非空数 | 空值数 | 空值率 |
|---|---|---|---|---|
| product_category_name | str | 71 | 0 | 0.00% |
| product_category_name_english | str | 71 | 0 | 0.00% |
