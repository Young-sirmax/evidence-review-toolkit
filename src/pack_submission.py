"""
终审交付包白名单自动构建与隐私零告警终检脚本（Y 侧防串包专用）
功能：
1. 严格按白名单将 Y 侧终版可提交交付物归拢到干净目录 submission_ready_Y/
2. 严禁并硬校验排除内部目录（coordination/）、未脱敏外部语料（C3RD.zip）及临时自测文件（_selftest_*）
3. 自动调用 desensitizer.py 对最终提交目录执行全量隐私扫描，确保 0 告警并落盘审计日志
"""
from __future__ import annotations
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List


ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "submission_ready_Y"

FORBIDDEN_TOKENS = (
    "coordination",
    "C3RD",
    "_selftest_",
    "排雷清单",
    "攻防手卡",
    "待L裁决",
)


def _copy_file(src: Path, dst: Path) -> None:
    if not src.exists():
        raise FileNotFoundError(f"缺少必备终版文件: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _copy_glob(src_dir: Path, pattern: str, dst_dir: Path) -> int:
    dst_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    for p in sorted(src_dir.glob(pattern)):
        if p.is_file():
            shutil.copy2(p, dst_dir / p.name)
            count += 1
    return count


def build_submission() -> dict:
    if OUT_DIR.exists():
        shutil.rmtree(OUT_DIR)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # 1. 总清单
    _copy_file(ROOT / "deliverables" / "00_交付物总清单.md", OUT_DIR / "00_交付物总清单.md")

    # 2. 评测报告与合规证明（含配套高清图）
    rep_dir = OUT_DIR / "05_评测报告与合规证明"
    _copy_file(ROOT / "deliverables" / "正式评测报告_V1.md", rep_dir / "正式评测报告_V1.md")
    _copy_file(ROOT / "deliverables" / "正式评测报告_V3.pdf", rep_dir / "正式评测报告_V3.pdf")
    _copy_file(ROOT / "deliverables" / "数据安全与合规处理说明.md", rep_dir / "数据安全与合规处理说明.md")
    fig_cnt = _copy_glob(ROOT / "deliverables" / "figures", "*.png", rep_dir / "figures")

    # 3. 14 卷脱敏评测数据集与盲审标注规范
    ds_dir = OUT_DIR / "05_评测数据集与盲审标注"
    zip_cnt = _copy_glob(ROOT / "output" / "dossiers_zip", "*.zip", ds_dir / "dossiers_zip")
    _copy_file(ROOT / "review" / "Y盲审复核表.csv", ds_dir / "Y盲审复核表.csv")
    _copy_file(ROOT / "review" / "Y复核操作指引.md", ds_dir / "Y复核操作指引.md")
    _copy_file(ROOT / "datasets" / "新增卷宗来源登记.csv", ds_dir / "新增卷宗来源登记.csv")

    # 4. 复现源码与依赖说明
    code_dir = OUT_DIR / "05_复现脚本与依赖"
    _copy_file(ROOT / "README.md", code_dir / "README.md")
    _copy_file(ROOT / "requirements.txt", code_dir / "requirements.txt")
    py_cnt = _copy_glob(ROOT / "src", "*.py", code_dir / "src")

    # 5. PPT 核心数据成图包
    ppt_dir = OUT_DIR / "06_PPT核心数据成图"
    ppt_png_cnt = _copy_glob(ROOT / "deliverables" / "ppt_for_D", "*.png", ppt_dir)
    _copy_file(
        ROOT / "deliverables" / "ppt_for_D" / "00_6页PPT数据图讲解逻辑与串联话术.md",
        ppt_dir / "00_6页PPT数据图讲解逻辑与串联话术.md",
    )

    # 6. 防串包硬校验
    all_files: List[Path] = [p for p in sorted(OUT_DIR.rglob("*")) if p.is_file()]
    violations = [
        str(p.relative_to(OUT_DIR))
        for p in all_files
        if any(tok.lower() in str(p).lower() for tok in FORBIDDEN_TOKENS)
    ]
    if violations:
        raise RuntimeError(f"防串包校验失败，发现禁止文件: {violations}")

    # 7. 调用 desensitizer.py 执行全量隐私终检
    audit_out = rep_dir / "submission_privacy_audit.json"
    cmd = [
        sys.executable,
        str(ROOT / "src" / "desensitizer.py"),
        "--audit-dir",
        str(OUT_DIR),
        "--out",
        str(audit_out),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise RuntimeError(f"隐私终检执行失败: {proc.stderr or proc.stdout}")

    audit_data = json.loads(audit_out.read_text(encoding="utf-8"))
    summary = {
        "submission_dir": str(OUT_DIR),
        "total_files": len(all_files) + 1,  # 含刚写入的 audit_out
        "figures_count": fig_cnt,
        "dossiers_zip_count": zip_cnt,
        "python_scripts_count": py_cnt,
        "ppt_charts_count": ppt_png_cnt,
        "forbidden_violations": violations,
        "privacy_audit": audit_data,
    }
    return summary


if __name__ == "__main__":
    result = build_submission()
    print(json.dumps(result, ensure_ascii=False, indent=2))
