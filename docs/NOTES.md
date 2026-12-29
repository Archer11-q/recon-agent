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

## D25 · 消除率网格调优（时间窗 × 容差）

- 命令：`python -m pipeline.prematch_grid` → `docs/prematch_grid.md` + `data/prematch_grid.json`
- 网格：window ∈ [0,1,2,3,5,7] × tol ∈ [0,1,2]，18 组，每组复用 `prematch.classify` 只换参数
- 消除率：0 天 **80.99%** → 1 天 93.10% → 2 天 95.96% → 3 天 97.44%（tol=0）/ **97.71%**（tol=1）→ 5 天 98.35% → 7 天 98.40%
- 盲区侧同看：
  - 容差 0→1 分：靠容差对平的单 0 → **271 笔**（占对平 0.28%），这些是假对平的直接候选
  - 窗口 3→5 天：多出 **637 笔**「延迟 4–5 天」的单进入对平，消除率只 +0.64pp
- R1 判定：**不触发**。3 天/1 分已 97.71%，高于 85% 判据与 90% 目标；放宽到 ±5 天的边际收益太小，代价是把长尾延迟全部纳入对平 → 按"宁可消除率低也不制造盲区"维持现值
- 选点：`window=3, tol=1`（config 不改）
- 待后续验证：271 笔"靠容差对平"里到底有没有真差异，等 D26–D28 注入器落地后，用注入样本反过来标定容差 1 分是否安全

## D32 · 证据源工具层①（get_order / get_payments）

- 命令：`python -m pipeline.build` → `python -m injector.generate --seed 42` → `pytest -q`
- 新增 `tools/`：`schema.py`（入参/出参 JSON Schema）、`sources.py`（两个工具 + gap 语义）、
  `registry.py`（元数据 + 唯一调用边界）
- 工具口径：
  - 成本等级都标 `low`，写在 `Tool.cost_level`，D33 的排序直接读
  - 数据缺失 → `{"status":"gap","reason":"row_missing|table_missing|field_missing","what_is_missing":...}`，**不抛异常**
  - 参数填错 → `{"status":"error","reason":"invalid_arguments","detail":...}`；gap 与 error 必须分开：
    缺口进置信度（模型不该重试），填错该换参数重试
  - 入参只允许 `order_id`，pattern 锁成 32 位小写十六进制，`additionalProperties: false`（防模型自己加参数）
- 判据对照：每工具 ≥3 条 pytest（正常 / gap / 非法参数）→ 实际 `tests/test_tools.py` **15 条**；
  拔掉 parquet 返回 gap 而不是异常，全部工具不依赖 Agent 层就能单测
- 数据底座改动（影响以后每一类注入）：
  - 新增 `data/payment_lines.parquet`（**103886 行 = 原 CSV 行数**），是支付账的唯一真源
  - `payments.parquet` 降级为汇总视图：由 `pipeline.build.build_received()` 从行表 groupby 派生，
    全仓对支付 CSV 只读一遍
- 踩过的坑（按严重程度）：
  1. **手改聚合列会被覆盖**：第一版沿用旧写法直接改 `payments.received_cents`，随后的
     `refresh_payments()` 把它冲掉 → 100 条 `refund_not_posted` 注入全部消失，残差 3084→2984、
     `amount_mismatch` 581→423。规则：任何改支付额的注入只能改 `payment_lines`
  2. **退款要记成负数行**：`payment_type = refund`、金额为负，行表合计仍等于"实收"，
     Agent 在 `get_payments` 里能直接看到退款流水（`+22980 / −6894`）
  3. **组合支付必须真拆行**：只在 `n_payments` 上 +1 的话，`get_payments` 只返回 1 行，模型无从归因——
     这就是 D32 前必须先补行表的原因
  4. **无支付的单没有支付日**：`pay_date` 挂在支付行上，没支付就没有日期 →
     `docs/build_check.md` 支付账时间下界 2016-09-15 → 2016-10-04（金额、行数、对平率不变）
- 数字：基线 97166 / 2275 / **97.71%**；注入 96357 / 3084 / **96.90%**；归因分布逐项不变；
  `MANIFEST.sha256` 逐字节不变（`7f9cd75f…`）
- 单测：26 → **42 passed**（+15 工具层、+1 条「行表合计 == 汇总视图」不变式）
- 遗留：`pipeline/check.py` 的 `load_max_installments()` 仍直接读原始支付 CSV 算分期，
  D33 五工具联测后可改成从 `payment_lines` 聚合，届时支付 CSV 只剩 `build_payment_lines()` 一个读点

## D33 · 证据源工具层②（items / refunds / batch_meta）

- 命令：`python -m pipeline.build` → `python -m injector.generate --seed 42` → `pytest -q`
- 新增 `data/order_items.parquet`（**112650 行，一行一件商品**）：订单应收额的唯一真源，
  `orders.receivable_cents` 改为由它 groupby 派生（和 payment_lines → payments 同一个套路）
- 三个新工具（成本等级进 registry 元数据）：
  - `get_items_total`（mid）→ Σ price / Σ freight / 件数；无明细 → `row_missing`，**不许拿订单账应收额兜底**
  - `get_refunds`（mid）→ 退款记录与合计；基线没有退款表（Olist 无退款数据）→ `table_missing`，
    空表或该单无退款 → `row_missing`
  - `get_batch_meta`（high，**入参是 `date` 不是 order_id**）→ 按 `GL-YYYYMMDD` 查当日批次号与汇总；
    该日无批次 → `row_missing`
- `COST_RANK = {low: 1, mid: 2, high: 3}` 进 registry：D34 排序直接查表，不在调用点写 if
- 判据对照：5 个工具 pytest 全绿 → 实际 **61 passed**（`test_tools` 33 条）；
  每个工具都覆盖 正常 / gap / 缺表 / 非法参数，且"五工具同一份快照联测"单独一条
- 失败语义逐行对 §6：查不到 → `row_missing`；表不存在 → `table_missing`；
  日期格式错 → `error(invalid_arguments)`，在 registry 边界层就挡掉，不落到工具里
- 数字：基线 97166 / 2275 / 97.71%；注入 96357 / 3084 / 96.90%；`MANIFEST.sha256` 逐字节不变
- 坑：`build_receivable` 改成吃行表后，`tests/test_build.py` 里 `pytest.raises` 那一处也调它，
  漏改会直接 `'PosixPath' object has no attribute 'groupby'`

## D34 · 诊断循环①（假设集 + 取证排序）

- 命令：`python -m pytest -q` → **90 passed**；`bash scripts/run_all.sh` 数据不变
- 新增 `agent/`：`hypotheses.py`（6 条假设 + 判定函数）、`scoring.py`（打分排序）、
  `configs/agent.yaml`（先验增益 / 归因桶 boost / 可得性折扣 / 判定门槛）
