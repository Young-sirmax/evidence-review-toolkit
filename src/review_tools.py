"""
第二人盲审复核与分歧裁决工具（Y 模块核心人工复核流）
严格遵循 L 的《04_标注规范与争议处理.md》：
1. make_blind：生成不含初标答案（无 expected_status / issue_type / adjudication_note）的盲审表
2. reconcile：比对 Y 填好的盲审表与初标，输出分歧清单供 L（法律负责人）终审裁决
"""
from __future__ import annotations
import argparse
import csv
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
L_CASES_DIR = ROOT / "data_from_L" / "团队发送版_20261202" / "评测卷宗集_民间借贷_10卷"
DATASETS_DIR = ROOT / "datasets"
REVIEW_DIR = ROOT / "review"

BLIND_COLUMNS = [
    "case_id", "case_type", "case_stage", "element_id", "待证事实",
    "evidence_id", "page", "block_id", "quote",
    "Y_status", "Y_issue_type", "Y_reason",
]

RECONCILE_COLUMNS = [
    "case_id", "case_type", "case_stage", "element_id", "待证事实",
    "初标_status", "初标_issue_type", "初标_note",
    "Y_status", "Y_issue_type", "Y_reason",
    "是否一致", "分歧归因", "L终审裁决状态", "L裁决理由", "裁决日期",
]


def _collect_csv_paths() -> List[Path]:
    paths: List[Path] = []
    for i in range(1, 11):
        p = L_CASES_DIR / f"ML-{i:03d}" / "03_要件标注.csv"
        if p.exists():
            paths.append(p)
    q02 = DATASETS_DIR / "Q-02" / "03_要件标注.csv"
    if q02.exists():
        paths.append(q02)
    for i in range(1, 4):
        sc = DATASETS_DIR / "sale_generalization" / f"SC-{i:03d}" / "03_要件标注.csv"
        if sc.exists():
            paths.append(sc)
    return paths


def make_blind() -> Path:
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    out_csv = REVIEW_DIR / "Y盲审复核表.csv"
    rows: List[List[str]] = []

    for csv_path in _collect_csv_paths():
        with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                rows.append([
                    r.get("case_id", ""),
                    r.get("case_type", ""),
                    r.get("case_stage", ""),
                    r.get("element_id", ""),
                    r.get("待证事实", ""),
                    r.get("evidence_id", ""),
                    r.get("page", ""),
                    r.get("block_id", ""),
                    r.get("quote", ""),
                    "",  # Y_status（留空由你本人独立填写）
                    "",  # Y_issue_type
                    "",  # Y_reason
                ])

    with out_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(BLIND_COLUMNS)
        w.writerows(rows)

    guide_md = REVIEW_DIR / "Y复核操作指引.md"
    guide_md.write_text(
        """# Y（第二人）独立盲审复核操作指引

> 请严格遵循《04_标注规范与争议处理.md》：复核时先看对应卷宗的 `01_卷内材料.md`（或 PDF），**不要先偷看原 CSV 的初标结果**，独立在 `Y盲审复核表.csv` 填写你自己的判断。

## 一、优先复核这 5 卷（覆盖所有核心场景与答辩演示案例）
1. **`ML-001`**：全链路主演示样板（含 V1 初始材料与 V2 补充材料阶段隔离）。
2. **`ML-009`**：Q-01 典型卷（证据冲突：合伙经营流水 vs 单笔借款主张）。
3. **`ML-010`**：Q-03 典型卷（证明力薄弱 / 人工确认后“因证据能力问题不予采信”边界）。
4. **`Q-02`**：Q-02 新增独立卷（证据缺口：约定 60,000 元但缺收条、仅 18,000 元第三方转账）。
5. **`SC-001`**：买卖合同纠纷泛化验证核心冲突卷（300 套签收 vs 450 套单方开票）。

## 二、每行怎么填（只需填最后 3 列）
1. **`Y_status`**（三选一，严格照抄字面）：
   - `已获充分支撑`：当前阶段材料清晰印证，且没有足以推翻该事实的重大冲突。
   - `支撑不足`：没材料、缺环节、有冲突，或只有单方/间接证明材料。
   - `因证据能力问题不予采信`：仅在卷宗里明确有“主体/载体无法核验、人工确认不采信”记录时才选（否则先选 `支撑不足`）。
2. **`Y_issue_type`**（当 `Y_status=支撑不足` 时填写，可多选并用 `;` 隔开）：
   - `证据冲突` / `证据缺口` / `证明力薄弱`
   - 若 `Y_status=已获充分支撑`，本列留空。
3. **`Y_reason`**（1 句话写清你的依据与判断理由）：
   - 例如：“有双方签字借款协议且被告答辩承认签署，但未见收条，欠缺交付闭环”。

## 三、填完后怎么提交给 L 终审裁决
把填好的 `review/Y盲审复核表.csv` 保存后，运行：
```bash
python src/review_tools.py reconcile
```
脚本会自动对比你的判断与初标，生成 `review/分歧清单_待L裁决.csv` 发给 L 做最终裁决！
""",
        encoding="utf-8",
    )
    print(f"盲审表已生成: {out_csv} (共 {len(rows)} 行，已严格剔除 expected_status/issue_type/adjudication_note)")
    print(f"操作指引已生成: {guide_md}")
    return out_csv


