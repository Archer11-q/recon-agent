# 会话交接（写给新会话的第一个 agent）

> 目的：你读完这一页 + `AGENTS.md` 就该知道项目在哪、做到哪、哪些口径不能动。
> **读完先汇报，然后停下等指令，不要主动改文件、不要跑长命令。**

## 0. 你在哪

- 代码仓（WSL）：`~/workspace/recon-agent`（Windows 侧 `\\wsl.localhost\Ubuntu\home\archer\workspace\recon-agent`）
- 排期文档：`E:\resume\project\recon_agent\AI_Agent方向实习备战_10周每日执行计划.md`（10 周计划，按天给任务与判据）
- 设计基线：仓内 `docs/DESIGN.md`（由 `E:\resume\支付对账差异诊断 Agent · 设计文档 v1.0.docx` 转换，冻结，不许改）
- 注意：`E:\resume\project\recon_agent` 这个 Windows 目录**不是**代码仓，只有计划文档与临时文件。

## 1. 30 秒现状

- 项目：支付对账差异诊断 Agent（三账互对 → 预匹配消大头 → 残差走假设-取证-证伪 → 结论/弃权/拒绝 → 动作层）。
- 进度：**W1 数据底座、W2 预匹配 + 注入生成、W4 诊断循环与收口、W5 动作层、§8.1 断点恢复验收全部完成**；
  D31 工程化收口、D32–D33 工具层（5 源齐活）、
  D34–D38 诊断循环与收口（单因 recall 90.83% / 双因 avg set F1 0.6028）、
  D39 holdout 初测（检出 100% / 弃权 91.67%）+ 本地 JSONL trace、
  D40–D42 动作层全量收口（幂等键唯一索引 / §7.5 四条断言 4/4 PASS / 二次确认两段式 CLI）、
  D43–D44 run 状态机 + SQLite step 级 checkpoint + 跨进程强杀断点续跑与幂等恢复验收、
  D45 Langfuse 可观测接入（`run > step > tool_call / llm_call` + 缩进 dict JSON 降级）、
  D46 全链路打点补全（`gap`/`abstain`/`retry`/`degraded` + `.jsonl`/`.json` 秒级重放）+ 配置拔源故障演练（`get_payments` 拔源 600 笔 0 崩溃、弃权率 8.83%→66.67%）、
  D47 评测框架骨架（`eval.run --sample 100`、程序化四环节归因、§7.7 九节报告模板）、
  D48 §7.8 作弊口径程序化自查（8/8 PASS）+ 95% Wilson 置信区间（W8 代码收口）、
  D49 L1 预匹配盲区评测（§7.2 消除率 97.71%/96.90%、漏匹配率 0/200、假对平率 0/96357 + Wilson 区间）、
  D50 L2 全量 3084 条分层评测（Precision 98.25% / Recall 89.28% / 弃权率 39.33% + 含/不含长尾分层 + 复合故障四行表）、
  D51 置信度分箱单调性验证（触发 R6 降级：弃权率 22.50% / 误报率 1.36%）+ 全局每万笔口径（误报 1.11/万、漏报 7.44/万含 L1 盲区）、
  D52 `docs/eval_report.md` 全九节正式成稿（嵌入 L3 四条动作断言表 + §7.8 八条「已核」+ 同 seed 3084 条复跑零波动）、
  D53 数据驱动优化轮（v1→v2 全指标提升零回归：L2 Precision 98.73% / Recall 90.43% / 双因 F1 0.7222 / 三因 F1 0.6967 / Holdout 弃权 93.28% / 失败数 141→118）、
  D55 README 专业版终稿 + `data/PROVENANCE.md` 定稿 + Docker 本地化（`recon-agent:v1` 容器内 `190 passed`）、
  D56 干净 venv「陌生人验收」（CPython 3.12.16 按 README 五步 47s 全通、`190 passed`）、
  **收口增补（§4 置信度校准消除 R6 获 `risk@80%=8.49%` + 真实 DeepSeek vs 规则 120 条对照评测，`194 passed`）已完成**。
- 当前状态：**v1.0 全部工程、评测与文档收口任务已完成**（数据轨 / 工具层 / 诊断循环 / 动作层 / Checkpoint / Langfuse / 三层评测 / 优化轮 / README / Docker / 陌生人验收全绿）。
- 后续（非代码项）：录制终版项目 demo、简历终版定稿与投递跟进（D57+）。

## 2. 环境

- WSL Ubuntu + Python **3.14.4**，venv 用 uv 建：`~/workspace/recon-agent/.venv`。**没有 pip**：
  装包 `uv pip install <pkg>`，锁版本 `uv pip freeze > requirements.txt`。
- 依赖：pandas 3.1.1 / pyarrow 26.0.1 / pytest 9.2.0 / pyyaml 6.0.4。
- 一条命令跑全链：`bash scripts/run_all.sh`（约 20 秒，失败即停）；`SKIP_INJECT=1` 只跑基线。