- 三态定义：`support` / `refute` / `unknown`。**gap 或字段缺失一律 unknown，不许当否定**——
  拿不到证据 ≠ 证伪，否则缺口越多反而越"确定"，弃权机制就废了
- 6 条假设各自落地（key 与 manifest 的 expected_reason 同名）：

  | key | 证据源 | 判定条件 |
  |---|---|---|
  | cross_day | get_payments | 入账日 − 支付日 ≠ 1 天 且 凭证金额 = 实收 |
  | combo_payment | get_payments | 支付行 > 1 且 Σ行 = 订单应收（容差 1 分） |
  | installment_fee | get_payments | 存在 installments > 1 且 (实收−凭证)/实收 ∈ [0.5%, 6%] |
  | refund_not_posted | get_refunds | 退款合计 > 0 且 凭证金额仍 = 实收 |
  | duplicate_charge | get_payments | 存在两行同额 且 实收 > 订单应收 |
  | order_void | get_order | 状态 ∈ {canceled, unavailable} 且 有支付 |

- 打分：`先验增益 × 可得性 / 成本等级`。三样分别来自 `agent.yaml` 的 prior_gain、
  该源的 gap 历史（gap 后乘 0.2）、`tools.registry.COST_RANK`。同分按 key 字典序，保证可复现
- 残差桶 boost（`reason_boost`）解决"排序恒定不变"：`status_void` ×5 抬订单作废、
  `ledger_offset_mismatch` ×3 抬跨日切单、`amount_mismatch` ×2 抬退款/重复扣款
- 真实数据验证（3084 条残差，各桶取 1 条）：
  - `status_void` → 首查 order_void ← get_order → **support**
  - `ledger_offset_mismatch` → 首查 cross_day ← get_payments → **support**
  - `ledger_amount_mismatch` → 首查 combo_payment ← get_payments → **support**
  - `amount_mismatch` → 首查 duplicate_charge ← get_payments → **refute**（剪枝就该剪它）
- 两个决定：
  1. **入账日不在 5 个证据源里**（`get_batch_meta` 按日查批、不按单），所以 cross_day 的
     `entry_date` 从残差行拿；没有为此新增第 6 个源（设计 §6 只定 5 个）
  2. **账期与作废状态从 `configs/prematch.yaml` 读**，agent.yaml 不复制一份，避免两边对不上
- 坑：`duplicate_charge` 的"时间接近"在支付日粒度上分辨不了（同单支付行共用 `pay_date`），
  判定只用"同额 + 超额"，并在 describe 里写明，不许假装有时间维度
- 遗留：`get_items_total` / `get_batch_meta` 目前没有任何假设引用（6 条只用 3 个源），
  等 D35 循环跑起来看是否补假设，或把它们留给 holdout / 系统故障演练

## D35 · 诊断循环②（循环主体，最小闭环）

- 命令：`python -m pytest -q` → **100 passed**；`python -m agent.loop --order-id <单号> --data data/injected`
- 实测（注入的跨日切单 `dc839b5e…`）**3 轮收敛**：第 1 轮 get_payments → cross_day=support、
  组合/分期/重复全 refute；第 2 轮 get_order → order_void=refute；第 3 轮 get_refunds → unknown（表缺失）
- 骨架**手写**不用 LangGraph：状态 4 个字段、动作 4 步，每步可单测；checkpoint 断点恢复是 W8 的活，
  届时把 step 搬进 StateGraph（state 已是 dataclass + 纯函数，平移不是重写）
- 一次取证喂多条假设：一次 get_payments 判 4 条，不是一条假设调一次工具
- 收口：有结论且剩余假设只能靠已试过的源判 → 结论；剩余清空无结论 → 弃权；源用尽 → 弃权；超步数 → 弃权
- 弃权必带三样：已排除项、已证实项（超步数时的当前进度）、缺哪份证据（gap 原文）
- 坑：`agent/__init__.py` 里 import `agent.loop` 会让 `python -m agent.loop` 触发 runpy 二次导入告警
- 遗留：只有步数刹车落地，token / 墙钟 / 无进展 / 字段非法→拒绝 四道在 D36 接

## D36 · 诊断循环③（终止条件四选一 + 四道刹车 + 6 类集成测试）

- 命令：`pytest -q` → **111 passed**（+4 `test_loop.py`、+7 `test_integration.py`）；`python -m agent.loop --order-id dc839b5e01c6cbfab1c06a366e70e9e6 --data data/injected`
- 三级出口与终止原因落地：`CONCLUSION`（`concluded` → L3）/ `ABSTAIN`（`all_refuted` / `sources_exhausted` / `max_steps` / `token_budget` / `wall_timeout` / `no_progress` → 人工）/ `REJECT`（`invalid_input` → 数据质量队列，`validate_row()` 在进入循环前拦截单号空、时间空/非法、负金额，不调任何证据源）
- 四道刹车阈值统一进 `configs/agent.yaml`：`max_steps: 6`、`max_tokens: 8000`、`max_wall_seconds: 30.0`、`no_progress_rounds: 2`；`run_episode()` 支持注入 `clock` / `token_counter` / `source_selector`，单测零 `sleep` 可确定性覆盖
- `render()` 与 `trace` 升级：通过 `scoring.score_all()` 每轮记录并打印打分、剩余/已排除假设、token 与耗时，出口显式打印 `stop_reason` 与去向，正常弃权与超限弃权不再混淆
- 判据对照：6 类主线假设端到端集成测试（真 `data/injected/` + 真工具层 + 真循环）+ 1 条 CLI 演化打印烟测，共 7 条全绿
- 踩过的坑：
  1. **退款未回写口径不一致**：D32 起支付账把退款记成负数行，`payments.received_cents` 已扣掉退款，未冲正表现为 `amount == received + refunded`；旧判定只查 `amount == received` 导致真实注入的 100 条 `refund_not_posted` 0/100 命中。已修复 `judge_refund_not_posted()` 兼容新旧口径（真实注入 100/100 命中）
  2. **分期手续费注入样本**：`inject_installment_fee` 只改 `gl_ledger.fee_cents` 与 `amount_cents`，未改 `payment_lines.installments`，100 条样本中仅 50 条原单自带 `installments > 1`；集成测试先挑带分期的注入单验证，W7 评估 recall 时需同步关注
  3. **无进展刹车在当前离线路径不触发**：默认 `next_source(ranked, tried=tried)` 已对源去重，该刹车当前作为防御护栏预埋，待 W6 接入 LLM 自主选源后真正拦截重复重试

## D37 · 循环收口①（转人工上下文 + 3 类必弃权验证 + holdout 预埋）

