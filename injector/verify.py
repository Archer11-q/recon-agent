"""注入清单校验 —— 哈希一直 / 每类样本量达标 / 字段完整 / 单号不重复。

用法：
    python -m injector.verify
    python -m injector.verify --dir data/injected --config injector/config.yaml
退出码：0 全过；1 有不过项

判据出处：
    设计文档 §5.5「生成器规格」：主线每类 80–120 条；holdout 每类 30–50 条；
    复合注入双因素 60 条、三因素 30 条；同一 seed 必须得到同一份清单（哈希一致）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

import yaml

DATA_DIR = Path("data/injected")
CONFIG_PATH = Path("injector/config.yaml")

# 设计文档给定的样本量区间（是判据，不是可调参数，所以写死）
MAIN_MIN, MAIN_MAX = 80, 120
HOLDOUT_MIN, HOLDOUT_MAX = 30, 50

# 每条清单必须有的字段
REQUIRED_FIELDS = (
    "diff_id",
    "order_id",
    "type",
    "params",
    "expected_reason",
    "expected_evidence",
    "injected_at",
    "generator_version",
    "seed",
)


def load_manifest(path: Path) -> list[dict]:
    """逐行读 manifest.jsonl；坏行直接抛，别让校验建立在半份清单上。"""
    rows = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise SystemExit(f"[verify] manifest 第 {i} 行不是合法 JSON：{exc}") from exc
    return rows


def check_hash(manifest_path: Path, sha_path: Path) -> tuple[str, str, str, bool]:
    """清单内容的 sha256 必须等于 MANIFEST.sha256 里记的值。"""
    digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    expected = sha_path.read_text(encoding="utf-8").strip() if sha_path.exists() else ""
    return ("manifest 哈希 == MANIFEST.sha256", expected[:12] or "(缺失)", digest[:12],
            bool(expected) and digest == expected)


def check_counts(rows: list[dict], cfg: dict,
                 main_range: tuple[int, int], holdout_range: tuple[int, int]) -> list[tuple]:
    """按类统计条数：主线 / holdout 看区间，复合看 config 里声明的条数。"""
    counts = Counter(row["type"] for row in rows)
    out = []

    for name in cfg.get("classes", {}):
        lo, hi = main_range
        n = counts.get(name, 0)
        out.append((f"主线 {name} ∈ [{lo}, {hi}]", f"[{lo}, {hi}]", str(n), lo <= n <= hi))

    for name in cfg.get("holdout", {}):
        lo, hi = holdout_range
        n = counts.get(name, 0)
        out.append((f"holdout {name} ∈ [{lo}, {hi}]", f"[{lo}, {hi}]", str(n), lo <= n <= hi))

    for subtype, spec in cfg.get("compound", {}).items():
        want = int(spec["count"])
        got = sum(1 for row in rows if row["type"] == "compound"
                  and int(row["params"].get("parts", 0)) == int(spec["params"]["components"]))
        out.append((f"复合 {subtype} == {want}", str(want), str(got), got == want))

    return out


def check_fields(rows: list[dict], seed: int) -> list[tuple]:
    """字段完整性、diff_id 唯一、order_id 唯一、seed 与 config 一致。"""
    missing = sum(1 for row in rows for field in REQUIRED_FIELDS if field not in row)
    ids = [row["diff_id"] for row in rows]
    orders = [row["order_id"] for row in rows]
    seeds = {row["seed"] for row in rows}

    return [
        ("必需字段齐全", "0 缺失", f"{missing} 缺失", missing == 0),
        ("diff_id 唯一", str(len(ids)), str(len(set(ids))), len(ids) == len(set(ids))),
        ("order_id 不重复（各类互不重叠）", str(len(orders)), str(len(set(orders))),
         len(orders) == len(set(orders))),
        ("seed 与 config 一致", str(seed), str(sorted(seeds)), seeds == {seed}),
    ]


def check_reasons(rows: list[dict]) -> list[tuple]:
    """holdout 必须带 is_holdout 标记，复合必须带 expected_reasons —— 后续评测要用。"""
    holdout = sum(1 for row in rows if row.get("is_holdout"))
    compound = [row for row in rows if row.get("is_compound")]
    bad = sum(1 for row in compound if not row.get("expected_reasons"))

    return [
        ("holdout 单带 is_holdout 标记", ">0", str(holdout), holdout > 0),
        ("复合单都带 expected_reasons", "0 缺失", f"{bad} 缺失", bad == 0),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="注入清单校验")
    parser.add_argument("--dir", type=Path, default=DATA_DIR)
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    # 区间留了覆盖口，只给测试用；生产校验一律用默认值（设计文档的判据）
    parser.add_argument("--main-range", type=int, nargs=2, default=[MAIN_MIN, MAIN_MAX])
    parser.add_argument("--holdout-range", type=int, nargs=2, default=[HOLDOUT_MIN, HOLDOUT_MAX])
    args = parser.parse_args()

    manifest_path = args.dir / "manifest.jsonl"
    if not manifest_path.exists():
        raise SystemExit(f"[verify] 找不到 {manifest_path}，先跑 python -m injector.generate")

    cfg = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    seed = int(cfg["seed"])
    rows = load_manifest(manifest_path)

    checks = [check_hash(manifest_path, args.dir / "MANIFEST.sha256")]
    checks += check_counts(rows, cfg, tuple(args.main_range), tuple(args.holdout_range))
    checks += check_fields(rows, seed)
    checks += check_reasons(rows)

    for name, want, got, ok in checks:
        print(f"[{'通过' if ok else '不通过'}] {name}：期望 {want} / 实际 {got}")

    passed = sum(1 for *_, ok in checks if ok)
    print(f"\n{passed}/{len(checks)} 通过｜清单 {len(rows)} 条")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())