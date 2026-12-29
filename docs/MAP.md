# 项目地图

> 给人和 AI 的导航：目录职责、数据流、产物、当前进度。判据以 `docs/DESIGN.md` 为准。

## 一句话

三账互对 → 预匹配消掉大头 → 残差走「假设—取证—证伪」→ 结论 / 弃权 / 拒绝 → 动作层幂等 + 人工确认。

## 目录

    recon-agent/
    ├── configs/prematch.yaml   预匹配参数（唯一阈值来源）
    ├── pipeline/               数据轨：构造与判定
    ├── injector/               注入：造差异 + 清单校验
    ├── tools/                  证据源工具层（Agent 取证入口）
    ├── agent/                  诊断层：假设集与取证排序（D34 起）
    ├── actions/                动作层（L3）：幂等键与 SQLite mock 账本（D40 起）
    ├── eval/                   评测框架（§7 骨架）：判定器、四环节归因与九节报告（D47 起）
    ├── api/                    v2.0 Web Workbench FastAPI + SSE 薄封装接入层
    ├── web/                    v2.0 Web Workbench 前端中台（React 18 + TS + AntD 5 + Recharts）
    ├── tests/                  单测（含 v2.0 API 端到端测试）
    ├── scripts/                run_all.sh 一键全链脚本 & dev_workbench.sh 中台启动脚本
    ├── data/                   产物（不入库）
    └── docs/                   设计基线、口径、报告

逐模块一句话：