- 命令：`pytest -q` → **120 passed**（+5 `test_loop.py`、+4 `test_integration.py`）
- 转人工上下文结构化：`Episode.handoff_context()` 产出 `status` / `stop_reason` / `excluded`（带中文假设名）/ `confirmed_so_far` / `unknown` / `collected_evidence` / `missing_evidence` / `suggested_checks`；`render()` 弃权分支同步输出「已取证据」与「建议查」，对齐设计 §4.5
- 判据对照：3 个必弃权场景（证据永远缺口 `sources_exhausted` / 假设全否 `all_refuted` / 步数耗尽 `max_steps`）+ `no_progress` 无进展刹车 + 状态机枚举校验（`abstain` 为正常出口 ≠ `failed`）全部通过
- holdout 开放世界预埋：断言 `precision_truncation` / `fx_rounding` / `partial_refund` 均不在 `HYPOTHESIS_BY_KEY`（不泄露答案），同时在 `data/injected/` 中证据源均可查到真实数据且循环安全收口（弃权时上下文完整）；其中 `precision_truncation` 偶发落入 `installment_fee` 费率区间，留待 D39 开放世界评测如实记录
- 踩过的坑：
  1. `agent/loop.py` 里 `if not stop_reason:` 曾误缩进在 `while` 循环内，已移到循环外，确保步数耗尽分支语义准确
  2. `run_episode()` 已构造 `selector` 但循环体内仍调用旧 `next_source`，导致注入 `source_selector` 测无进展刹车时未生效；改为 `selector(ranked, tuple(tried))` 后解决

## D38 · 循环收口②（多因收敛 + 双因复合初测 + 单因 6 类 recall 初测）

- 命令：`python -m agent.eval_d38 --data data/injected --compound-sample 0` → `data/d38_recall_stats.json`；`pytest -q` → **122 passed**（+2 `test_integration.py`）
- **单因 6 类初测（600 条，来源 `data/d38_recall_stats.json`）**：总体 **recall = 545/600（90.83%）**、**exact match = 541/600（90.17%）**，高于 W4 ≥50% 判据，**不触发 R3**：
  - `combo_payment`：recall 100/100（100.0%）/ exact 100
  - `cross_day`：recall 100/100（100.0%）/ exact 98（2 笔原单自带多行支付叠加命中 `combo_payment`）
  - `duplicate_charge`：recall 95/100（95.0%）/ exact 95 / abstain 5
  - `installment_fee`：recall 50/100（50.0%）/ exact 50 / abstain 48 / wrong 2（原注入器未改支付期数）
  - `order_void`：recall 100/100（100.0%）/ exact 98
  - `refund_not_posted`：recall 100/100（100.0%）/ exact 100
- **双因复合初测（全量 60 条，来源 `data/d38_recall_stats.json`）**：**exact = 17/60（28.33%）**、**avg set F1 = 0.6028**；`cross_day + order_void`、`duplicate_charge + order_void` 等双因单稳定输出 2 个正确原因
- 口径分离验证：单因用 exact match、多因用 set F1，避免双因“2 中 1”直接归零；双因 exact 明显低于单因主因是条件互相掩盖（如 `cross_day` 要求 `amount == received` 被叠加的金额类差异破坏），符合设计 §4.6 / §7 复合故障分层预期
- 工程优化：`EvidenceSources` 增加可选 `cache: bool = False`（默认关闭，不破坏“拔表返 gap”语义），批量评测开启后 660 笔耗时从 ~32s 降至 ~2s
- 坑：复合单的真值分量在 `manifest.jsonl` 的 `params.components`（而非 `expected_reasons`，后者存的是预匹配归因桶）

## D39 · holdout 检出率初测 + 本地 JSONL trace 雏形

- 命令：`python -m agent.run --holdout --per-type 20 --seed 42 --trace data/holdout_traces.jsonl --out data/d39_holdout_stats.json`；`pytest -q` → **128 passed**（+6 `test_trace.py`）
- **holdout 60 条初测（3 类 × 20 条，seed=42，来源 `data/d39_holdout_stats.json`）**：
  - **总体检出率**：**60/60（100.0%）**；**总体弃权率**：**55/60（91.67%）**；误判 5 条，拒绝 0 条
  - `precision_truncation`：检出 20/20（100.0%）/ 弃权 15/20（75.0%）/ 误判 5（全部误套 `installment_fee`，因截断角分偶发落在 0.5%–6% 区间且原单自带分期）
  - `fx_rounding`：检出 20/20（100.0%）/ 弃权 20/20（100.0%）/ 误判 0
  - `partial_refund`：检出 20/20（100.0%）/ 弃权 20/20（100.0%）/ 误判 0
- **本地 JSONL trace 雏形（设计 §8.2 / §8.3）**：
  - `agent/loop.py` 每步 `trace` 补齐工具入参 `args`、返回状态 `tool_status` 与判定依据 `basis`（`verdict` + `fields` + `rule`）
  - 新增 `agent/trace.py`：展开 `run` / `step` / `tool_call` 三层 span，自动打 `gap` / `abstain` / `degraded` / `retry` 标签，`customer_id` 脱敏为 SHA-256 前 8 位，支持 `filter_runs_by_tag()` 与 `replay_run()` 事后重放
  - 新增 `agent/run.py`：统一 CLI 支持单笔 `--trace`、批量 `--holdout` 与 `--replay <jsonl> --tag abstain` 秒级定位重放

## D40 · 动作层①（幂等键唯一索引落库 + SQLite mock 账本）

- 命令：`pytest tests/test_actions.py -v`（7 passed）；`pytest -q` → **135 passed**（+7）
- 新增 `actions/`（L3 动作层）：
  - `actions/idempotency.py`：按设计 §6 构造 `idempotency_key = sha256(f"{diff_id}|{action_type}|{amount:.2f}|{target_ledger}")`（不含时间戳；金额以整数分输入、经 `Decimal(amount_cents) / Decimal(100)` 定长 `:.2f` 格式化，无 float 中间态），定义 `PendingAction` / `ActionResult` 与 `POST` / `REVERSE`
  - `actions/ledger.py`：单机 SQLite `MockLedger`，含 `ledger_accounts`（期初/当前余额分）与 `actions`（`idempotency_key TEXT NOT NULL UNIQUE` 唯一索引）；`execute()` 在单事务内先插唯一键再更新余额，捕获 `sqlite3.IntegrityError` 后回滚并原样返回上次落库结果且 `executed=False`；提供 `recompute_balance()` / `is_balanced()` 精确整数分账平重算
- 判据对照：同一笔 pending 动作连提 5 次，mock 账本入账次数恒为 1，第 1 次 `executed=True`、第 2–5 次 `executed=False`；关库重启新建实例重提同键仍 `executed=False`，证明靠 SQLite 唯一索引而非内存判重
- 选型口径：单机 CLI 无需独立数据库服务，`sqlite3` 零外部依赖且原生具备 ACID 事务与持久化唯一索引，SQL 封装在 `MockLedger` 内便于未来平滑替换 PostgreSQL