def _norm_set(s: str) -> set[str]:
    for sep in ("；", ",", "，"):
        s = s.replace(sep, ";")
    return {x.strip() for x in s.split(";") if x.strip()}


def reconcile(blind_csv: Path | None = None) -> Path:
    blind_path = blind_csv or (REVIEW_DIR / "Y盲审复核表.csv")
    if not blind_path.exists():
        raise FileNotFoundError(f"未找到盲审表: {blind_path}")

    gold_rows: List[Dict[str, str]] = []
    for csv_path in _collect_csv_paths():
        with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
            gold_rows.extend(list(csv.DictReader(f)))

    with blind_path.open("r", encoding="utf-8-sig", newline="") as f:
        blind_rows = list(csv.DictReader(f))

    out_csv = REVIEW_DIR / "分歧清单_待L裁决.csv"
    disagreements: List[List[str]] = []
    filled = 0
    agreed = 0

    for g, b in zip(gold_rows, blind_rows):
        y_st = (b.get("Y_status") or "").strip()
        y_iss = (b.get("Y_issue_type") or "").strip()
        y_rsn = (b.get("Y_reason") or "").strip()
        if not y_st:
            continue
        filled += 1
        g_st = (g.get("expected_status") or "").strip()
        g_iss = (g.get("issue_type") or "").strip()
        same = (y_st == g_st) and (_norm_set(y_iss) == _norm_set(g_iss))
        if same:
            agreed += 1
        else:
            disagreements.append([
                g.get("case_id", ""),
                g.get("case_type", ""),
                g.get("case_stage", ""),
                g.get("element_id", ""),
                g.get("待证事实", ""),
                g_st,
                g_iss,
                g.get("adjudication_note", ""),
                y_st,
                y_iss,
                y_rsn,
                "否",
                "待归因（可选：事实抽取/要件边界/证据关联/状态档位/规范版本）",
                "",
                "",
                "",
            ])

    with out_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(RECONCILE_COLUMNS)
        w.writerows(disagreements)

    print(f"比对完成: 已填写 {filled} 行，一致 {agreed} 行，分歧 {len(disagreements)} 行 -> {out_csv}")
    return out_csv


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="第二人盲审复核与分歧比对工具")
    ap.add_argument("action", choices=["make_blind", "reconcile"], help="make_blind 生成盲审表; reconcile 比对分歧")
    ap.add_argument("--blind-csv", type=str, default=None, help="已填写的盲审表路径")
    args = ap.parse_args()

    if args.action == "make_blind":
        make_blind()
    else:
        reconcile(Path(args.blind_csv) if args.blind_csv else None)