## 3. 数字基线（引用数字前先看 `data/prematch_stats.json`，别凭记忆）

| 数据集 | 对平 | 残差 | 消除率 |
|---|---|---|---|
| 基线 `data/` | 97166 | 2275 | 97.71% |
| 注入 `data/injected/` | 96357 | 3084 | 96.90% |

- 注入总量 809 = 主线 600（6 类×100）+ holdout 119（40+39+40）+ 复合 90（双 60 / 三 30）。
- 基线残差归因：`gap_no_items` 775 / `gap_no_payment` 1 / `status_void` 467 / `amount_mismatch` 301 /
  `ledger_amount_mismatch` 0 / `time_out_of_window` 731 / `ledger_offset_mismatch` 0。
- 三账规模：orders 99441 / order_items **112650** / payment_lines **103886** / payments 99441 /
  gl_ledger 99440 / batch_meta 627。
- 支付账两张表的分工：`payment_lines.parquet` 是**唯一真源**（一行一笔支付），`payments.parquet` 是它的
  **汇总视图**（一行一单），由 `build_received()` 派生；不要再按「聚合表」理解 payments。
- 单测：`pytest -q` → **194 passed**（收口增补起；D53–D56 是 190）。

## 4. 已定死的口径（动了就前功尽弃）

1. **金额一律整数分**：读取时 `Decimal(str) * 100` 转分，全程 int64；禁止 float 中间态；
   禁止 `abs(a-b) < 0.01` 兜底比较。
2. **预匹配的时间检查拆成两条**（这是 W2 最关键的决定）：
   - 订单日 → 支付日：窗口 **±3 天**（付款延迟是外部噪声）；
   - 支付日 → 入账日：**精确等于 period_days = 1 天**（账期是规则，给窗口会吞掉“跨日切单”注入）。
3. **金额容差只给“订单应收 vs 支付实收”**（±1 分）；凭证 vs 支付是 0 容差（fee_rate 基准 0，恒等）。
4. **P3 前置：`order_status ∈ {canceled, unavailable}` 一律不判对平**，归因 `status_void`。
   理由：D23 假对平抽查发现 461 笔作废单仍收款被消掉；若不加 P3，D25 注入的“订单作废”也会被消掉。
5. **阈值只在 `configs/prematch.yaml`**：窗口 3 天、容差 1 分、账期 1 天、`exclude_status`。
   命令行/代码里不许出现这些魔数。
6. **注入只在“已对平”的单上做**，且各类互不重叠（保证单因可归因）；同 seed 的 manifest 必须逐字节一致
   （`injected_at` 写死，不许 `now()`）。
7. **两种“期望”不是一回事**：manifest 的 `expected_reason` 是 Agent 要诊断出的差异类型；
   `expected_prematch_reason` 是预匹配会把它拦进哪个证据缺口桶。别混用。
8. **汇总表都是视图，行表才是真源**：`payment_lines → payments`（改支付额必须改行表再调
   `build_received()`），`order_items → orders.receivable_cents`（改明细必须改行表再调
   `build_receivable()`）。手改聚合列会被下一次重算覆盖（D32 就这样静默丢掉 100 条退款注入）。

## 5. 已知坑与欠账（进项目主线前要知道）

- ~~`payments.parquet` 只有订单级聚合~~ **已解决（D32）**：新增 `payment_lines.parquet` 为唯一真源，
  `payments.parquet` 改为汇总视图；组合支付真拆行、重复扣款加行、退款记负数行。
- **5 个源齐了**（D33）：cost 分级 low/low/mid/mid/high，`COST_RANK` 在 `tools/registry.py`；
  下一步 D34 才用得上它排序。注意 `get_refunds` 在基线永远返回 gap——Olist 没有退款表，
  只有注入快照才有 `refunds.parquet`，这是设计内的合法缺口，不是 bug。
- `pipeline/check.py` 的 `load_max_installments()` 还自己读一遍原始支付 CSV，可并入 `payment_lines`。
- **两个源暂时没人用**（D34 现状）：6 条假设只用 `get_payments` / `get_refunds` / `get_order`，
  `get_items_total`、`get_batch_meta` 还没有假设引用。后续要么补假设，
  要么把它们留给 holdout 与「拔掉一个源」的故障演练。
- **`installment_fee` 注入器未改支付期数**（D36 发现）：100 条分期手续费注入单里仅 50 条原单自带
  `installments > 1`，其余 50 条 `judge_installment_fee` 会判 `refute`；W7 跑单因 recall 时要注意定位。
- **`no_progress` 无进展刹车当前离线路径不触发**（D36 预埋）：默认 `next_source` 已对 `tried` 去重，
  该刹车待接入 LLM 自主选源后拦截重复重试。