## D41 · 动作层②（§7.5 动作断言集 + 后置校验回滚 + 报告小节导出）

- 命令：`pytest tests/test_actions.py -v`（13 passed）；`pytest -q` → **141 passed**（+6）；`python -m actions.assertions --out data/d41_action_assertions.json`
- 新增与改动：
  - `actions/planner.py`：落地「诊断结论 → 动作方向/精确整数分金额/目标账本」唯一映射表（`installment_fee`/`combo_payment` → `POST gl_ledger`，`refund_not_posted` → `REVERSE gl_ledger`，`duplicate_charge`/`order_void` → `REVERSE payments`，`cross_day` 金额已平返回 `None`）
  - `actions/ledger.py` & `actions/idempotency.py`：`MockLedger.execute(..., expected_balance_cents=...)` 接入同事务内后置重算校验，不平则抛 `_PostCheckError` 触发 SQLite 事务回滚（余额与 `actions` 均还原，入账次数为 0），并在 `ActionResult.alert` 返回告警详情
  - `actions/assertions.py`：自动化实现 §7.5 四条断言（幂等 / 方向 100% / Decimal 误差=0 / 后置校验回滚告警），提供 `render_markdown_section()` 导出 W9 评测报告 §6「动作断言」Markdown 表格并支持 JSON 落盘（`data/d41_action_assertions.json`）
- 判据对照：四条断言全绿（4/4 PASS），已接入 `tests/test_actions.py` 随全量单测自动回归

## D42 · 动作层③（二次确认两段式 + 循环与动作层端到端回归，W5 收口）

- 命令：`pytest tests/test_actions.py tests/test_integration.py -v`（31 passed）；`pytest -q` → **146 passed**（+3 `test_actions.py`、+2 `test_integration.py`）
- 新增与改动：
  - `actions/ledger.py`：`actions` 表状态约束补齐 `rejected`，新增 `submit_pending()`（只落库不改余额）/ `list_pending()` / `confirm()`（同意则单事务 `pending → executed` + 后置账平校验，不平回滚；拒绝则 `pending → rejected` 且账本零变动；已处理键重复确认保持幂等 `executed=False`）
  - `actions/confirm.py`：封装 `run_two_phase()`（区分 `completed` / `partial_completed` / `rolled_back`）与人工确认 CLI `python -m actions.confirm`；审阅修复了盲审问题——`--key` 交互确认前必先打印含订单号、补记/冲正方向、Decimal 金额、目标账本、当前余额与诊断原因的明细卡片
  - `tests/test_integration.py`：补齐「真实 `data/injected/` 残差单 → 诊断循环 → `plan_action` → 两段式确认/拒绝 → 账平与 5 次幂等」端到端回归
- 判据对照：W4（诊断循环）与 W5（动作层：连提 5 次入账恒为 1 + 四条断言全过 + 二次确认两段式）判据全部达成

## D43 · run 状态机 + SQLite step 级 checkpoint 持久化

- 命令：`pytest tests/test_checkpoint.py -v`（5 passed）；`pytest -q` → **151 passed**（+5）
- 新增与改动：
  - `agent/loop.py`：`run_episode()` 增加可选每步回调 `on_step`，每轮取证与剪枝后吐出可序列化进度快照（`step` / `remaining` / `tried` / `availability` / `evidence` / `conclusions` / `excluded` / `missing` / `trace` / `tokens_used`）
  - `agent/checkpoint.py`：落地设计 §8.1 状态机 `pending → running → (succeeded | abstained | rejected | failed)`（`abstained`/`rejected` 均不判为 `failed`）；以自建 SQLite `RunStore`（`runs` 表）为唯一 source of truth，不引入额外框架双写打架；提供 `run_with_checkpoint()` / `run_batch_with_checkpoint()` 与 `list_recoverable()`
- 判据对照：批量跑残差单时每笔 `run_id = diff_id` 的状态与进度均持久落库可查；模拟中途强杀（`SystemExit` 不走 `except Exception`）关库重启后，`list_recoverable()` 精准识别 `running` 状态为待恢复且保留中断前已取证/已排除快照

## D44 · 断点续跑验收（checkpoint 续跑 + 恢复路径幂等校验 + 跨进程强杀测试）

- 命令：`pytest tests/test_checkpoint.py -v`（8 passed）；`pytest -q` → **154 passed**（+3）
- 新增与改动：
  - `agent/loop.py`：`run_episode()` 增加可选 `checkpoint` 参数，直接从快照还原 `remaining` / `tried` / `availability` / `evidence` / `conclusions` / `excluded` / `missing` / `trace` / `tokens_used`，跳过已试源从下一跳续跑；若中断发生在最后一跳刚写完 checkpoint 之后，直接收口不再重复调用任何工具
  - `actions/ledger.py`：新增只读查询 `get_action(idempotency_key)`，供恢复路径显式核查动作是否已落库
  - `agent/checkpoint.py`：新增 `resume_run()`（加载 `running` 快照续跑 + 恢复路径先按幂等键查 `MockLedger`，已执行返回 `executed=False` 不重复落账）与跨进程验收 CLI `python -m agent.checkpoint`（`--kill-after N` 触发 `os._exit(137)`，`--resume` 重启续跑）
- 判据对照：3 条 D44 验收测试全绿——① 第 2 跳后强杀重启只跑第 3 跳、零重复取证；② 动作已入账但未 `finish` 被杀，恢复查幂等键跳过重复落账、入账次数恒为 1；③ 真实双进程（`subprocess` 退出码 137 + 重启 `--resume`）跨进程 SQLite 续跑账平且无重复副作用
- 坑：`run_with_checkpoint()` 内部已绑定 `on_step`，单测里需自定义 `on_step` 模拟强杀时应直接调 `run_episode()`，避免 `multiple values for keyword argument 'on_step'`

## D45 · Langfuse 可观测接入与 `run > step > tool_call / llm_call` 调用树

- 命令：`pytest tests/test_trace.py -v`（10 passed）；`pytest -q` → **158 passed**（+4）
- 新增与改动：
  - `agent/trace.py`：`episode_to_spans()` 补齐 `span_type == "llm_call"` 子 span 与单步增量 `step_tokens`，使本地与云端统一具备 `run > step > tool_call / llm_call` 层级
  - `agent/observability.py`：新增 `LangfuseExporter`（兼容 Langfuse SDK v3/v4 与 v2，自动读取 `.env`/环境变量、客户 ID 8 位 hash 脱敏、末尾显式 `flush()`）与 `export_episode()`；未配 Langfuse key 时自动平滑降级：默认写缩进嵌套 dict 到 `data/langfuse_fallback.json`（`{run_id: run>steps>tool_call/llm_call}`，避免 `.jsonl` 横向单行难读），传 `.jsonl` 后缀时仍保持标准单行 JSONL 兼容 `load_trace()` / `--replay`
  - `agent/run.py`：单笔诊断新增 `--langfuse` 开关接入 `export_episode()`
  - `requirements.txt`：安装并锁定 `langfuse` 依赖（`uv pip install langfuse`）
