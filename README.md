<div align="center">

# recon-agent

**支付对账差异诊断 Agent · 三账互对 / 假设—取证—证伪 / 幂等动作层 / 三层反作弊评测**

![Python](https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white)
![Tests](https://img.shields.io/badge/pytest-194%20passed-2ea44f?logo=pytest&logoColor=white)
![L1 Elimination](https://img.shields.io/badge/L1%20Elimination-96.90%25-0969da)
![L2 Precision](https://img.shields.io/badge/L2%20Precision-98.73%25-1f883d)
![L3 Assertions](https://img.shields.io/badge/L3%20Actions-4%2F4%20PASS-8250df)
![Code License](https://img.shields.io/badge/Code-MIT-lightgrey)
![Data License](https://img.shields.io/badge/Data-CC%20BY--NC--SA%204.0-orange)

[系统架构](#系统架构) · [评测结果](#评测结果) · [快速开始](#快速开始) · [数据与合规](#数据与合规) · [文档索引](#文档索引)

</div>

---

**recon-agent** 是一个面向支付对账场景的差异诊断 Agent（单机 CLI）。系统先通过确定性预匹配（L1）消掉 96.9%+ 的对平单，再将残差单送入「假设—取证—证伪」诊断循环（L2），输出 **结论 / 弃权 / 拒绝** 三级出口，并配备 SQLite 幂等动作层（L3）、跨进程断点续跑、Langfuse 可观测与三层反作弊评测体系。

- **一键全链**：`bash scripts/run_all.sh`（三账构建 → 自检 → 预匹配 → 注入校验 → `pytest`）
- **核心实测**（详见 [docs/eval_report.md](docs/eval_report.md)）：L1 消除率 **97.71%**（注入后 **96.90%**，假对平 **0/96357**，漏匹配 **0/200**）｜L2 Precision **98.73%** / Recall **90.43%**｜双因 F1 **0.60 → 0.72**、三因 **0.54 → 0.70**｜全局误报 **0.80 / 万笔**｜拔源故障 600 笔 **0 崩溃**｜L3 动作断言 **4/4 PASS**。

---

## 系统架构

```mermaid
flowchart LR
    RAW["Olist 原始 CSV\n(99,441 订单 / BRL)"] --> BUILD["pipeline.build\n三账构造 (int64 分)"]
    BUILD --> L1{"L1 确定性预匹配\n(configs/prematch.yaml)"}

    L1 -->|"对平 96,357 (96.90%)"| ARCHIVE["归档 (不进 Agent)"]
    L1 -->|"残差 3,084"| L2["L2 诊断循环\n假设 → 取证 → 证伪"]

    TOOLS["5 源工具层 (low/mid/high)\n缺失返 gap 不抛异常"] <--> L2
    GUARD["工程护栏与可观测\n四道刹车 / SQLite Checkpoint / Langfuse"] -.-> L2

    L2 -->|"conclusion"| L3["L3 动作层\nSHA-256 幂等 + 两段式确认 + 后置回滚"]
    L2 -->|"abstain"| HUMAN["转人工上下文\n(已排除 / 缺证据 / 建议查)"]
    L2 -->|"reject"| DQ["数据质量队列\n(零工具调用)"]
```

---

## 评测结果

全量 3,084 条残差评测（`seed=42`，v2 终版），所有指标经 §7.8 八条作弊红线程序化自查（**8/8 PASS**）与同 seed 双跑零波动校验，完整九节报告见 [docs/eval_report.md](docs/eval_report.md)：

| 层级 | 关键指标 | 实测结果 | 分子 / 分母与说明 |
|---|---|---:|---|
| **L1 预匹配** | 基线 / 注入消除率 | **97.71%** / **96.90%** | `97,166 / 99,441`、`96,357 / 99,441` |
| **L1 盲区** | 漏匹配率 / 注入假对平率 | **0.00%** / **0.0000%** | `0 / 200`（95% Wilson `[0.00%, 1.88%]`）、`0 / 96,357` |
| **L2 残差集** | Precision / Recall | **98.73%** / **90.43%** | `624 / 632`、`624 / 690` |
| **L2 弃权控制** | 残差弃权率 / Holdout 弃权率 | **39.49%** / **93.28%** | `1,218 / 3,084`、`111 / 119`（开放世界拒瞎猜） |
| **L2 复合分层** | 单因 Exact / 双因 F1 / 三因 F1 | **90.83%** / **0.7222** / **0.6967** | `n=600` / `n=60` / `n=30`（工程崩溃 `0`） |
| **系统故障** | 拔掉 `get_payments` 演练 | **0 崩溃** / 弃权 **66.67%** | `n=600`（正常基线弃权 `8.83%`，不崩与质量分开报） |
| **L3 动作层** | 幂等 / 方向 / Decimal / 后置回滚 | **4 / 4 PASS** | 连提 5 次入账恒为 1，金额误差严格 `0.00` |
| **全局口径** | 每万笔误报 / 每万笔漏报（含 L1 盲区） | **0.80 / 万** / **6.64 / 万** | `8 / 99,441`、`66 / 99,441`（L1 盲区 `0`） |
| **优化轮对比** | v1 → v2（同 `seed=42`，零回归） | 失败 **141 → 118（−23）** | 双因 F1 `+0.1194`、三因 F1 `+0.1600`、Precision `+0.48 pp` |
| **Risk–Coverage** | 分箱单调性 / `risk@80%` / `cov@5%` | **3/3 PASS** / **8.49%** / **28.43%** | 三档分箱错误率 `37.50% → 9.33% → 0.00%`（无长尾 `cov@5% = 79.08%`） |
| **真实 LLM 对照** | `deepseek-chat` vs `rule-judge-v1` | P `88.06%` / R `65.56%` / `¥0.0039` | `n=120` 同样本（规则 `97.59% / 90.00%`、P95 `0.0058s` vs `1.62s`） |

> **LLM vs 规则对照结论**：在 120 条分层样本上，规则在精确日期/金额算术与 Holdout 守底线（`93.33%` vs `73.33%`）上全面领先且快 ~280 倍；DeepSeek 在 2 笔规则硬阈值漏判的边界/复合单上反超规则，印证了「确定性规则主干 + 仅对规则弃权疑难单路由 LLM」的工程选型。

---

## 快速开始

> 环境要求：Linux / WSL + Python 3.12+（开发验证环境 Python 3.14.4 + `uv`）。请先将 Olist 原始 9 个 CSV 放入 `data/raw/`（参见 [data/PROVENANCE.md](data/PROVENANCE.md)）。

```bash
# 安装环境（全链支持离线运行，.env 留空即可）
uv venv .venv && source .venv/bin/activate
uv pip install -r requirements.txt
cp .env.example .env

# 一键跑通数据底座 + 注入校验 + 194 条单测
bash scripts/run_all.sh

# 运行全量 3,084 条评测并生成报告
python -m eval.run --sample 0 --verify-stability --out-report docs/eval_report.md --out-json data/eval_stats_full.json
```

<details>
<summary><b>展开查看：对齐设计文档附录 C 的完整五步分步复现命令</b></summary>

```bash
# 1. 构建三账底座与一致性自检
python -m pipeline.build
python -m pipeline.check

# 2. L1 预匹配（产出 data/matched.parquet、data/residual.parquet、data/prematch_stats.json）
python -m pipeline.prematch

# 3. 注入 809 笔差异并校验 MANIFEST.sha256，再对注入快照跑预匹配
python -m injector.generate --seed 42
python -m injector.verify
python -m pipeline.prematch --data data/injected --out data/injected

# 4. 单笔诊断、按标签重放与 L3 动作断言
python -m agent.run --order-id dc839b5e01c6cbfab1c06a366e70e9e6 --trace data/traces.jsonl
python -m agent.run --replay data/traces.jsonl --tag gap --limit 2
python -m actions.assertions

# 5. L1 盲区评测、拔源故障演练、小样/全量评测与单测回归
python -m eval.prematch_eval --probe-n 200 --seed 42 --out data/d49_prematch_eval.json
python -m agent.run --fault-drill --disable-source get_payments --per-type 0 \
  --trace data/d46_fault_drill_traces.jsonl --out data/d46_fault_drill_stats.json
python -m eval.run --sample 100
pytest -q
```

</details>

<details>
<summary><b>展开查看：Docker 本地一条命令运行（单机卷挂载，无公网端口）</b></summary>

```bash
# 构建镜像并跑 194 条全量单测（.env 不打进镜像，运行时按需注入）
docker compose build
docker compose run --rm recon-agent pytest -q

# 容器内跑全链数据构建与评测（./data 与 ./docs 卷挂载持久化到宿主机）
docker compose run --rm recon-agent bash scripts/run_all.sh
docker compose run --rm recon-agent python -m eval.run --sample 100
```

</details>

---

## 数据与合规

- **代码许可证**：[MIT License](LICENSE)
- **数据许可证**：原始数据来自 Kaggle「Brazilian E-Commerce Public Dataset by Olist」，采用 **CC BY-NC-SA 4.0（非商用）**，仅用于技术研究与工程演示，不得用于任何商业场景。
- **三句如实声明**：
  1. 订单账与支付账虽取自真实数据，但原表本是一体，拆为“两方账”属于域映射而非真实跨系统对账；
  2. 凭证账（`gl_ledger`）与日批次（`batch_meta`）为规则派生，不代表真实企业财务系统分布；
  3. 原始数据为巴西电商（BRL 计价），本项目只借其数据结构与长尾分布，不借其业务含义。

<details>
<summary><b>展开查看：PROVENANCE 按表来源分级摘要（T1 真实 / T2 派生 / T3 注入）</b></summary>

| 等级 | 数据表 | 说明 |
|---|---|---|
| **T1 真实** | `olist_orders` / `order_items` / `order_payments` / `customers` 等 9 个 CSV | Olist 原始底本（`data/raw/`，不入库） |
| **T2 派生** | `order_items` / `payment_lines`（行表真源）、`orders` / `payments`（汇总视图）、`gl_ledger`、`batch_meta` | 金额按 `Decimal × 100` 转 int64 分；`gl_ledger` 按 `T+1`、`fee_rate=0` 规则派生 |
| **T3 注入** | `data/injected/`（6 主线 × 100 + 3 holdout 119 + 双/三因复合 90 = 809 笔）+ `refunds.parquet` | `injector/generate.py --seed 42`，`MANIFEST.sha256` 固定 `7f9cd75f…` |

完整字段映射与已知失真见 [data/PROVENANCE.md](data/PROVENANCE.md)。

</details>

---

## 文档索引

| 文档 | 内容与用途 |
|---|---|
| [docs/DESIGN.md](docs/DESIGN.md) | 冻结设计基线：架构分层、控制流、失败语义、评测口径与风险降级（R1–R7） |
| [docs/eval_report.md](docs/eval_report.md) | v2 终版全九节评测报告（L1/L2/L3/全局口径/失败归因/§7.8 八条自查已核） |
| [docs/NOTES.md](docs/NOTES.md) | 关键工程取舍、踩坑记录与各阶段实测数字追溯日志 |
| [docs/prematch_rules.md](docs/prematch_rules.md) | L1 预匹配规则表与时间窗 / 容差参数依据 |
| [data/PROVENANCE.md](data/PROVENANCE.md) | 按表来源分级、三账字段映射与 `MANIFEST.sha256` 复现清单 |
| [docs/MAP.md](docs/MAP.md) | 模块职责地图与数据流总览 |

<details>
<summary><b>展开查看：仓库目录结构</b></summary>

```text
recon-agent/
├── configs/        # prematch.yaml（唯一预匹配阈值）、agent.yaml（排序/四道刹车/拔源开关）
├── pipeline/       # 三账构造、自检、预匹配、参数网格与假对平抽查
├── injector/       # 6 主线 + 3 holdout + 复合注入器与 SHA-256 清单校验
├── tools/          # 5 个成本分级证据源（low/mid/high）与 schema 边界校验
├── agent/          # 6 类假设判定、排序、诊断循环、SQLite checkpoint 与 Langfuse/JSONL 可观测
├── actions/        # SHA-256 幂等键、SQLite mock 账本、两段式确认 CLI 与 §7.5 四条断言
├── eval/           # 四环节归因、§7.8 自查器、L1 盲区评测、risk–coverage、v1/v2 对比与九节报告
├── api/            # v2.0 FastAPI + SSE 薄封装接入层（鉴权、双数据集、诊断流、审批、续跑、评测聚合）
├── web/            # v2.0 React 18 + TypeScript + Vite + Ant Design 5 财务对账管理中台
├── tests/          # 199 条全离线 pytest 单测与集成回归（含 5 条 Web API 端到端测试）
├── scripts/        # run_all.sh 一键全链脚本、dev_workbench.sh 中台一键启动脚本
└── docs/           # 设计基线、终版评测报告、规则表与工程日志
```

</details>

---

## v2.0 财务对账管理中台（Web Workbench）

> 分支 `feat/web-workbench` 在零修改 v1.0 核心算法与评测口径的前提下，新增 `api/`（FastAPI + SSE）与 `web/`（React 18 + TypeScript + Ant Design 5 + Recharts）本地单机财务中台，100% 读取仓内真实 Parquet / JSON / SQLite 数据，金额全程由后端以整数分与 `Decimal` 字符串下发。

### 安装与一键启动

```bash
# 1. 安装 Web 后端增量依赖（保留 v1.0 最小依赖基线）
uv pip install -r requirements-web.txt

# 2. 安装前端依赖
(cd web && npm install)

# 3. 一键拉起 FastAPI (8000) + Vite 前端 (5173)
bash scripts/dev_workbench.sh
```

打开 `http://localhost:5173/`（默认自动填充演示账号 `finance_lead / demo1234`，右上角支持一键切换「财务主管 / 财务专员」与「注入演练集 / 基线集」；Swagger 接口文档位于 `http://localhost:8000/docs`）。

> **v1.0 基线边界**：单机 CLI，不含真实资金操作、真实企业数据、公网部署、模型微调、多智能体编排与 MCP 化；v2.0 Web Workbench 同样严格限于本地单机演示，无真实资金操作。