- **holdout 的 `precision_truncation` 差额是 1–99 分**，不是设计文档写的 0.01：
  1 分会落进 1 分容差、被预匹配吞掉，holdout 会失效。这条偏差要写进 NOTES。
- 复合注入的预匹配归因只取**第一个命中桶**（`order_void` 会抢先），`manifest.jsonl` 里
  `expected_reasons` 存的是预匹配归因桶列表，**诊断层真值分量在 `params.components`**，评估多因时用 `params.components`。
- **D30 的数据轨验收没有正式存档**：三项判据事实上都满足（97.71% ≥ 85%；假对平 0/20 且作废单
  0.47% < 1%；同 seed 哈希一致），但缺一页验收记录，建议补。
- `docs/NOTES.md` 已补到 D32，**D26–D31 仍是空的**（要回填就按 D32 的格式）。
- 若代码里还残留 `PREMETCH_ORDER`（少一个 A）的拼写，统一改成 `PREMATCH_ORDER`。
- CI 刚建、**还没 push 验证过**；若 runner 没有 Python 3.14，把 `ci.yml` 里改成 `"3.13"`。

## 6. 阅读顺序

1. 本页
2. `AGENTS.md`（规则与门禁，含 V2 不做清单）
3. `docs/MAP.md`（目录职责、数据流）
4. `docs/DESIGN.md` **只读与当前任务相关的章节**（W6 工具层：§6 五个证据源 + 失败语义）
5. 要动手时再看 `docs/NOTES.md`（已定口径、踩过的坑）
6. 动工具层时看 `tools/`：`schema.py`（入参出参）、`sources.py`（实现 + gap 语义）、
   `registry.py`（成本等级 + 调用边界）
7. 动诊断层时看 `agent/`：`hypotheses.py`（6 条判定条件）、`scoring.py`（排序）、
   `loop.py`（循环主体与 CLI），参数在 `configs/agent.yaml`；账期与作废状态从 `configs/prematch.yaml` 读

## 7. 收到「现在我要完成 xxx」时的固定动作

1. **读计划当天那一条**（不要通读 807 行）：
   `E:\resume\project\recon_agent\AI_Agent方向实习备战_10周每日执行计划.md`
   （WSL 下是 `/mnt/e/...`）。只看「今天做什么 / 完成判据 / 卡住先查哪里 / 项目双轨」四行。
   注意：`DAYxx` 是计划编号，**不是日历日期**。
2. **核对仓库现状**：`git status`、相关文件是否已存在、`data/prematch_stats.json` 里的数字是否与 §3 一致。
   已有实现就只补缺口，别重复造。
3. **判断任务类型**：学习线 / 项目双轨 / W6 起的项目主线。双轨与主线可能同时存在，要说清先后。
4. **先给方案**（3–8 行），不清楚的先问；方案与 `DESIGN.md` 冻结口径冲突时先指出来，再给替代。
5. **收到「我要完成 DAYxx」并确认方案后的输出规则**（**不代改代码**，只输出以下四项，**不要输出其他无关内容**）：
   - **目录树**：仅列出今天新增和修改的文件（标明新增 / 修改）。
   - **具体代码**（**按依赖拓扑顺序自底向上输出**：先被依赖的底层模块、再上层调用方、再 `__init__.py`、最后测试文件，避免逐个新建文件时因依赖尚未创建触发 IDE 导入报错）：
     - 新增文件：直接输出整份文件。
     - 小幅度修改已有文件：指出要修改的具体位置，并给出**上一行的衔接代码**（代码块只放纯代码，不加 `+`/`-`）。
     - 大范围修改已有文件：指出具体代码位置和具体修改代码。
   - **测试指令**：验证命令与预期输出数字。
   - **add / commit 指令**：`git add` 与 `git commit` 指令（中文描述 + 英文类型前缀，代码与文档拆两条独立 commit，不自动执行）。
6. **收口文档由 AI 负责撰写并落地**：每天任务的代码验收通过后，**由 AI 直接更新受影响文档**并给出独立的文档 commit 指令：
   `docs/NOTES.md`（当天记录：命令 / 实测结果 / 判据对照 / 踩过的坑）、
   `docs/HANDOFF.md`（进度、下一步、单测数、新坑与已解决项）、
   `docs/MAP.md`（目录与进度）、
   以及被改动影响的口径文件（如 `data/PROVENANCE.md`）。漏文档 = 当天没做完。
7. **代码不代改、文档可代写**：代码与测试改动只输出到对话框（他说「帮我改」才动代码文件）；文档更新（`docs/*.md`）在每天收口时由 AI 直接修改落地。

## 7.1 其他长期习惯

- 每轮迭代收口时统一验证，**不要每改一个文件就跑全量测试**。
- 不自动 `git commit` / `git push`；提交信息中文描述 + 英文类型前缀，且**代码 commit 与文档 commit 始终分开**。
- 被要求「简单回答」或限字数时严格遵守（他常在五个字内校验结论）。