| 文件 | 职责 |
|---|---|
| `pipeline/profile_raw.py` | 原始 CSV 画像 → `docs/data_profile.md` |
| `pipeline/build.py` | 三账构造 → `orders / payments / gl_ledger / batch_meta.parquet` |
| `pipeline/check.py` | 三账一致性 + 预匹配自检 → `docs/build_check.md` |
| `pipeline/prematch.py` | 预匹配 → `matched / residual.parquet` + `prematch_stats.json` |
| `pipeline/prematch_grid.py` | 时间窗 × 容差网格 → `docs/prematch_grid.md` |
| `pipeline/audit_matched.py` | 假对平分层抽查 → `docs/false_match_audit.md` |
| `injector/generate.py` | 6 主线 + 3 holdout + 复合注入 → `data/injected/` + `manifest.jsonl` |
| `injector/verify.py` | 清单校验：哈希 / 样本量 / 字段 |
| `tools/schema.py` | 证据源工具的入参 / 出参 JSON Schema |
| `tools/sources.py` | 证据源实现（5 源）+ gap 失败语义 + `disabled_sources` 配置级拔源 |
| `tools/registry.py` | 工具元数据（成本等级）+ 参数校验的唯一调用边界 |
| `agent/hypotheses.py` | 6 类假设的可执行判定条件（support / refute / unknown） |
| `agent/scoring.py` | 取证排序：`score_all` / `rank`（先验增益 × 可得性 / 成本等级） |
| `agent/loop.py` | 诊断循环：一次一源取证 → 判定 → 剪枝、三级出口、四道刹车、`on_step`/`checkpoint` 断点续跑，含单笔 CLI |
| `agent/checkpoint.py` | §8.1 run 状态机 + SQLite `RunStore`、`resume_run` 断点续跑与幂等校验、跨进程强杀验收 CLI |
| `agent/trace.py` | 本地 trace：`run`/`step`/`tool_call`/`llm_call` 层级、4 类必填标签、脱敏、兼容 `.jsonl`/`.json` 过滤与事后重放 |
| `agent/observability.py` | Langfuse 可观测导出层（兼容 v5/v3/v4/v2，透传标签与弃权上下文，自动降级缩进 dict `.json` 或 `.jsonl`） |
| `agent/run.py` | 统一运行入口 CLI：单笔诊断写 trace/`--langfuse`、holdout 60 条初测、`--fault-drill` 拔源故障演练、按标签重放 |
| `agent/eval_d38.py` | D38 初测 CLI：单因 6 类 recall/exact 与双因复合 set F1，结果落盘 `data/d38_recall_stats.json` |
| `agent/llm_judge.py` | 真实 LLM（DeepSeek / OpenAI 兼容）诊断客户端：强制 JSON、R7 重试与真实 token/成本估算 |
| `actions/idempotency.py` | 动作层幂等键构造（`Decimal` 定长 `:.2f`）与 `PendingAction` / `ActionResult` |
| `actions/ledger.py` | SQLite mock 账本：唯一索引幂等执行、只读 `get_action`、两段式 pending/confirm/reject、账平重算与后置回滚 |
| `actions/planner.py` | 诊断结论 → 补记/冲正方向与精确整数分金额映射表 |
| `actions/assertions.py` | §7.5 四条动作断言（幂等/方向/Decimal 精确/后置回滚）与报告 Markdown 小节导出 |
| `actions/confirm.py` | 二次确认两段式编排（`run_two_phase`）与人工确认 CLI（明细卡片防盲审 + 拒绝转部分完成） |
| `eval/judge.py` | 程序化评测判定器（单因/多因/holdout/自然残差）、长尾分层、四环节失败归因与 L2 指标汇总 |
| `eval/audit.py` | §7.8 常见作弊口径程序化自查器（8 条红线）与 95% Wilson 置信区间 |
| `eval/prematch_eval.py` | §7.2 L1 预匹配盲区评测器（消除率 / 漏匹配率 / 假对平率 + Wilson 区间） |
| `eval/risk_coverage.py` | §7.3 置信度分箱单调性验证与 risk–coverage（含 R6 降级）+ §7.1 全局每万笔误报/漏报（含 L1 盲区） |
| `eval/report.py` | 设计文档 §7.7 九节评测报告渲染器（自动回填 L1/L2/risk-cov/复合故障/全局每万笔与 §7.8 自查表） |
| `eval/run.py` | 评测框架统一 CLI 入口（`python -m eval.run --sample 100 / 0 --verify-stability`），输出 `eval_report.md` 与 `eval_stats.json` |
| `eval/compare.py` | 优化轮 v1 → v2 同 seed 对比脚本，输出逐项变化并校验无回归 |
| `eval/llm_benchmark.py` | DeepSeek vs `rule-judge-v1` 分层 120 条同样本并发对照评测与强弱分析 |
| `tests/test_eval.py` | 评测判定器、长尾分层、四环节归因、L2 口径（含超时计弃权）、自查器、九节报告与 CLI 烟测 |
| `tests/test_prematch_eval.py` | L1 预匹配盲区评测（0 漏匹配 / 0 假对平、违规检出、报告第 2 节回填）单测 |
| `tests/test_risk_coverage.py` | 置信度分数（含未解释退款信号降分）、单调分箱、R6 降级、全局每万笔含 L1 盲区与报告第 4/8 节渲染单测 |
| `tests/test_llm_judge.py` | DeepSeek 客户端 JSON 解析、非法格式重试与对照汇总全离线单测 |
| `tests/test_integration.py` | 6 类主线 + 双因复合 + 3 类 holdout + 循环-动作两段式端到端集成测试 + CLI 烟测 |
| `tests/test_trace.py` | JSONL trace 读写、标签过滤、脱敏、重放与 holdout 统计单测 |
| `tests/test_actions.py` | 动作层幂等键、连提 5 次入账恒为 1、结论映射、两段式确认/拒绝、后置回滚与 §7.5 四条断言单测 |
| `tests/test_checkpoint.py` | run 状态机、断点续跑零重复取证、恢复幂等校验与真实双进程强杀续跑验收单测 |
| `api/app.py` / `api/auth.py` / `api/dataset_loader.py` / `api/storage.py` | v2.0 FastAPI 应用入口、角色模拟鉴权（`finance_ops` / `finance_lead`）、双数据集 Parquet 缓存与 SQLite 状态元库 |
| `api/routes_*.py` | 总览 KPI 与评测聚合、三账五表分页与四表联查、SSE 实时诊断与证据包导出、L3 调账审批回滚/幂等、批量断点续跑路由 |
| `web/src/pages/*.tsx` | 财务对账中台 7 大页面（登录、总览、三账联查、残差诊断工作台、调账审批、批量续跑、评测对照中心，炭黑琥珀金主题） |
| `tests/test_api_workbench.py` | v2.0 Web Workbench 全链路 API 端到端单测（鉴权、双数据集、联查、SSE、拔源、审批回滚/幂等、批量续跑、证据导出） |