- 判据对照：假 Langfuse client 离线单测 100% 校验三层调用树、每步 `usage_details` token、客户 ID 脱敏与 `flush()`；无 key 自动降级 `.json` 缩进 dict 与 `.jsonl` 均全绿

## D46 · 全链路打点补全与系统故障演练

- 命令：`pytest -q`（**162 passed**，+4 `test_trace.py`）；
  `python -m agent.run --fault-drill --disable-source get_payments --per-type 0 --trace data/d46_fault_drill_traces.jsonl --out data/d46_fault_drill_stats.json`；
  `python -m agent.run --replay data/d46_fault_drill_traces.jsonl --tag abstain --limit 2`
- 新增与改动：
  - `configs/agent.yaml` & `tools/sources.py`：新增 `disabled_sources: []`（默认空，基线零变化）；`EvidenceSources` 支持配置级拔源，命中禁用源时返回符合 `GAP_SCHEMA` 的 `gap("table_missing", ...)`，绝不抛异常
  - `agent/observability.py`：`llm_call` generation 透传 `metadata.tags`，弃权单 `root.output` 补齐 `handoff_context`，`episode_to_tree_dict()` 补齐 `source` / `basis`
  - `agent/trace.py`：`load_trace()` 统一兼容 `.jsonl` 与 D45 缩进 dict `.json` 降级文件，`replay_run()` 每轮输出 `step_tokens` / `elapsed_s` / 步级 `tags`
  - `agent/run.py`：新增 `--fault-drill` / `--disable-source` 系统故障演练对比模式，统计落盘 `data/d46_fault_drill_stats.json`
- **系统故障演练对比（600 条单因，seed=42，拔掉 `get_payments`，来源 `data/d46_fault_drill_stats.json`，W9 报告 §7.4「系统故障」行数据来源）**：

  | 场景 | 工程指标（崩溃数） | 质量指标（结论覆盖率） | 弃权率 | 说明 |
  |---|---|---|---|---|
  | 正常基线（`disabled=[]`） | **0 / 600** | 547 / 600（**91.17%**） | 53 / 600（**8.83%**） | `sources_exhausted` 53（分期 48 + 重复 5） |
  | 拔源故障（`disabled=[get_payments]`） | **0 / 600** | 200 / 600（**33.33%**） | 400 / 600（**66.67%**） | 依赖 `get_payments` 的 4 类（400 笔）100% 安全转弃权；不依赖的 `order_void`（100）与 `refund_not_posted`（100）仍 100% 正常收口 |
  | 变化量（故障 − 正常） | 0 | **−57.84 pp** | **+57.84 pp** | 「不崩」与「跑得好」分开报，符合设计 §7.4 |

- 判据对照：
  1. 全链路 `gap` / `abstain` / `retry` / `degraded` 标签补齐且离线单测全覆盖；`--replay --tag abstain` 在 1 秒内定位弃权单完整轨迹（每轮打分、工具入参/状态、token/耗时、判定依据、缺证据与建议查），同时兼容 `.jsonl` 与 `.json` 降级文件；
  2. 拔掉 `get_payments` 演练 600 笔 **0 崩溃**，弃权率由 8.83% 升至 66.67%，对比数字已固化落盘。

## D47 · 评测框架骨架（`eval.run` + 程序化四环节归因 + §7.7 九节报告）

- 命令：`pytest -q`（**169 passed**，+7 `test_eval.py`）；`python -m eval.run --sample 100` → `data/eval_report.md` + `data/eval_stats.json`
- 新增 `eval/`：
  - `eval/judge.py`：纯程序化判定器（单因 exact/recall、多因 set F1、holdout 期望弃权、自然残差独立分层不污染真值分母）；失败用例自动归因到四环节（`取证` / `判定` / `剪枝` / `动作`）；按附录 B 汇总 L2 `precision` / `recall` / `弃权率`（超时计弃权）与 `tokens per residual` / `tokens per resolved` / `P95` 延迟
  - `eval/report.py`：严格对齐设计文档 §7.7 的 0–9 节 Markdown 报告骨架（第 0 节自动记录 `seed` / `model` / `temperature` / `git commit` / `disabled_sources`，risk–coverage 与全局每万笔留 W9 占位）
  - `eval/run.py`：`python -m eval.run --sample 100`（按残差集真实分布抽样，`--sample 0` 支持全量）
- **100 条残差小样试跑结果（seed=42，来源 `data/eval_stats.json` & `data/eval_report.md`）**：
  - 样本分布：`single` 25 / `compound_double` 4 / `compound_triple` 1 / `holdout` 2 / `baseline_natural` 68
  - **L2 Precision**：**96.30%**（26/27）| **L2 Recall**：**86.67%**（26/30）| **残差弃权率**：**34.00%**（34/100）
  - 复合故障分层：单因素 exact 23/25（avg set F1 `0.9200`、弃权 `4.00%`）；双因素 exact 2/4（avg set F1 `0.6667`、弃权 `25.00%`）；三因素 0/1（弃权 `100.00%`）；holdout 2/2 弃权
  - 失败归因（共 5 条）：`取证` 0 / `判定` 0 / `剪枝` 5 / `动作` 0（2 条分期单缺分期字段、3 条复合单因条件互掩被剪枝）
  - 成本与延迟：`tokens per residual` = 158.2、`tokens per resolved` = 239.7、P95 延迟 `0.0068s`
- 判据对照：`python -m eval.run --sample 100` 一条命令跑通 100 条小样，产出 0–9 节报告骨架与按四环节归因的失败用例清单；7 条离线单测全绿。

## D48 · §7.8 作弊口径程序化自查 + 95% Wilson 置信区间（W8 代码收口）

- 命令：`pytest -q`（**173 passed**，+4 `test_eval.py`）；`python -m eval.run --sample 100` → `data/eval_report.md` + `data/eval_stats.json`
- 新增与改动：
  - `eval/audit.py`：实现 `wilson_ci(k, n)`（95% Wilson 置信区间，为小样本分层补区间）与 `audit_eval_stats()`（程序化逐条核验设计 §7.8《常见作弊口径自查表》全部 8 条红线：全局口径、超时计弃权、弃权率与 recall 同报、真实基底率、分层标 `n`、复合故障单列、多因用 set F1、不报孤立 ECE 单数）
  - `eval/report.py` & `eval/run.py`：报告第 3 节 L2 三指标附 95% Wilson 区间，报告末尾自动嵌入「§7.8 常见作弊口径自查表」，CLI 与 `eval_stats.json` 同步输出自查结果
