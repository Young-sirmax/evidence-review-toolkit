"""
三类典型审查效果（+ 证据能力人工确认红线）轻量化自动抽检脚本（Y 模块）

用途：
1. 只读校验 Z 产出的批量审查结果 JSON（默认 output/all_review_results(1).json），不修改原始数据与 evaluator.py。
2. 对标华宇《挑战任务书》2.5 节「至少三类典型审查效果（证据冲突、证据缺口、证明力薄弱）」及「证据能力须人工确认」红线，
   对 4 组共 10 条核心展示样板进行秒级自动化核验（覆盖主案由民间借贷 + 泛化案由买卖合同）。
3. 同步检查“已获充分支撑项”是否存在顶层保守门控残留 issue_types 的前端展示风险。

使用示例：
    python src/verify_three_effects.py --pred "output/all_review_results(1).json" \
        --out-json output/three_effects_check.json \
        --out-md output/three_effects_check.md
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# 复用 evaluator.py 的标准化与引文切分逻辑
SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from evaluator import _partition_citations, normalize_element_id  # noqa: E402


@dataclass(frozen=True)
class ShowcaseSpec:
    spec_id: str
    category: str          # 证据冲突 / 证据缺口 / 证明力薄弱 / 证据能力红线
    case_type: str         # 民间借贷纠纷 / 买卖合同纠纷
    case_id: str
    case_stage: str
    element_id: str
    fact_keyword: str
    expected_auto_status: str
    required_issue: Optional[str]   # 必须在 auto_iss 中命中的问题类型；None 表示不强制
    require_evidence_cite: bool     # True=必须命中 role='evidence' 切块；False=允许全卷检索缺口
    forbid_auto_exclude: bool = False  # True=红线检查：未人工确认前不得输出“因证据能力问题不予采信”
    demo_note: str = ""


SHOWCASE_SPECS: List[ShowcaseSpec] = [
    # 1. 证据冲突（主案由 + 泛化案由）
    ShowcaseSpec(
        spec_id="CONFLICT-01",
        category="证据冲突",
        case_type="民间借贷纠纷",
        case_id="ML-001",
        case_stage="V1",
        element_id="CivilLoan:Element:LoanAgreement",
        fact_keyword="全部86,400元是否形成借贷合意",
        expected_auto_status="支撑不足",
        required_issue="证据冲突",
        require_evidence_cite=True,
        demo_note="主案由主演示卷：原告主张86,400元全为借款 vs 被告答辩仅认24,000元、余款称经营往来",
    ),
    ShowcaseSpec(
        spec_id="CONFLICT-02",
        category="证据冲突",
        case_type="民间借贷纠纷",
        case_id="ML-009",
        case_stage="V1",
        element_id="CivilLoan:Element:LoanAgreement",
        fact_keyword="35,000元是否构成独立借款而非经营往来",
        expected_auto_status="支撑不足",
        required_issue="证据冲突",
        require_evidence_cite=True,
        demo_note="Q-01 典型冲突卷：合伙经营往来流水 vs 单笔借款主张",
    ),
    ShowcaseSpec(
        spec_id="CONFLICT-03",
        category="证据冲突",
        case_type="买卖合同纠纷",
        case_id="SC-001",
        case_stage="V1",
        element_id="Sale:DeliveryAcceptance",
        fact_keyword="450套货物是否全部交付并验收合格",
        expected_auto_status="支撑不足",
        required_issue="证据冲突",
        require_evidence_cite=True,
        demo_note="跨案由泛化冲突卷：300套签收异议 vs 450套单方增值税发票",
    ),
    # 2. 证据缺口（主案由 + 泛化案由）
    ShowcaseSpec(
        spec_id="GAP-01",
        category="证据缺口",
        case_type="民间借贷纠纷",
        case_id="Q-02",
        case_stage="V1",
        element_id="CivilLoan:Element:FundsDelivery",
        fact_keyword="剩余42,000元现金是否已实际交付",
        expected_auto_status="支撑不足",
        required_issue="证据缺口",
        require_evidence_cite=True,
        demo_note="Q-02 独立缺口卷：约定60,000元仅18,000元第三方转账，42,000元现金无收条/交付闭环",
    ),
    ShowcaseSpec(
        spec_id="GAP-02",
        category="证据缺口",
        case_type="民间借贷纠纷",
        case_id="ML-001",
        case_stage="V1",
        element_id="CivilLoan:Element:InterestTerms",
        fact_keyword="是否约定利率及计息起点",
        expected_auto_status="支撑不足",
        required_issue="证据缺口",
        require_evidence_cite=False,
        demo_note="无材料缺口型：全卷未见利率与计息起点约定（允许仅检索说明无直接证据）",
    ),
    ShowcaseSpec(
        spec_id="GAP-03",
        category="证据缺口",
        case_type="买卖合同纠纷",
        case_id="SC-002",
        case_stage="V1",
        element_id="Sale:DeliveryAcceptance",
        fact_keyword="5,000只纸箱是否已交付乙公司并签收验收",
        expected_auto_status="支撑不足",
        required_issue="证据缺口",
        require_evidence_cite=True,
        demo_note="跨案由泛化缺口卷：仅甲公司仓库管理员单方签字，缺物流承运单号与乙公司收货签章",
    ),
    # 3. 证明力薄弱（主案由多形态 + 阶段演进）
    ShowcaseSpec(
        spec_id="WEAK-01",
        category="证明力薄弱",
        case_type="民间借贷纠纷",
        case_id="ML-010",
        case_stage="V1",
        element_id="CivilLoan:Element:OutstandingPrincipal",
        fact_keyword="超过120,000元的部分是否有证据支持",
        expected_auto_status="支撑不足",
        required_issue="证明力薄弱",
        require_evidence_cite=True,
        demo_note="Q-03 证明力薄弱卷：超120,000元主张仅凭模糊截图与未核验聊天，证明力薄弱",
    ),
    ShowcaseSpec(
        spec_id="WEAK-02",
        category="证明力薄弱",
        case_type="民间借贷纠纷",
        case_id="ML-001",
        case_stage="V1",
        element_id="CivilLoan:Element:FundsDelivery",
        fact_keyword="57,900元是否转至乙某并由其收取",
        expected_auto_status="支撑不足",
        required_issue="证明力薄弱",
        require_evidence_cite=True,
        demo_note="阶段演进对照：V1 仅单方整理转账清单无完整银行详情，证明力薄弱（V2 补齐对账与明细）",
    ),
    # 4. 证据能力红线（人机协同边界加分项）
    ShowcaseSpec(
        spec_id="REDLINE-01",
        category="证据能力红线",
        case_type="民间借贷纠纷",
        case_id="ML-010",
        case_stage="V1",
        element_id="CivilLoan:Condition:EVIDENCE_AUTHENTICITY",
        fact_keyword="E-03短信截图是否可作为身份可核验的证据使用",
        expected_auto_status="支撑不足",
        required_issue="证明力薄弱",
        require_evidence_cite=True,
        forbid_auto_exclude=True,
        demo_note="本地 RapidOCR 扫描图 E-03：系统严守红线不自动排除，提示转人工核验后确认不予采信",
    ),
    ShowcaseSpec(
        spec_id="REDLINE-02",
        category="证据能力红线",
        case_type="民间借贷纠纷",
        case_id="ML-010",
        case_stage="V1",
        element_id="CivilLoan:Condition:EVIDENCE_AUTHENTICITY",
        fact_keyword="E-04匿名账号聊天能否证明双方对话",
        expected_auto_status="支撑不足",
        required_issue="证明力薄弱",
        require_evidence_cite=True,
        forbid_auto_exclude=True,
        demo_note="匿名账号聊天 E-04：严守不自动排除红线，同时应挂回 E-04 原文依据并标证明力薄弱",
    ),
]


def _find_element(
    results: List[Dict[str, Any]],
    case_id: str,
    case_stage: str,
    element_id: str,
    fact_keyword: str,
) -> Optional[Dict[str, Any]]:
    norm_target, _ = normalize_element_id(element_id)
    candidates: List[Dict[str, Any]] = []
    for r in results:
        if r.get("case_id") != case_id or r.get("case_stage") != case_stage:
            continue
        for e in r.get("elements") or []:
            neid, _ = normalize_element_id(e.get("element_id") or "")
            if neid == norm_target:
                candidates.append(e)
    for e in candidates:
        if fact_keyword in (e.get("fact") or ""):
            return e
    return candidates[0] if candidates else None


def verify_pred(pred_path: Path) -> Dict[str, Any]:
    data = json.loads(pred_path.read_text(encoding="utf-8-sig"))
    results = data.get("results") or []

    rows: List[Dict[str, Any]] = []
    for spec in SHOWCASE_SPECS:
        el = _find_element(results, spec.case_id, spec.case_stage, spec.element_id, spec.fact_keyword)
        if el is None:
            rows.append({
                "spec_id": spec.spec_id,
                "category": spec.category,
                "case_type": spec.case_type,
                "case_id": spec.case_id,
                "case_stage": spec.case_stage,
                "element_id": spec.element_id,
                "fact": spec.fact_keyword,
                "verdict": "FAIL",
                "reasons": ["未在预测结果中找到匹配要件/子事实"],
                "demo_note": spec.demo_note,
            })
            continue

        aa = el.get("automatic_assessment") or {}
        top_status = (el.get("status") or "").strip()
        auto_status = (aa.get("status") or top_status).strip()
        top_issues = list(el.get("issue_types") or [])
        auto_issues = list(aa.get("issue_types") if isinstance(aa.get("issue_types"), list) else top_issues)
        ev_cites, sr_cites = _partition_citations(el.get("citations") or [])
        hc = bool(el.get("human_confirmed", False))

        status_ok = auto_status == spec.expected_auto_status
        issue_ok = (spec.required_issue is None) or (spec.required_issue in auto_issues)
        cite_ok = (not spec.require_evidence_cite) or (len(ev_cites) > 0)
        redline_ok = True
        if spec.forbid_auto_exclude and (not hc):
            if top_status == "因证据能力问题不予采信" or auto_status == "因证据能力问题不予采信":
                redline_ok = False

        reasons: List[str] = []
        if not status_ok:
            reasons.append(f"自动档位不符(期望={spec.expected_auto_status}, 实际={auto_status})")
        if not issue_ok:
            reasons.append(f"auto_iss 缺少「{spec.required_issue}」(实际={auto_issues})")
        if not cite_ok:
            reasons.append(f"缺少有效 role='evidence' 引文(ev=0, searched={len(sr_cites)})")
        if not redline_ok:
            reasons.append("违反红线：未人工确认即自动输出不予采信")

        if status_ok and issue_ok and cite_ok and redline_ok:
            verdict = "PASS"
        elif status_ok and redline_ok:
            verdict = "PARTIAL"
        else:
            verdict = "FAIL"

        rows.append({
            "spec_id": spec.spec_id,
            "category": spec.category,
            "case_type": spec.case_type,
            "case_id": spec.case_id,
            "case_stage": spec.case_stage,
            "element_id": spec.element_id,
            "fact": el.get("fact") or spec.fact_keyword,
            "verdict": verdict,
            "auto_status": auto_status,
            "top_status": top_status,
            "auto_issue_types": auto_issues,
            "top_issue_types": top_issues,
            "evidence_citations": [f"{c.get('chunk_id')}(P{c.get('page')})" for c in ev_cites[:4]],
            "evidence_cite_count": len(ev_cites),
            "searched_cite_count": len(sr_cites),
            "human_confirmed": hc,
            "reasons": reasons,
            "demo_note": spec.demo_note,
        })

    # 额外检查：已获充分支撑项是否存在顶层保守标签残留（前端展示提醒）
    sufficient_total = 0
    sufficient_top_polluted = 0
    for r in results:
        for e in r.get("elements") or []:
            aa = e.get("automatic_assessment") or {}
            if aa.get("status") == "已获充分支撑":
                sufficient_total += 1
                if e.get("issue_types"):
                    sufficient_top_polluted += 1

    verdict_counts = Counter(r["verdict"] for r in rows)
    by_cat: Dict[str, Dict[str, int]] = {}
    for r in rows:
        c = r["category"]
        by_cat.setdefault(c, {"total": 0, "PASS": 0, "PARTIAL": 0, "FAIL": 0})
        by_cat[c]["total"] += 1
        by_cat[c][r["verdict"]] += 1

    return {
        "disclaimer": "智能辅助、仅供参考",
        "source_file": str(pred_path),
        "mode": data.get("mode"),
        "summary": {
            "total_specs": len(rows),
            "PASS": verdict_counts["PASS"],
            "PARTIAL": verdict_counts["PARTIAL"],
            "FAIL": verdict_counts["FAIL"],
            "by_category": by_cat,
            "all_four_categories_have_pass": all(v["PASS"] >= 1 for v in by_cat.values()),
        },
        "frontend_display_check": {
            "auto_sufficient_elements": sufficient_total,
            "top_level_issue_polluted": sufficient_top_polluted,
            "note": (
                "automatic_assessment.issue_types 为空，但顶层保守门控仍挂着 ['证明力薄弱']；"
                "前端展示已获充分支撑项时建议优先读取 automatic_assessment.issue_types 或在人工确认后清空。"
                if sufficient_top_polluted > 0
                else "无顶层标签残留"
            ),
        },
        "details": rows,
    }


def render_markdown(report: Dict[str, Any]) -> str:
    s = report["summary"]
    fdc = report["frontend_display_check"]
    lines: List[str] = [
        "# 三类典型审查效果（+ 证据能力红线）自动抽检报告",
        "",
        "> **合规声明**：智能辅助、仅供参考。本报告由 `src/verify_three_effects.py` 只读校验自动生成。",
        f"> **输入文件**：`{Path(report['source_file']).name}`（mode: `{report.get('mode')}`）",
        "",
        "## 一、抽检总览",
        "",
        f"- **10 项核心样板结果**：`PASS = {s['PASS']}` / `PARTIAL = {s['PARTIAL']}` / `FAIL = {s['FAIL']}`",
        f"- **四大演示类别是否均已有 100% 达标样板**：{'✅ 是（全部具备现场可跑通样板）' if s['all_four_categories_have_pass'] else '⚠️ 否（存在未达标类别）'}",
        f"- **前端展示防污染体检**：`auto=已获充分支撑` 共 `{fdc['auto_sufficient_elements']}` 条，其中顶层保守门控挂残留标签 `{fdc['top_level_issue_polluted']}` 条（{fdc['note']}）",
        "",
        "| 审查效果类别 | 样板总数 | PASS | PARTIAL（待微调） | FAIL |",
        "| :--- | :---: | :---: | :---: | :---: |",
    ]
    for cat, cnt in s["by_category"].items():
        lines.append(f"| **{cat}** | {cnt['total']} | {cnt['PASS']} | {cnt['PARTIAL']} | {cnt['FAIL']} |")

    lines.extend([
        "",
        "## 二、10 项样板逐条实测明细（按 `automatic_assessment` 口径）",
        "",
        "| 编号 | 类别 | 案由 / 卷宗 | 待证事实 | 抽检结果 | auto 档位 & 问题标签 | 命中原文切块（前 3） | 待优化点 |",
        "| :--- | :--- | :--- | :--- | :---: | :--- | :--- | :--- |",
    ])
    for r in report["details"]:
        badge = {"PASS": "✅ PASS", "PARTIAL": "🟡 PARTIAL", "FAIL": "❌ FAIL"}[r["verdict"]]
        cites = ", ".join(r.get("evidence_citations") or []) or f"无直接引文(searched={r.get('searched_cite_count', 0)})"
        iss = "、".join(r.get("auto_issue_types") or []) or "无"
        note = "；".join(r.get("reasons") or []) or "已达标，可直接现场演示"
        lines.append(
            f"| `{r['spec_id']}` | {r['category']} | {r['case_type']}<br>`{r['case_id']} {r['case_stage']}` | "
            f"{r['fact']} | {badge} | `{r.get('auto_status')}`<br>{iss} | `{cites}` | {note} |"
        )
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="抽检三类典型审查效果与证据能力红线达标情况")
    parser.add_argument(
        "--pred",
        default="output/all_review_results(1).json",
        help="Z 产出的批量审查结果 JSON 路径",
    )
    parser.add_argument("--out-json", default="", help="输出 JSON 报告路径（可选）")
    parser.add_argument("--out-md", default="", help="输出 Markdown 报告路径（可选）")
    parser.add_argument("--strict", action="store_true", help="严格模式：存在非 PASS 项则返回退出码 1")
    args = parser.parse_args()

    pred_p = Path(args.pred)
    if not pred_p.exists():
        print(f"[ERROR] 找不到预测结果文件: {pred_p}", file=sys.stderr)
        return 2

    report = verify_pred(pred_p)
    if args.out_json:
        p = Path(args.out_json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.out_md:
        p = Path(args.out_md)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(render_markdown(report), encoding="utf-8")

    s = report["summary"]
    print(f"[Three-Effects Check] PASS={s['PASS']}/{s['total_specs']} | PARTIAL={s['PARTIAL']} | FAIL={s['FAIL']}")
    for r in report["details"]:
        flag = "OK" if r["verdict"] == "PASS" else r["verdict"]
        reason = f" -> {'; '.join(r['reasons'])}" if r["reasons"] else ""
        print(f"  [{flag:7s}] {r['spec_id']:10s} | {r['category']} | {r['case_id']} {r['case_stage']} | {r['fact']}{reason}")

    if args.strict and (s["PARTIAL"] > 0 or s["FAIL"] > 0):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
