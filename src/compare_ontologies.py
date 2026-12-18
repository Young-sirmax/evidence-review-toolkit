"""
本体自动构建与人工校准量化对比脚本（Y 模块进阶验收引擎）
对比维度：
- 1号（手工构建本体） vs 2a（纯 AI 自动构建草稿） vs 2b（人机协同校准版）
- 自动按共有卷宗交集对齐（无缝兼容全量 14 卷与 5 卷核心子集）
- 自动拆分为「全量 / 主案由（民间借贷）/ 泛化案由（买卖合同 SC-*）」三组指标
- 输出建模成本对比、2a→2b 人工校准增益与失败模式、1号 vs 2b 结论一致率
"""
from __future__ import annotations
import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from evaluator import (  # noqa: E402
    _discover_case_dirs,
    evaluate_records,
    load_batch_meta,
    load_gold,
    load_predictions,
)


VERSION_LABELS = {
    "manual_1": "1号·手工构建本体",
    "auto_2a": "2a·纯AI自动草稿",
    "auto_2b": "2b·人工校准版",
}


def _filter_by_cases(rows: List[Dict[str, Any]], case_ids: set[str]) -> List[Dict[str, Any]]:
    return [r for r in rows if r.get("case_id") in case_ids]


def _split_by_domain(rows: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """按案由/编号拆分为民间借贷（主案由）与买卖合同（泛化案由 SC-*）。"""
    loan_rows: List[Dict[str, Any]] = []
    sale_rows: List[Dict[str, Any]] = []
    for r in rows:
        cid = (r.get("case_id") or "").upper()
        ctype = r.get("case_type") or ""
        eid = r.get("element_id") or ""
        if cid.startswith("SC-") or ("买卖" in ctype) or eid.startswith("Sale:"):
            sale_rows.append(r)
        else:
            loan_rows.append(r)
    return loan_rows, sale_rows


def _compute_pairwise_agreement(
    rows_a: List[Dict[str, Any]],
    rows_b: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """按 (case_id, case_stage, element_id) 组内顺序计算两版本结论一致率。"""
    group_a: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = defaultdict(list)
    group_b: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = defaultdict(list)
    for r in rows_a:
        group_a[(r["case_id"], r["case_stage"], r["element_id"])].append(r)
    for r in rows_b:
        group_b[(r["case_id"], r["case_stage"], r["element_id"])].append(r)

    shared_keys = sorted(set(group_a.keys()) & set(group_b.keys()))
    total_pairs = 0
    same_status = 0
    disagreements: List[Dict[str, Any]] = []

    for k in shared_keys:
        la, lb = group_a[k], group_b[k]
        for idx in range(min(len(la), len(lb))):
            total_pairs += 1
            sa, sb = la[idx].get("status"), lb[idx].get("status")
            if sa == sb:
                same_status += 1
            else:
                disagreements.append({
                    "case_id": k[0],
                    "case_stage": k[1],
                    "element_id": k[2],
                    "status_a": sa,
                    "status_b": sb,
                })

    return {
        "compared_pairs": total_pairs,
        "same_status_count": same_status,
        "agreement_rate": round(same_status / total_pairs, 4) if total_pairs else 0.0,
        "disagreement_count": len(disagreements),
        "sample_disagreements": disagreements[:10],
    }


def _summarize_eval(rep: Dict[str, Any]) -> Dict[str, Any]:
    ca = rep.get("citation_audit") or {}
    eng = rep.get("engineering_diagnostics") or {}
    return {
        "total_rows": rep["total_rows"],
        "core_elements_total": rep["core_elements_total"],
        "core_elements_correct": rep["core_elements_correct"],
        "core_element_accuracy": rep["core_element_accuracy"],
        "condition_elements_total": rep["condition_elements_total"],
        "condition_elements_correct": rep["condition_elements_correct"],
        "condition_element_accuracy": rep["condition_element_accuracy"],
        "citation_traceable_rate": rep["citation_traceable_rate"],
        "issue_type_recall": rep["issue_type_recall"],
        "pred_evidence_citation_rate": ca.get("pred_evidence_citation_rate", 0.0),
        "pred_searched_only": ca.get("pred_searched_only", 0),
        "unmapped_element_ids": rep.get("unmapped_element_ids", []),
        "error_count": rep["error_count"],
        "error_type_counts": rep.get("error_type_counts", {}),
        "mode": eng.get("mode"),
        "reproducibility_rate": eng.get("reproducibility_rate"),
    }


def compare_versions(
    gold_rows: List[Dict[str, Any]],
    preds_by_ver: Dict[str, List[Dict[str, Any]]],
    metas_by_ver: Dict[str, Optional[Dict[str, Any]]],
    cost_data: Optional[Dict[str, Any]] = None,
    intersect_cases: bool = True,
) -> Dict[str, Any]:
    gold_cases = {r["case_id"] for r in gold_rows if r.get("case_id")}

    if intersect_cases and len(preds_by_ver) >= 2:
        shared_cases = set(gold_cases)
        for rows in preds_by_ver.values():
            ver_cases = {r["case_id"] for r in rows if r.get("case_id")}
            if ver_cases:
                shared_cases &= ver_cases
    else:
        shared_cases = set(gold_cases)

    eval_gold = _filter_by_cases(gold_rows, shared_cases)
    loan_gold, sale_gold = _split_by_domain(eval_gold)

    all_adjudicated = bool(eval_gold) and all(g.get("review_status") == "已裁决" for g in eval_gold)
    gold_status_note = (
        "基于团队终审已裁决金标准"
        if all_adjudicated
        else "基于待复核初标，不是金标准准确率（仅用于流水线对比与阶段调优）"
    )

    versions_out: Dict[str, Any] = {}
    filtered_preds: Dict[str, List[Dict[str, Any]]] = {}

    for ver, rows in preds_by_ver.items():
        f_rows = _filter_by_cases(rows, shared_cases)
        filtered_preds[ver] = f_rows
        loan_pred, sale_pred = _split_by_domain(f_rows)

        rep_all = evaluate_records(eval_gold, f_rows, batch_meta=metas_by_ver.get(ver))
        rep_loan = evaluate_records(loan_gold, loan_pred) if loan_gold else None
        rep_sale = evaluate_records(sale_gold, sale_pred) if sale_gold else None

        ver_cost = (cost_data or {}).get(ver) or {}
        versions_out[ver] = {
            "label": VERSION_LABELS.get(ver, ver),
            "cost": ver_cost,
            "overall": _summarize_eval(rep_all),
            "main_loan": _summarize_eval(rep_loan) if rep_loan else None,
            "generalization_sale": _summarize_eval(rep_sale) if rep_sale else None,
        }

    # 2a -> 2b 人工校准增益与失败模式
    calibration_gain: Optional[Dict[str, Any]] = None
    if "auto_2a" in versions_out and "auto_2b" in versions_out:
        o2a = versions_out["auto_2a"]["overall"]
        o2b = versions_out["auto_2b"]["overall"]
        calibration_gain = {
            "delta_core_accuracy": round(o2b["core_element_accuracy"] - o2a["core_element_accuracy"], 4),
            "delta_citation_traceable_rate": round(o2b["citation_traceable_rate"] - o2a["citation_traceable_rate"], 4),
            "delta_issue_recall": round(o2b["issue_type_recall"] - o2a["issue_type_recall"], 4),
            "errors_reduced": o2a["error_count"] - o2b["error_count"],
            "draft_2a_failure_modes": o2a["error_type_counts"],
            "calibrated_2b_remaining_errors": o2b["error_type_counts"],
        }

    # 1号 vs 2b 结论一致性
    agreement_1_vs_2b: Optional[Dict[str, Any]] = None
    if "manual_1" in filtered_preds and "auto_2b" in filtered_preds:
        agreement_1_vs_2b = _compute_pairwise_agreement(
            filtered_preds["manual_1"],
            filtered_preds["auto_2b"],
        )

    return {
        "disclaimer": "智能辅助、仅供参考",
        "gold_status_note": gold_status_note,
        "intersect_cases_mode": intersect_cases,
        "evaluated_case_count": len(shared_cases),
        "evaluated_case_ids": sorted(shared_cases),
        "evaluated_gold_rows": len(eval_gold),
        "versions": versions_out,
        "calibration_gain_2a_to_2b": calibration_gain,
        "agreement_1_vs_2b": agreement_1_vs_2b,
    }


def _pct(val: Optional[float]) -> str:
    if val is None:
        return "-"
    return f"{val * 100:.2f}%"


def _fmt_edits(cost: Dict[str, Any]) -> str:
    edits = cost.get("human_edits_by_layer")
    if not isinstance(edits, dict):
        return "-"
    sem = edits.get("semantic", "-")
    log = edits.get("logic", "-")
    exe = edits.get("execution", "-")
    return f"语义:{sem} / 逻辑:{log} / 执行:{exe}"


def render_comparison_markdown(comp: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append("# 本体自动构建与人工校准量化对比报告（1号 vs 2a vs 2b）")
    lines.append("")
    lines.append(f"> **合规声明**：{comp['disclaimer']}  ")
    lines.append(f"> **标注口径说明**：{comp['gold_status_note']}")
    lines.append("")
    lines.append(
        f"- **对齐评测范围**：共 **{comp['evaluated_case_count']} 卷**（{comp['evaluated_gold_rows']} 条标注行）："
        + "`" + ", ".join(comp["evaluated_case_ids"]) + "`"
    )
    lines.append("")

    versions = comp["versions"]
    ver_keys = [k for k in ("manual_1", "auto_2a", "auto_2b") if k in versions]

    lines.append("## 1. 综合效果与建模成本对比（全量对齐卷宗）")
    lines.append("")
    lines.append("| 本体版本 | 建模耗时(分钟) | 人工修改次数(语义/逻辑/执行) | 核心要件准确率 | 依据可定位率 | 问题类型召回率 | 错误条数 |")
    lines.append("|---|---:|---|---:|---:|---:|---:|")
    for k in ver_keys:
        v = versions[k]
        o = v["overall"]
        c = v.get("cost") or {}
        mins = c.get("build_minutes", "-")
        lines.append(
            f"| **{v['label']}** | {mins} | {_fmt_edits(c)} | "
            f"**{_pct(o['core_element_accuracy'])}** ({o['core_elements_correct']}/{o['core_elements_total']}) | "
            f"{_pct(o['citation_traceable_rate'])} | {_pct(o['issue_type_recall'])} | {o['error_count']} |"
        )
    lines.append("")

    lines.append("## 2. 分案由对比：主案由（民间借贷）vs 泛化案由（买卖合同）")
    lines.append("")
    lines.append("| 本体版本 | 民间借贷·核心准确率 | 民间借贷·依据可定位率 | 买卖合同(泛化)·核心准确率 | 买卖合同(泛化)·依据可定位率 |")
    lines.append("|---|---:|---:|---:|---:|")
    for k in ver_keys:
        v = versions[k]
        ml = v.get("main_loan")
        sc = v.get("generalization_sale")
        ml_acc = f"{_pct(ml['core_element_accuracy'])} ({ml['core_elements_correct']}/{ml['core_elements_total']})" if ml else "-"
        ml_cit = _pct(ml["citation_traceable_rate"]) if ml else "-"
        sc_acc = f"{_pct(sc['core_element_accuracy'])} ({sc['core_elements_correct']}/{sc['core_elements_total']})" if sc else "-"
        sc_cit = _pct(sc["citation_traceable_rate"]) if sc else "-"
        lines.append(f"| **{v['label']}** | {ml_acc} | {ml_cit} | {sc_acc} | {sc_cit} |")
    lines.append("")

    gain = comp.get("calibration_gain_2a_to_2b")
    if gain:
        lines.append("## 3. 人机协同校准增益与纯 AI 失败模式（2a → 2b）")
        lines.append("")
        lines.append(f"- **核心要件准确率提升**：`{gain['delta_core_accuracy'] * 100:+.2f}%`")
        lines.append(f"- **依据可定位率提升**：`{gain['delta_citation_traceable_rate'] * 100:+.2f}%`")
        lines.append(f"- **问题类型召回率提升**：`{gain['delta_issue_recall'] * 100:+.2f}%`")
        lines.append(f"- **减少错误条数**：`{gain['errors_reduced']:+d}` 条")
        lines.append(
            f"- **2a 纯 AI 草稿暴露的失败模式**：`{json.dumps(gain['draft_2a_failure_modes'], ensure_ascii=False)}`"
        )
        lines.append(
            f"- **2b 校准后残余错误分布**：`{json.dumps(gain['calibrated_2b_remaining_errors'], ensure_ascii=False)}`"
        )
        lines.append("")

    agree = comp.get("agreement_1_vs_2b")
    if agree:
        lines.append("## 4. 一致性对比（1号手工版 vs 2b 人工校准版）")
        lines.append("")
        lines.append(
            f"- **逐条要件结论一致率**：**{_pct(agree['agreement_rate'])}** "
            f"（{agree['same_status_count']}/{agree['compared_pairs']} 条完全一致，分歧 {agree['disagreement_count']} 条）"
        )
        if agree["sample_disagreements"]:
            lines.append("")
            lines.append("| 卷宗 | 阶段 | 要件 ID | 1号手工版结论 | 2b校准版结论 |")
            lines.append("|---|---|---|---|---|")
            for d in agree["sample_disagreements"]:
                lines.append(
                    f"| {d['case_id']} | {d['case_stage']} | `{d['element_id']}` | {d['status_a']} | {d['status_b']} |"
                )
        lines.append("")

    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="华宇证据审查系统 · 本体三方量化对比引擎（1号 vs 2a vs 2b）")
    parser.add_argument("--gold-dirs", nargs="+", required=True, help="真值卷宗目录列表（递归查找03_要件标注.csv）")
    parser.add_argument("--manual-pred", type=str, default=None, help="1号手工本体预测结果路径（JSON/CSV）")
    parser.add_argument("--auto-draft-pred", type=str, default=None, help="2a纯AI草稿预测结果路径（JSON/CSV）")
    parser.add_argument("--auto-calibrated-pred", type=str, default=None, help="2b人工校准版预测结果路径（JSON/CSV）")
    parser.add_argument("--cost-json", type=str, default=None, help="建模耗时与三层修改次数记录JSON")
    parser.add_argument("--no-intersect-cases", action="store_true", help="关闭共有卷宗交集对齐（默认开启以保证公平对比）")
    parser.add_argument("--out-json", type=str, default=None, help="输出对比报告JSON路径")
    parser.add_argument("--out-md", type=str, default=None, help="输出中文Markdown对比报告路径")
    args = parser.parse_args()

    ver_paths = {
        "manual_1": args.manual_pred,
        "auto_2a": args.auto_draft_pred,
        "auto_2b": args.auto_calibrated_pred,
    }
    provided = {k: v for k, v in ver_paths.items() if v}
    if not provided:
        raise SystemExit("错误：至少需要提供一个预测结果文件（--manual-pred / --auto-draft-pred / --auto-calibrated-pred）。")

    dirs = _discover_case_dirs(args.gold_dirs)
    gold_rows = load_gold(dirs)
    preds_by_ver = {k: load_predictions(v) for k, v in provided.items()}
    metas_by_ver = {k: load_batch_meta(v) for k, v in provided.items()}
    cost_data = json.loads(Path(args.cost_json).read_text(encoding="utf-8-sig")) if args.cost_json else None

    comp = compare_versions(
        gold_rows=gold_rows,
        preds_by_ver=preds_by_ver,
        metas_by_ver=metas_by_ver,
        cost_data=cost_data,
        intersect_cases=not args.no_intersect_cases,
    )

    if args.out_json:
        p = Path(args.out_json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(comp, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.out_md:
        p = Path(args.out_md)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(render_comparison_markdown(comp), encoding="utf-8")

    print(json.dumps(comp, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