- **100 条小样三指标初值与口径核验（seed=42，commit `f43d900`，来源 `data/eval_report.md`）**：
  - **L2 Precision**：**96.30%**（26/27，95% Wilson `[81.72%, 99.34%]`）
  - **L2 Recall**：**86.67%**（26/30，95% Wilson `[70.32%, 94.69%]`）
  - **残差弃权率**：**34.00%**（34/100，95% Wilson `[25.46%, 43.72%]`）
  - **§7.8 口径自查**：**8/8 PASS**
- 判据对照：小样三指标初值与 95% Wilson 区间齐备，8 条作弊红线程序化自查 8/8 PASS，离线单测覆盖正常全过与故意违规拦截（173 passed）；W8 项目代码里程碑收口。

## D49 · L1 预匹配盲区评测（§7.2 漏匹配率 / 假对平率 / 消除率终值定格）

- 命令：`pytest -q`（**177 passed**，+4 `test_prematch_eval.py`）；
  `python -m eval.prematch_eval --probe-n 200 --seed 42 --out data/d49_prematch_eval.json`；
  `python -m eval.run --sample 100`
- 新增与改动：
  - `eval/prematch_eval.py`：实现 §7.2 预匹配盲区评测器，构造 200 条严格落在 `configs/prematch.yaml` 合法阈值内的「应匹配」边界探针（精确一致 / 延迟 ±3 天 / 容差 ±1 分）测漏匹配率，同时核验全量 809 条 `manifest.jsonl` 注入真值与 200 条刚好越界 1 单位探针的假对平率；全部指标统一附 95% Wilson 置信区间，落盘 `data/d49_prematch_eval.json`
  - `eval/run.py` & `eval/report.py`：自动加载 `data/d49_prematch_eval.json` 回填报告第 2 节，替换“待 W9 回填”占位
- **L1 预匹配终值定格（seed=42，来源 `data/d49_prematch_eval.json`）**：
  - **基线消除率**：**97.71%**（`97166/99441`，95% Wilson `[97.62%, 97.80%]`）
  - **注入消除率**：**96.90%**（`96357/99441`，95% Wilson `[96.79%, 97.00%]`）
  - **预匹配漏匹配率**：**0.00%**（`0/200`，95% Wilson `[0.00%, 1.88%]`）
  - **注入假对平率**（分母 = `injected/matched.parquet` 总数）：**0.0000%**（`0/96357`，95% Wilson `[0.00%, 0.00%]`；809 条注入真值 100% 被拦进残差）
  - **越界探针假对平率**：**0.00%**（`0/200`，95% Wilson `[0.00%, 1.88%]`）
- 踩过的坑：`eval/__init__.py` 提前 import CLI 模块 `eval.prematch_eval` 会触发 `python -m` 的 `runpy` 二次导入 `RuntimeWarning`（同 D35 `agent/__init__.py` 坑），已从 `eval/__init__.py` 移除，CLI 零告警。
- 判据对照：L1 消除率 / 漏匹配率 / 假对平率三数字全部产出且分子分母与 95% Wilson 区间可追溯，报告第 2 节自动回填通过。

## D50 · 全量评测①（L2 全量 3084 条分层披露 + 复合故障四行分层表）

- 命令：`pytest -q`（**180 passed**，+3 `test_eval.py`）；
  `python -m eval.run --sample 0 --out-report data/eval_report_full.md --out-json data/eval_stats_full.json`
- 新增与改动：
  - `eval/judge.py`：新增 `is_long_tail_row()` 判定长尾特征（多笔支付 / 缺明细 / 缺支付 / 作废状态 / 超时间窗 / 复合或 holdout），`CaseResult.has_long_tail` 入库，`aggregate_metrics()` 新增 `by_long_tail` 分层聚合与工程指标 `crashes`
  - `eval/report.py` & `eval/run.py`：报告第 3 节补充「含/不含长尾特征」分层表（每层标 `n` 与 95% Wilson 区间），第 5 节复合故障四行表显式分列「崩溃数（工程）」与「结论覆盖 / Exact（单因）/ Avg Set F1（多因）/ 弃权率（质量）」并动态读入 `data/d46_fault_drill_stats.json`
- **全量 3084 条残差评测结果（seed=42，commit `a6d07f1`，来源 `data/eval_report_full.md` & `data/eval_stats_full.json`）**：
  - **L2 总体**：Precision **98.25%**（`616/627`，95% Wilson `[96.89%, 99.02%]`）| Recall **89.28%**（`616/690`，`[86.75%, 91.37%]`）| 残差弃权率 **39.33%**（`1213/3084`，`[37.62%, 41.07%]`）| §7.8 口径自查 **8/8 PASS**
  - **按是否含长尾特征分层**：
    - `含长尾特征`（`n = 2604`）：Precision **97.70%**（`468/479`，`[95.94%, 98.71%]`）| Recall **94.74%**（`468/494`，`[92.40%, 96.38%]`）| 弃权率 **33.83%**（`881/2604`）
    - `不含长尾特征`（`n = 480`）：Precision **100.00%**（`148/148`，`[97.47%, 100.00%]`）| Recall **75.51%**（`148/196`，`[69.04%, 81.00%]`）| 弃权率 **69.17%**（`332/480`，主要受 `installment_fee` 缺分期字段与基线 `amount_mismatch` 自然弃权拉高）
  - **复合故障四行分层表（单因 exact / 多因 set F1 分离、工程崩溃与质量覆盖分列）**：

    | 场景 | n | 崩溃（工程） | 结论覆盖（质量） | Exact（单因） | Avg Set F1（多因） | 弃权率 |
    |---|---:|---:|---:|---:|---:|---:|
    | 单因素 | 600 | **0** | 547/600（91.17%） | **541/600（90.17%）** | - | 8.83% |
    | 双因素 | 60 | **0** | 46/60（76.67%） | - | **0.6028** | 23.33% |
    | 三因素 | 30 | **0** | 25/30（83.33%） | - | **0.5367** | 16.67% |
    | 系统故障（拔源 `get_payments`） | 600 | **0** | 200/600（33.33%） | - | - | 66.67% |

  - **失败归因（共 141 条）**：取证 `0` / 判定 `13` / 剪枝 `128` / 动作 `0`；成本与延迟：`tokens per residual = 156.62`、`tokens per resolved = 258.16`、`P95 = 0.0053s`
