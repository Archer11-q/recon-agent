# AGENTS.md

> 给 AI 编程工具的协作规则：只写「会改变行为」的约束，不写教程。
> 判据的最终依据是 `docs/DESIGN.md`（冻结基线），本文件与它冲突时以 DESIGN 为准。

## 先读什么

1. 本文件 —— 规则与门禁
2. `docs/DESIGN.md` —— 判据与边界的唯一来源。**只读与当前任务相关的章节，不要通读**
3. `docs/MAP.md` —— 目录职责、数据流、当前进度
4. `docs/NOTES.md` —— 已定口径、踩过的坑

按任务查表：

| 任务 | 先读 |
|---|---|
| 改预匹配 | DESIGN §3 / §7 + `docs/prematch_rules.md` |
| 改注入 | DESIGN §5.5 + `injector/config.yaml` |
| 改三账构造 | DESIGN §5.1–§5.3 + `data/PROVENANCE.md` |
| 改评测 | DESIGN §7 + `docs/build_check.md` |
| 拿不准边界 | DESIGN §2（范围与非目标）/ §10（降级方案） |

## WHAT

支付对账差异诊断 Agent：三账（订单 / 支付 / 凭证）互对 → 确定性预匹配消掉大头 →
残差单走「假设—取证—证伪」循环 → 输出结论 / 弃权 / 拒绝 → 动作层幂等 + 人工确认。

单机 CLI，无前端、无公网、不做真实资金操作。数据为 Olist（BRL，CC BY-NC-SA 4.0 非商用），
只借结构与分布，不借业务含义。

## WHY（不可变约束，越界即拒绝）

1. **V2 不做清单**：MCP 化、多智能体编排、前端界面、公网部署、第二域迁移、微调/训练、
   真实资金操作、真实企业数据、ECE 正式指标。任何「顺手加一下」的建议一律拒绝，推迟到 V2。
2. **金额只用整数分或 Decimal**：禁止 float 中间态；禁止 `abs(a-b) < 0.01` 这类兜底比较，
   相等就是相等。
3. **预匹配只判「平不平」，不判原因**：无 items 明细 / 无支付 / 作废状态 / 金额超容差 /
   账期不符 → 一律进残差，不许判对平。
4. **阈值只在 `configs/prematch.yaml`**：代码里不出现窗口天数、容差、费率等魔数。
5. **`docs/DESIGN.md` 是冻结基线**：不许改。要调整只能去 §10 降级项里找；找不到就是新增能力，推迟 V2。
6. **数字必须可追溯**：对外报告的每个数都要指回某个 `*_stats.json` 或报告小节；
   不许手填、不许拿估算当实测。
7. **API key 只从环境变量读**：不进仓库、不进镜像、不进日志；`.env` 已忽略，`.env.example` 只放空占位。

## HOW（环境与命令）

- 环境：WSL Ubuntu + Python 3.14 + uv 管理的 `.venv`。**没有 pip**，
  装包用 `uv pip install`，锁版本用 `uv pip freeze > requirements.txt`。
- 首次使用：`cp .env.example .env` 再填 `LLM_API_KEY`（W6 起才需要，现在留空即可）。
- 一条命令跑全链（构建 → 自检 → 预匹配 → 抽查 → 注入 → 校验 → 测试）：

      bash scripts/run_all.sh                    # 约 20 秒，失败即停
      SKIP_INJECT=1 bash scripts/run_all.sh      # 只跑基线部分

- 分步命令：

      python -m pipeline.build          # 三账 → data/*.parquet
      python -m pipeline.check          # 自检 → docs/build_check.md
      python -m pipeline.prematch       # → data/matched|residual.parquet + prematch_stats.json
      python -m pipeline.audit_matched  # 假对平抽查 → docs/false_match_audit.md
      python -m pipeline.prematch_grid  # 参数网格 → docs/prematch_grid.md
      python -m injector.generate       # → data/injected/ + manifest.jsonl + MANIFEST.sha256
      python -m injector.verify         # 清单校验：哈希 / 样本量 / 字段
      pytest -q                         # 单测

- 调试先看四处：`data/prematch_stats.json`（消除率与归因分布）、
  `docs/build_check.md`（三账一致性）、`docs/false_match_audit.md`（假对平）、
  `docs/prematch_grid.md`（参数敏感性）。

## 工作方式

- **先方案后动手**：涉及 2 个以上文件、或会改公共函数签名的改动，先说清改哪几处、为什么，
  等确认再写。
- **不自动提交**：不要执行 `git commit` / `git push`；提交信息由我确认，
  中文描述 + 英文类型前缀（feat / fix / docs / test）。
- **注释写为什么**：解释取舍与坑，不复述代码在做什么；注释用中文。
- **按计划推进时**：说「我要完成 DAYxx」= 先读计划文档当天那一条（不要通读），核对仓库现状再给方案；确认后**不代改代码**，只输出：目录树（仅新增/修改）→ 具体代码（**按依赖顺序自底向上输出，先底层模块再调用方和 `__init__.py`、最后单测**；新文件全文 / 小改给位置+上一行衔接代码 / 大改给位置+具体修改代码，无 `+/-`）→ 测试指令 → add/commit 指令，不输出其他无关内容。

## TEST（一轮迭代收口时统一验证）

一轮迭代可能同时动多个文件，**验证按迭代收口做一次**，不要每改一个文件就跑全量。
每轮结束按改动面选最小验证集：

| 改动面 | 必跑 |
|---|---|
| 三账构造 `pipeline/build.py` | `pytest tests/test_build.py` + `python -m pipeline.check`（9 条全过） |
| 预匹配 `pipeline/prematch*.py` | `pytest tests/test_prematch.py`；不改 config 时数字不能变（见下） |
| 注入 `injector/` | `pytest tests/test_injector.py` + `python -m injector.verify` + 同 seed 哈希一致 |
| 跨模块或拿不准 | `bash scripts/run_all.sh` |

基线数字（不改 `configs/prematch.yaml` 的前提下）：

- 基线 `data/`：对平 97166 / 残差 2275 / 消除率 97.71%
- 注入 `data/injected/`：对平 96357 / 残差 3084 / 消除率 96.90%，809 条注入单全部落残差且归因命中

其他铁律：

- 外部依赖：当前全链离线、不调 LLM，测试不需要 mock；将来接 LLM 用假 client 注入，
  禁止把真实 key 写进测试或仓库。
- 禁止为让测试变绿而改判据或放宽区间；确要调阈值，同步更新 `docs/NOTES.md` 与受影响的报告。
