"""
隐私合规与自动脱敏扫描器（Y 模块安全红线守护）
功能：
1. 自动替换常见 PII（身份证号、手机号、银行卡号、自定义姓名映射表）
2. 扫描脱敏后的文本/JSON/MD/CSV，确保零可识别个人隐私泄露（满足华宇 3.4 隐私要求）
3. 支持 --audit-dir DIR 递归扫描目录并输出 output/privacy_audit.json
"""
from __future__ import annotations
import argparse
import json
import re
from pathlib import Path
from typing import Dict, List, Tuple


PII_PATTERNS = {
    "id_card": re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
    "phone": re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    "bank_card": re.compile(r"(?<!\d)\d{16,19}(?!\d)"),
}

SCAN_EXTS = {".md", ".csv", ".json", ".txt"}


def desensitize_text(text: str, name_map: Dict[str, str] | None = None) -> Tuple[str, List[Dict[str, str]]]:
    """执行脱敏并返回 (脱敏后文本, 处理记录列表)。"""
    logs: List[Dict[str, str]] = []
    out = text

    if name_map:
        for real_name, alias in name_map.items():
            if real_name and real_name in out:
                count = out.count(real_name)
                out = out.replace(real_name, alias)
                logs.append({"type": "name", "action": f"替换为 {alias}", "count": str(count)})

    for pii_type, pattern in PII_PATTERNS.items():
        matches = pattern.findall(out)
        if matches:
            placeholder = {
                "id_card": "[已脱敏身份证号]",
                "phone": "[已脱敏手机号]",
                "bank_card": "[已脱敏银行卡号]",
            }[pii_type]
            out = pattern.sub(placeholder, out)
            logs.append({"type": pii_type, "action": f"替换为 {placeholder}", "count": str(len(matches))})

    return out, logs


def audit_privacy_redline(text: str) -> List[Dict[str, object]]:
    """发布前红线扫描：返回所有疑似残留的敏感信息告警。"""
    alerts: List[Dict[str, object]] = []
    for pii_type, pattern in PII_PATTERNS.items():
        for m in pattern.finditer(text):
            raw = m.group(0)
            ctx_start = max(0, m.start() - 12)
            ctx_end = min(len(text), m.end() + 12)
            context = text[ctx_start:ctx_end].replace("\n", " ")
            entry: Dict[str, object] = {
                "type": pii_type,
                "snippet": raw[:6] + "***",
                "context": context,
            }
            if pii_type == "bank_card":
                entry["needs_manual_confirm"] = True
                entry["note"] = "需人工确认（可能为16-19位交易流水号或银行卡号）"
            else:
                entry["needs_manual_confirm"] = False
            alerts.append(entry)
    return alerts


def audit_directory(audit_dir: str | Path, out_json: str | Path) -> Dict[str, object]:
    """递归扫描目录下所有文本类文件并写出审核报告（不修改任何原文件）。"""
    root = Path(audit_dir)
    files = sorted([p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in SCAN_EXTS])
    file_reports = []
    total_alerts = 0
    by_type = {"id_card": 0, "phone": 0, "bank_card": 0}

    for f in files:
        content = f.read_text(encoding="utf-8-sig", errors="replace")
        alerts = audit_privacy_redline(content)
        if alerts:
            total_alerts += len(alerts)
            for a in alerts:
                by_type[str(a["type"])] = by_type.get(str(a["type"]), 0) + 1
            file_reports.append({
                "file": str(f.relative_to(root)),
                "alert_count": len(alerts),
                "alerts": alerts,
            })

    report = {
        "scanned_dir": str(root),
        "total_files_scanned": len(files),
        "files_with_alerts": len(file_reports),
        "total_alerts": total_alerts,
        "alerts_by_type": by_type,
        "details": file_reports,
    }
    out_path = Path(out_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="隐私合规扫描与脱敏工具")
    parser.add_argument("--audit-dir", type=str, default=None, help="要递归扫描隐私红线的目录")
    parser.add_argument("--out", type=str, default=None, help="输出审计JSON路径（默认 ROOT/output/privacy_audit.json）")
    args = parser.parse_args()

    if args.audit_dir:
        root_dir = Path(__file__).resolve().parent.parent
        out_path = Path(args.out) if args.out else root_dir / "output" / "privacy_audit.json"
        rep = audit_directory(args.audit_dir, out_path)
        print(f"隐私扫描完成: 目录={rep['scanned_dir']}")
        print(f"扫描文件数={rep['total_files_scanned']}, 告警文件数={rep['files_with_alerts']}, 总告警数={rep['total_alerts']}")
        print(f"分类统计={rep['alerts_by_type']}")
        for item in rep["details"]:
            print(f"  - {item['file']}: {item['alert_count']} 条 -> {item['alerts']}")
        print(f"审计报告已保存: {out_path}")
    else:
        sample = "原告张三（身份证110101199001011234，电话13812345678）向李四银行卡6222021001123456789转账10万元。"
        cleaned, log = desensitize_text(sample, {"张三": "出借人甲", "李四": "借款人乙"})
        alerts = audit_privacy_redline(cleaned)
        print("脱敏结果:", cleaned)
        print("处理记录:", log)
        print("红线复检告警数:", len(alerts))