- 判据对照：L2 全量指标 + 长尾分层表（标 `n` + Wilson 区间）+ 复合故障四行表全部产出，单因 exact match 与多因 set F1 分离，口径自查 8/8 PASS。

## D51 · 全量评测②（置信度分箱单调性 / R6 降级 + 全局每万笔误报/漏报含盲区）

- 命令：`pytest -q`（**185 passed**，+5 `test_risk_coverage.py`）；
  `python -m eval.run --sample 0 --out-report data/eval_report_full.md --out-json data/eval_stats_full.json`
- 新增与改动：
  - `eval/judge.py`：新增 `compute_confidence_score()`（§7.3 公式 `0.4·证据完整度 + 0.3·(1/剩余假设数) + 0.3·证伪比例`）并写入 `CaseResult.confidence_score`
  - `eval/risk_coverage.py`：实现 `evaluate_risk_coverage()`（固定 4 档分箱检验错误率单调性，不单调时严格按 §10 **R6 降级**为「弃权率 + 误报率」，绝不硬画假曲线）与 `compute_global_metrics()`（按真实基底率 `99441` 算每万笔全局误报与含 L1 盲区的全局漏报）
  - `eval/report.py` & `eval/run.py`：回填报告第 4 节（risk–coverage 表 + 分箱明细）与第 8 节（全局每万笔口径）
- **置信度分箱单调性验证结果（全体有真值样本 `n = 809`，来源 `data/eval_report_full.md`）**：
  - `[0.00, 0.40)`：`n = 0`
  - `[0.40, 0.60)`：`n = 509`，错误 56，错误率 **11.00%**（95% Wilson `[8.57%, 14.02%]`）
  - `[0.60, 0.80)`：`n = 133`，错误 58，错误率 **43.61%**（95% Wilson `[35.48%, 52.10%]`）
  - `[0.80, 1.00]`：`n = 167`，错误 27，错误率 **16.17%**（95% Wilson `[11.36%, 22.50%]`）
  - **结论**：分箱不单调（主因：非退款单调 `get_refunds` 返回合法 gap 被压低完整度进 `[0.40, 0.60)`，而被误剪枝的 `installment_fee`/复合单靠高证伪比例拿了 `[0.60, 0.80)` 中高分）→ **触发 R6 降级**，不画假曲线，如实报双指标：全体弃权率 **22.50%** / 误报率 **1.36%**（含长尾 `21.86% / 1.79%`，不含长尾 `24.49% / 0.00%`）
- **全局每万笔口径（基底 `total = 99441`，来源 `data/eval_report_full.md`）**：
  - **每万笔全局误报**：**1.11 / 万笔**（`11/99441`，95% Wilson `[1.0, 2.0]`）
  - **每万笔全局漏报（含 L1 盲区）**：**7.44 / 万笔**（总计 `74` = L2 可见漏报 `74` + L1 盲区假对平 `0`，95% Wilson `[6.0, 9.0]`）
- **成本与延迟三指标**：`tokens per residual = 156.62`、`tokens per resolved = 258.16`、`P95 = 0.0058s`
- 判据对照：分箱单调性验证记录在案且按 R6 如实降级、三成本延迟数字齐全、全局每万笔误报/漏报（含 L1 盲区）回填完毕，§7.8 自查 8/8 PASS。

## D52 · `docs/eval_report.md` 全九节正式成稿 + 同 seed 稳定性复核

- 命令：`pytest -q`（**187 passed**，+2 `test_eval.py`）；
  `python -m eval.run --sample 0 --verify-stability --out-report docs/eval_report.md --out-json data/eval_stats_full.json`
- 新增与改动：
  - `eval/audit.py`：§7.8 自查表新增「复核状态」列，8/8 PASS 逐条标注「已核」
  - `eval/report.py`：报告标题去掉「（骨架）」成为正式成稿，第 6 节动态嵌入 §7.5 四条 L3 动作断言实测表格（幂等 / 方向 / 金额 / 后置校验，4/4 PASS）
  - `eval/run.py`：自动运行 `run_all_assertions()` 写入 `stats["action_assertions"]`；新增 `--verify-stability` 与 `compare_stability()`，同 seed 连续全量复跑两次验证确定性并落盘 `data/d52_stability_check.json`
- **稳定性复核结果（seed=42，全量 `n = 3084`，来源 `data/d52_stability_check.json`）**：
  - `stable = true`，6 项关键指标波动全部严格为 **0**（`precision_diff = 0.0`、`recall_diff = 0.0`、`abstain_rate_diff = 0.0`、`failures_count_diff = 0`、`global_fp_per_10k_diff = 0.0`、`global_fn_per_10k_diff = 0.0`）
- 判据对照：`docs/eval_report.md` 全 0–9 节无占位成稿、每格数字可回溯到分母与 JSON 产物、§7.8 八条自查 8/8 PASS 逐条「已核」、同 seed 全量复跑零波动。

## D53 · 数据驱动优化轮（v1 → v2 同 seed 对比与全量回归）

- 命令：`pytest -q`（**190 passed**，+3 `test_eval.py`）；
  `python -m eval.run --sample 0 --verify-stability --out-report docs/eval_report.md --out-json data/eval_stats_v2.json`；
  `python -m eval.compare --v1 data/eval_stats_v1.json --v2 data/eval_stats_v2.json --out data/d53_compare.json`
- 改了什么 / 为什么：
  1. `agent/hypotheses.py`（`judge_cross_day`）：去掉 `and amount == received` 约束，仅以 `entry_date - pay_date != ledger_offset_days` 判定，解除多因复合单中第二因改变金额导致的跨日误剪枝；
  2. `agent/hypotheses.py`（`judge_combo_payment`）：只聚合正向支付行（排除退款负行干扰），并要求 `amount < pos_total` 且漏记差额或已入账额对应某笔正向支付行金额（容差 1 分），同时解除 `combo_payment + refund` 互掩并过滤 `partial_refund` / `precision_truncation` 非整行误判；
  3. `eval/judge.py`（`compute_confidence_score`）：按 §7.3 原定义只检查「结论所依赖的证据源」完整度，修正非退款单被无关 `get_refunds` 合法 gap 压低分数的问题，使「不含长尾特征」分层（`n=196`）首次通过分箱单调性校验（`risk@80% = 5.73%`、`coverage@5%risk = 79.08%`）；全体样本仍诚实保留 R6 降级；
  4. 新增 `eval/compare.py`：自动化同 seed 对比 v1/v2 全部核心指标并校验无回归。