## 数据流

    raw CSV → build → 三账 parquet → prematch → matched / residual
            → （W6 起）Agent 诊断 → （W5）动作层 → （W6）评测

## 产物与 source of truth

| 产物 | 生成者 | 入库 |
|---|---|---|
| `data/*.parquet`、`data/injected/**`、`manifest.jsonl` | build / injector | 否（`data/*` 忽略） |
| `data/PROVENANCE.md` | 手写 | 是 |
| `docs/data_profile.md`、`build_check.md`、`prematch_grid.md`、`false_match_audit.md`、`eval_report.md` | 脚本生成 | 是 |
| `docs/DESIGN.md` | 冻结基线 | 是 |

## 当前进度（截至 D38）

- 已完成：数据轨（三账构造 / 自检 / 预匹配 / 参数网格 / 假对平抽查 / 注入 6+3+复合 / 清单校验）、
  一键脚本、设计基线入库。
- 已完成（D32）：**证据源工具层①** —— `get_order` / `get_payments`。
- 已完成（D33）：**证据源工具层②** —— `get_items_total` / `get_refunds` / `get_batch_meta`，
  5 个源齐活（low/low/mid/mid/high，`COST_RANK` 可排序），`order_items.parquet` 成为订单应收额真源。
- 已完成（D34）：**诊断循环①** —— 6 条假设全部字段级可判（gap 一律 unknown），
  排序 = 先验增益 × 可得性 / 成本，残差桶 boost 避免顺序恒定。
- 已完成（D35）：**诊断循环②** —— 单笔残差单 3 轮内收敛，多因结论、弃权上下文齐全。
- 已完成（D36）：**诊断循环③** —— 终止条件四选一、三级出口（`conclusion` / `abstain` / `reject`）、
  四道刹车（步数 6 / token 8k / 墙钟 30s / 无进展 2 轮）与 6 类主线端到端集成测试（`111 passed`）。
- 已完成（D37）：**循环收口①** —— `Episode.handoff_context()` 转人工上下文、3 类必弃权场景与无进展刹车验证、
  3 类 holdout 开放世界预埋校验（`120 passed`）。
- 已完成（D38）：**循环收口②** —— 单因 6 类 recall 初测 **90.83%**（exact 90.17%，远超 ≥50% 判据）、
  双因复合 60 条 avg set F1 **0.6028**、`EvidenceSources` 可选缓存（`122 passed`）。
- 已完成（D39）：**holdout 初测 + JSONL trace** —— 3 类 holdout 60 条检出率 **100.0%**、弃权率 **91.67%**，
  本地 JSONL trace 三层 span + 标签过滤 + 事后重放（`128 passed`）。
