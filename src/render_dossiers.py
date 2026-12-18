"""
多形态卷宗渲染器（Y 模块）
将 L 原生格式（ML-001..ML-010）与新增卷宗（Q-02、SC-001..SC-003）渲染为：
1. 多页可复制中文 PDF（每条证据独立成页，页码与 02_证据目录.csv 严格对齐）
2. 模拟扫描件 PNG（ML-010 E-03/E-04、Q-02 E-01：灰度+微噪点+±0.6°旋转，用于测试 image_ocr）
3. 纯图片 PDF（ML-006_纯图片扫描件.pdf：每页为光栅图片，用于测试 pdf_scan_ocr）
4. 每卷打包为一个 ZIP（output/dossiers_zip/{case}.zip），含 PDF、PNG 与 02_证据目录.csv
"""
from __future__ import annotations
import random
import shutil
import zipfile
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np
import pymupdf
from PIL import Image

from l_format import parse_l_markdown


ROOT = Path(__file__).resolve().parent.parent
L_CASES_DIR = ROOT / "data_from_L" / "团队发送版_20261202" / "评测卷宗集_民间借贷_10卷"
DATASETS_DIR = ROOT / "datasets"
OUT_DOSSIERS = ROOT / "output" / "dossiers"
OUT_ZIPS = ROOT / "output" / "dossiers_zip"

SCAN_PNG_TARGETS: Dict[str, List[Tuple[str, float]]] = {
    "ML-010": [("E-03", 0.6), ("E-04", -0.6)],
    "Q-02": [("E-01", 0.5)],
}
PURE_IMAGE_PDF_CASES = {"ML-006"}


def collect_all_case_dirs() -> List[Tuple[str, Path, str]]:
    """收集全部 14 个卷宗目录：(case_id, dir_path, case_type)。"""
    cases: List[Tuple[str, Path, str]] = []
    for i in range(1, 11):
        cid = f"ML-{i:03d}"
        cases.append((cid, L_CASES_DIR / cid, "民间借贷纠纷"))
    cases.append(("Q-02", DATASETS_DIR / "Q-02", "民间借贷纠纷"))
    for i in range(1, 4):
        cid = f"SC-{i:03d}"
        cases.append((cid, DATASETS_DIR / "sale_generalization" / cid, "买卖合同纠纷"))
    return cases


def _clean_markdown_table_noise(text: str) -> str:
    """保持正文信息完整，仅把纯分隔线如 |---|---| 简化得更适合PDF阅读。"""
    lines = []
    for line in text.splitlines():
        if line.strip().startswith("|") and set(line.strip().replace("|", "").replace("-", "").replace(":", "").strip()) == set():
            continue
        lines.append(line)
    return "\n".join(lines)


def _render_text_pdf(entries: List[Dict[str, object]], out_pdf: Path) -> Dict[str, int]:
    """渲染文本型中文 PDF，返回 {evidence_no: 实际页码(1-based)}；检查 insert_textbox 返回值防止溢出截断。"""
    doc = pymupdf.open()
    ev_page_map: Dict[str, int] = {}

    for idx, item in enumerate(entries, start=1):
        ev_no = str(item["evidence_no"])
        block_id = str(item["block_id"])
        stage = str(item["case_stage"])
        title = str(item["title"])
        body = _clean_markdown_table_noise(str(item["body"]))
        full_text = f"【{ev_no}】{block_id}｜阶段:{stage}｜{title}\n\n{body}"

        page = doc.new_page(width=595, height=842)  # A4
        rect = pymupdf.Rect(48, 52, 547, 790)

        # 逐级尝试字号，若仍溢出则报错提醒（确保绝不静默截断）
        placed = False
        for fs in (11, 10, 9, 8, 7.5):
            # 每次重试清空当前页内容重绘
            page = doc[-1]
            page.clean_contents()
            rc = page.insert_textbox(rect, full_text, fontname="china-s", fontsize=fs, lineheight=1.45)
            if rc >= 0:
                placed = True
                break
            # 若失败，重新建空白页替换最后一页以避免残留文字重叠
            doc.delete_page(-1)
            page = doc.new_page(width=595, height=842)

        if not placed:
            raise RuntimeError(f"PDF 页面文本溢出无法容纳: {out_pdf.name} {ev_no}")

        ev_page_map[ev_no] = idx

    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_pdf))
    doc.close()
    return ev_page_map