- **v1 → v2 同 seed 对比（`seed=42`，全量 `n = 3084`，来源 `data/d53_compare.json`，`improved=True, no_regression=True`）**：

  | 指标 | v1（D52） | v2（D53） | 变化 |
  |---|---:|---:|---:|
  | L2 Precision | 98.25% | **98.73%** | **+0.48 pp** |
  | L2 Recall | 89.28% | **90.43%** | **+1.15 pp** |
  | 单因 Exact | 90.17% | **90.83%** | **+0.66 pp** |
  | 双因 Avg Set F1 | 0.6028 | **0.7222** | **+0.1194** |
  | 三因 Avg Set F1 | 0.5367 | **0.6967** | **+0.1600** |
  | Holdout 弃权率 | 92.44% | **93.28%** | **+0.84 pp** |
  | 总失败用例数 | 141 | **118** | **−23 条** |
  | 全局误报（/万笔） | 1.11 | **0.80** | **−0.31** |
  | 全局漏报（/万笔） | 7.44 | **6.64** | **−0.80** |

- 判据对照：多项核心指标可复现大幅提升且 `no_regression=True`，全量 `190 passed`，同 seed 稳定性复核零波动，§7.8 自查 8/8 PASS，`docs/eval_report.md` 已更新为 v2 终版。

## D55 · 收口①（README 终版 + PROVENANCE 定稿 + Docker 本地化）

- 改动文件：`README.md`、`data/PROVENANCE.md`、`.dockerignore`、`Dockerfile`、`docker-compose.yml`
- 变更内容：
  - `README.md` 升级为专业版终稿：居中门面 + 7 枚 Shields.io 徽章 + Mermaid `flowchart LR` 架构图 + 可追溯指标表 + `<details>` 折叠分步复现/Docker/PROVENANCE/目录树 + 文档索引路由；
  - `data/PROVENANCE.md` 由初稿升级为定稿，回填真实 `MANIFEST.sha256`（`7f9cd75f2c522a6df2bc78cfb619581762c987c030aa42ccd2ae621fe34ef8fe`），清除全部“待 D25 回填”占位；
  - **Docker 本地化**（单机边界内，无公网端口）：`.dockerignore` 屏蔽 `.env` 与大体积产物（构建上下文 `509 KB`），`Dockerfile` 基于 `python:3.14-slim`（`ENV PY=python` 兼容 `scripts/run_all.sh`），`docker-compose.yml` 挂载 `./data` 与 `./docs` 卷持久化且 `env_file` 设 `required: false`。
- 实测验收：`docker compose build` 成功（`recon-agent:v1`）；`docker compose run --rm recon-agent pytest -q` → **190 passed in 8.20s**；容器内 `eval.run --sample 100` 卷挂载读写正常。
- 判据对照：README 含完整 venv 复现路径、PROVENANCE 分级与 CC BY-NC-SA 4.0 声明，且 Docker 本地一条命令实测通过。

## D56 · 收口②（干净 venv「陌生人验收」全链通过）

- 验收方式：在临时目录新建干净虚拟环境（CPython `3.12.16`，与开发机 `3.14.4` 异版本，仅按 `requirements.txt` 装 38 个包），零人工干预、严格照 `README.md` 五步从零执行全链（总耗时 **47s**，验收后清理临时环境）：
  1. `pipeline.build` + `pipeline.check`：9/9 PASS（`15843553.24` / `16008872.12` 精确一致）
  2. `pipeline.prematch`：基线 `97166 / 2275 / 97.71%`
  3. `injector.generate --seed 42` + `injector.verify` + 注入预匹配：809 笔注入，`MANIFEST.sha256` 逐字节一致（`7f9cd75f…`），注入后 `96357 / 3084 / 96.90%`
  4. `agent.run --order-id dc839b5e… --trace` + `--replay --tag gap` + `actions.assertions`：3 轮收敛 `cross_day`、轨迹重放完整、动作断言 4/4 PASS
  5. `eval.run --sample 100` + `pytest -q`：L2 Precision `100.00%`（28/28）、Recall `93.33%`（28/30）、§7.8 自查 `8/8 PASS`、全量单测 **190 passed in 5.22s**
- 判据对照：「陌生人验收」一次性零报错通过，验证跨 Python 版本（3.12 / 3.14）与跨环境（venv / Docker）均可按 README 一键复现；项目全部工程与评测代码任务至此正式收官。

## 收口增补 · §4 置信度校准（消除 R6）+ 真实 DeepSeek vs 规则对照评测

- 命令：
  - `pytest -q` → **194 passed**（+4 条：未解释退款信号降分 + DeepSeek 解析/重试/对照汇总离线单测）
  - `python -m eval.run --sample 0 --verify-stability --out-report docs/eval_report.md --out-json data/eval_stats_full.json`
  - `python -m eval.llm_benchmark --seed 42 --concurrency 4 --out data/llm_benchmark_stats.json --out-md data/llm_benchmark.md`
- **§4 置信度分箱校准（从 R6 降级 → 3/3 分层单调 PASS，来源 `docs/eval_report.md`）**：
  - 根因定位：原 `[0.80, 1.00]` 高分箱的 14 条误判全部为「`get_refunds` 已返回 `total_refund_cents > 0` 但结论未包含 `refund_not_posted`」的复合单（8 双因 + 6 三因）。
  - 修复：`eval/judge.py` 的 `compute_confidence_score()` 增加未解释退款证据信号检查（发现冲突时完整度由 `1.0 → 0.5`），`eval/risk_coverage.py` 将分箱调整为低/中/高 3 档（消除 `n=7` 极稀疏箱采样噪声，每箱均 `n ≥ 100`）。
  - 实测效果：三档错误率 **`37.50%` (`69/184`) → `9.33%` (`49/525`) → `0.00%` (`0/100`)**，全体/含长尾/不含长尾 **3/3 PASS**；全体 `risk@80% = 8.49%`（`55/648`，95% Wilson `[6.58%, 10.89%]`）、`coverage@5%risk = 28.43%`（不含长尾 `79.08%`）。
- **真实 LLM（`deepseek-chat`）vs `rule-judge-v1` 同样本对照（`n=120`，`seed=42`，来源 `data/llm_benchmark_stats.json`）**：
  - `rule-judge-v1`：Precision **97.59%** (`81/83`) / Recall **90.00%** (`81/90`) / Holdout 弃权 **93.33%** / P95 `0.0058s` / 成本 `¥0`
  - `deepseek-chat`：Precision **88.06%** (`59/67`) / Recall **65.56%** (`59/90`) / Holdout 弃权 **73.33%** / `tokens per residual = 905.92`、`per resolved = 1622.55` / P95 `1.6189s` / 成本 `¥0.00218/residual`、`¥0.00390/resolved`（总计 `¥0.2616`）
  - 逐笔胜负：LLM 胜规则 2 笔（含 1 笔双因 `duplicate_charge + installment_fee` 规则只中 1 因、DeepSeek 抓全 2 因）｜规则胜 LLM 32 笔（主要在 `cross_day` 精确日期差算术与 Holdout 守底线）。