- 已完成（D40）：**动作层①** —— `actions/` 幂等键唯一索引落库 + SQLite mock 账本与整数分账平重算（`135 passed`）。
- 已完成（D41）：**动作层②** —— `actions/planner.py` 结论映射 + 后置校验回滚告警 + `actions/assertions.py` 四条断言 4/4 PASS 与报告导出（`141 passed`）。
- 已完成（D42）：**动作层③（W5 收口）** —— `actions/confirm.py` 二次确认两段式 CLI（明细防盲审 + 拒绝转 `partial_completed`）与循环-动作端到端集成回归（`146 passed`）。
- 已完成（D43）：**run 状态机 + checkpoint** —— `agent/checkpoint.py` SQLite `RunStore` 持久化与 kill 后 `running` 待恢复识别（`151 passed`）。
- 已完成（D44）：**断点续跑验收** —— `checkpoint` 续跑零重复取证 + 恢复路径幂等键查库 + 真实双进程强杀续跑测试（`154 passed`）。
- 已完成（D45）：**Langfuse 可观测接入** —— `run > step > tool_call / llm_call` 调用树上报 + 缩进 dict `.json` 平滑降级（`158 passed`）。
- 已完成（D46）：**全链路打点补全 + 系统故障演练** —— `gap`/`abstain`/`retry`/`degraded` 标签补全与 `.jsonl`/`.json` 秒级重放、`disabled_sources` 拔掉 `get_payments` 600 笔 0 崩溃（弃权率 8.83%→66.67%，`162 passed`）。
- 已完成（D47）：**评测框架骨架** —— `eval/` 程序化判定与四环节归因、`python -m eval.run --sample 100` 产出 §7.7 九节报告（L2 Precision 96.30% / Recall 86.67% / 弃权率 34.00%，`169 passed`）。
- 已完成（D48）：**§7.8 作弊口径自查 + Wilson 区间（W8 收口）** —— `eval/audit.py` 8/8 PASS 程序化过检 + L2 三指标 95% Wilson 区间（`173 passed`）。
- 已完成（D49）：**L1 预匹配盲区评测（§7.2）** —— 消除率 97.71%/96.90%、漏匹配率 0/200（`[0.00%, 1.88%]`）、假对平率 0/96357（809 注入全拦进残差），自动回填报告第 2 节（`177 passed`）。
- 已完成（D50）：**L2 全量分层评测（3084 条）** —— Precision 98.25% / Recall 89.28% / 弃权率 39.33%，含/不含长尾分层与复合故障四行表（单因 exact 90.17%、双因 set F1 0.6028、三因 0.5367、拔源 0 崩溃，`180 passed`）。
- 已完成（D51）：**置信度分箱单调性 + 全局每万笔口径** —— 分箱不单调如实触发 R6 降级（弃权率 22.50% / 误报率 1.36%），全局每万笔误报 1.11/万、漏报 7.44/万（含 L1 盲区 0，`185 passed`）。
- 已完成（D52）：**九节评测报告正式成稿** —— `docs/eval_report.md` 0–9 节全满（含 L3 四条断言表 + §7.8 8/8 已核）+ 同 seed 全量复跑零波动（`187 passed`）。
- 已完成（D53）：**数据驱动优化轮（v1 → v2）** —— 解除 `cross_day`/`combo_payment` 多因互掩 + 修正 §7.3 置信度，L2 Precision 98.73% / Recall 90.43% / 双因 F1 0.7222 / 三因 F1 0.6967 / 失败数 141→118，全指标零回归（`190 passed`）。
- 已完成（D55）：**收口①（README 终版 + PROVENANCE 定稿 + Docker 本地化）** —— 专业版 README（Badges + Mermaid 架构图 + 文档索引）、回填 `MANIFEST.sha256`、`Dockerfile`/`docker-compose.yml` 容器内实测 `190 passed`。
- 已完成（D56）：**收口②（干净 venv 陌生人验收）** —— 异版本 CPython 3.12.16 全新 venv 严格照 README 五步 47s 全链零报错通过（`190 passed`）。
- 已完成（收口增补）：**§4 置信度校准 + DeepSeek 对照评测** —— 消除 R6（三档分箱 `37.50% → 9.33% → 0.00%`，`risk@80%=8.49%`、`cov@5%=28.43%`），补齐 120 条真实 DeepSeek vs 规则对照表（`194 passed`）。
- 已完成（v2.0 Web Workbench）：**财务对账管理中台**（`feat/web-workbench` 分支）—— `api/` FastAPI + SSE 薄封装与 `web/` React 18 + AntD 5 七大页面（炭黑琥珀金主题），全量 `199 passed` + `scripts/run_all.sh` 全绿 + 实机浏览器 7/7 端到端验收通过。
- 已定口径：无 items 775 笔；作废 467 笔由 P3 拦进残差；容差 1 分、窗口 3 天、账期精确 T+1；
  行表是源、汇总表是视图：`payment_lines`（103886）→ `payments`、`order_items`（112650）→ `orders.receivable_cents`。

## 常用命令

    bash scripts/run_all.sh
    bash scripts/dev_workbench.sh
    python -m pipeline.build | check | prematch | audit_matched | prematch_grid
    python -m injector.generate | verify
    pytest -q