def _make_scanned_image_from_page(pdf_path: Path, page_num: int, out_png: Path, angle: float, seed: int = 42) -> None:
    """将 PDF 指定页渲染为带轻微噪点与角度偏移的灰度扫描图 PNG。"""
    doc = pymupdf.open(str(pdf_path))
    page = doc[page_num - 1]
    pix = page.get_pixmap(dpi=150)
    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples).convert("L")
    doc.close()

    rng = np.random.default_rng(seed)
    arr = np.array(img, dtype=np.int16)
    noise = rng.normal(0, 6, size=arr.shape)
    noisy = np.clip(arr + noise, 0, 255).astype(np.uint8)
    scan_img = Image.fromarray(noisy, mode="L").rotate(angle, resample=Image.BICUBIC, fillcolor=255)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    scan_img.save(str(out_png))


def _make_pure_image_pdf(src_pdf: Path, out_pdf: Path) -> None:
    """将文本 PDF 逐页光栅化后重新封装为纯图片 PDF，用于测试 pdf_scan_ocr 路径。"""
    src = pymupdf.open(str(src_pdf))
    dst = pymupdf.open()
    for pno in range(len(src)):
        page = src[pno]
        pix = page.get_pixmap(dpi=150)
        new_page = dst.new_page(width=page.rect.width, height=page.rect.height)
        new_page.insert_image(new_page.rect, stream=pix.tobytes("png"))
    dst.save(str(out_pdf))
    dst.close()
    src.close()


def render_all() -> List[Dict[str, object]]:
    """渲染全部 14 份卷宗并打包 ZIP。"""
    OUT_DOSSIERS.mkdir(parents=True, exist_ok=True)
    OUT_ZIPS.mkdir(parents=True, exist_ok=True)
    summary: List[Dict[str, object]] = []

    random.seed(42)
    for case_id, case_dir, case_type in collect_all_case_dirs():
        entries = parse_l_markdown(case_dir / "01_卷内材料.md")
        case_out = OUT_DOSSIERS / case_id
        case_out.mkdir(parents=True, exist_ok=True)

        pdf_path = case_out / f"{case_id}.pdf"
        ev_page_map = _render_text_pdf(entries, pdf_path)

        generated_files: List[Path] = [pdf_path]

        # 扫描件 PNG
        for ev_no, angle in SCAN_PNG_TARGETS.get(case_id, []):
            pno = ev_page_map[ev_no]
            png_path = case_out / f"{case_id}_{ev_no}_扫描件.png"
            _make_scanned_image_from_page(pdf_path, pno, png_path, angle=angle)
            generated_files.append(png_path)

        # 纯图片 PDF
        if case_id in PURE_IMAGE_PDF_CASES:
            img_pdf_path = case_out / f"{case_id}_纯图片扫描件.pdf"
            _make_pure_image_pdf(pdf_path, img_pdf_path)
            generated_files.append(img_pdf_path)

        # 复制 02_证据目录.csv（只读引用，不修改源目录）
        cat_src = case_dir / "02_证据目录.csv"
        cat_dst = case_out / "02_证据目录.csv"
        shutil.copy2(cat_src, cat_dst)
        generated_files.append(cat_dst)

        # 打 ZIP 包
        zip_path = OUT_ZIPS / f"{case_id}.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for f in generated_files:
                zf.write(f, arcname=f.name)

        summary.append({
            "case_id": case_id,
            "case_type": case_type,
            "evidence_count": len(entries),
            "zip_path": str(zip_path),
            "files_in_zip": [f.name for f in generated_files],
        })

    return summary


if __name__ == "__main__":
    res = render_all()
    print(f"渲染完成，共生成 {len(res)} 份多形态 ZIP 卷宗包：")
    for r in res:
        print(f"  - {r['case_id']} ({r['case_type']}): {r['evidence_count']} 页 -> {r['files_in_zip']}")
