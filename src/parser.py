"""
多形态卷宗解析与强溯源切块器（Y 模块核心 — 双模式交付）
- 支持直接被 Z 的 FastAPI 导入调用：parse_uploaded_files() / parse_zip_file() / parse_dossier_dir() / parse_l_case_dir()
- 文本 PDF：PyMuPDF 精准提字并保留页码、块号、阶段与字符区间
- 扫描 PDF / 图片：免费本地 RapidOCR（零外发风险，符合数据不出本地红线）
- 纯文本 (.txt/.md)：支持普通文本与 L 原生 `01_卷内材料.md`
"""
from __future__ import annotations
import json
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Dict, List, Tuple, Optional, Sequence

from schemas import EvidenceChunk, ParsedDossier
from l_format import parse_l_markdown, load_evidence_catalog

SUPPORTED_EXTS = {".pdf", ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".txt", ".md"}

_L_PAGE_HEADER_RE = re.compile(
    r"^【(E-\d+)】\s*(P\d{3}-B\d{2})\s*[｜|]\s*阶段[:：]\s*(V\d+(?:-V\d+)?)\s*[｜|]\s*(.*)$"
)
_L_SCAN_IMG_RE = re.compile(r"^[A-Za-z0-9_-]+_(E-\d+)_扫描件\.(?:png|jpg|jpeg|bmp|webp)$", re.IGNORECASE)


def _split_into_chunks(text: str, max_len: int = 300) -> List[Tuple[int, int, str]]:
    """按自然段或句号切块，保留精确的 (char_start, char_end, quote_text)。"""
    results: List[Tuple[int, int, str]] = []
    if not text.strip():
        return results

    for match in re.finditer(r"[^\n]+", text):
        seg = match.group(0).strip()
        if not seg:
            continue
        seg_start = match.start()
        if len(seg) <= max_len:
            results.append((seg_start, match.end(), seg))
        else:
            for s_match in re.finditer(r"[^。！？；;]+[。！？；;]?", seg):
                s_txt = s_match.group(0).strip()
                if s_txt:
                    results.append((seg_start + s_match.start(), seg_start + s_match.end(), s_txt))
    return results


def _strip_l_header(text: str) -> Tuple[Optional[Tuple[str, str, str, str]], str]:
    """若首行匹配 L 页眉标记，提取 (evidence_no, block_id, case_stage, title) 并返回去除首行后的正文。"""
    lines = text.splitlines()
    if not lines:
        return None, text
    first = lines[0].strip()
    m = _L_PAGE_HEADER_RE.match(first)
    if not m:
        return None, text
    body = "\n".join(lines[1:]).lstrip("\n")
    return (m.group(1), m.group(2), m.group(3), m.group(4).strip()), body


class LocalOCREngine:
    """延迟加载本地 RapidOCR，避免未安装时阻断纯文本解析。"""
    def __init__(self) -> None:
        self._engine = None

    def run(self, image_input) -> Tuple[str, float]:
        if self._engine is None:
            try:
                from rapidocr_onnxruntime import RapidOCR
            except ImportError as exc:
                raise RuntimeError("未安装 rapidocr-onnxruntime，请先运行: pip install rapidocr-onnxruntime") from exc
            self._engine = RapidOCR()
        result, _ = self._engine(image_input)
        if not result:
            return "", 0.0
        lines = [item[1] for item in result]
        scores = [float(item[2]) for item in result if len(item) > 2]
        avg_conf = round(sum(scores) / len(scores), 4) if scores else 0.0
        return "\n".join(lines), avg_conf


def parse_file(
    file_path: str | Path,
    evidence_no: str = "EV01",
    evidence_title: Optional[str] = None,
    ocr_engine: Optional[LocalOCREngine] = None,
    min_text_len_for_pdf_page: int = 15,
    catalog: Optional[Dict[str, Dict[str, str]]] = None,
) -> List[EvidenceChunk]:
    """解析单个证据文件（PDF / 图片 / TXT），返回带强溯源坐标的 EvidenceChunk 列表。"""
    path = Path(file_path)
    doc_id = path.name
    title = evidence_title or path.stem
    ext = path.suffix.lower()
    chunks: List[EvidenceChunk] = []

    if ext in {".txt", ".md"}:
        content = path.read_text(encoding="utf-8-sig")
        for idx, (s, e, txt) in enumerate(_split_into_chunks(content), start=1):
            chunks.append(EvidenceChunk(
                chunk_id=f"{evidence_no}_P1_S{idx}",
                doc_id=doc_id,
                evidence_no=evidence_no,
                evidence_title=title,
                source_type="text",
                page=1,
                char_start=s,
                char_end=e,
                quote_text=txt,
            ))
        return chunks

    if ext in {".png", ".jpg", ".jpeg", ".bmp", ".webp"}:
        ocr = ocr_engine or LocalOCREngine()
        text, conf = ocr.run(str(path))
        header_info, body_text = _strip_l_header(text)
        m_img = _L_SCAN_IMG_RE.match(path.name)
        ev_no = m_img.group(1) if m_img else (header_info[0] if header_info else evidence_no)
        cat_info = (catalog or {}).get(ev_no, {})
        block_id = cat_info.get("block_id") or (header_info[1] if header_info else None)
        page_num = int(cat_info["page"]) if cat_info.get("page") else 1
        case_stage = cat_info.get("case_stage") or (header_info[2] if header_info else None)
        ev_title = cat_info.get("title") or (header_info[3] if header_info else title)

        for idx, (s, e, txt) in enumerate(_split_into_chunks(body_text), start=1):
            cid = f"{ev_no}_{block_id}_S{idx}" if block_id else f"{ev_no}_P{page_num}_S{idx}"
            chunks.append(EvidenceChunk(
                chunk_id=cid,
                doc_id=doc_id,
                evidence_no=ev_no,
                evidence_title=ev_title,
                source_type="image_ocr",
                page=page_num,
                char_start=s,
                char_end=e,
                quote_text=txt,
                ocr_confidence=conf,
                block_id=block_id,
                case_stage=case_stage,
            ))
        return chunks

    if ext == ".pdf":
        try:
            import pymupdf
        except ImportError as exc:
            raise RuntimeError("未安装 pymupdf，请先运行: pip install pymupdf") from exc
        doc = pymupdf.open(str(path))
        for page_idx in range(len(doc)):
            page_num = page_idx + 1
            page = doc[page_idx]
            text = page.get_text("text") or ""
            source_type = "pdf_text"
            conf = None

            # 文本过少时自动判定为扫描页，切换本地 RapidOCR 兜底
            if len(text.strip()) < min_text_len_for_pdf_page:
                ocr = ocr_engine or LocalOCREngine()
                pix = page.get_pixmap(dpi=200)
                img_bytes = pix.tobytes("png")
                text, conf = ocr.run(img_bytes)
                source_type = "pdf_scan_ocr"

            header_info, body_text = _strip_l_header(text)
            if header_info:
                ev_no, block_id, case_stage, ev_title = header_info
            else:
                ev_no = evidence_no
                block_id = None
                case_stage = None
                ev_title = title
                # 若 PDF 为扫描件但 OCR 首行未完整识别出表头，按页码兜底匹配目录
                if catalog:
                    for c_ev, c_info in catalog.items():
                        if str(c_info.get("page")) == str(page_num):
                            ev_no = c_ev
                            block_id = c_info.get("block_id")
                            case_stage = c_info.get("case_stage")
                            ev_title = c_info.get("title") or title
                            break

            for idx, (s, e, txt) in enumerate(_split_into_chunks(body_text), start=1):
                cid = f"{ev_no}_{block_id}_S{idx}" if block_id else f"{ev_no}_P{page_num}_S{idx}"
                chunks.append(EvidenceChunk(
                    chunk_id=cid,
                    doc_id=doc_id,
                    evidence_no=ev_no,
                    evidence_title=ev_title,
                    source_type=source_type,
                    page=page_num,
                    char_start=s,
                    char_end=e,
                    quote_text=txt,
                    ocr_confidence=conf,
                    block_id=block_id,
                    case_stage=case_stage,
                ))
        doc.close()
        return chunks

    raise ValueError(f"暂不支持的文件格式: {ext}")


def parse_l_case_dir(
    case_dir: str | Path,
    case_id: Optional[str] = None,
    case_type: str = "民间借贷纠纷",
    output_json: Optional[str | Path] = None,
) -> ParsedDossier:
    """直接解析 L 原生目录（01_卷内材料.md），产出与 PDF 解析对齐的 chunk_id。"""
    folder = Path(case_dir)
    md_path = folder / "01_卷内材料.md"
    if not md_path.exists():
        raise FileNotFoundError(f"未找到 {md_path}")
    cid = case_id or folder.name
    entries = parse_l_markdown(md_path)
    all_chunks: List[EvidenceChunk] = []

    for item in entries:
        ev_no = str(item["evidence_no"])
        block_id = str(item["block_id"])
        page_num = int(item["page"])
        case_stage = str(item["case_stage"])
        title = str(item["title"])
        body = str(item["body"])
        for idx, (s, e, txt) in enumerate(_split_into_chunks(body), start=1):
            all_chunks.append(EvidenceChunk(
                chunk_id=f"{ev_no}_{block_id}_S{idx}",
                doc_id="01_卷内材料.md",
                evidence_no=ev_no,
                evidence_title=title,
                source_type="text",
                page=page_num,
                char_start=s,
                char_end=e,
                quote_text=txt,
                ocr_confidence=None,
                block_id=block_id,
                case_stage=case_stage,
            ))

    dossier = ParsedDossier(case_id=cid, case_type=case_type, chunks=all_chunks)
    if output_json:
        out_path = Path(output_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(dossier.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return dossier


def parse_uploaded_files(
    file_paths: Sequence[str | Path],
    case_id: str,
    case_type: str,
    output_json: Optional[str | Path] = None,
    catalog: Optional[Dict[str, Dict[str, str]]] = None,
) -> ParsedDossier:
    """供 Z 的 FastAPI 多文件上传接口直接调用。"""
    ocr = LocalOCREngine()
    all_chunks: List[EvidenceChunk] = []
    valid_files = sorted(
        [Path(p) for p in file_paths if Path(p).is_file() and Path(p).suffix.lower() in SUPPORTED_EXTS],
        key=lambda p: p.name,
    )
    for i, f in enumerate(valid_files, start=1):
        ev_no = f"EV{i:02d}"
        all_chunks.extend(
            parse_file(f, evidence_no=ev_no, evidence_title=f.stem, ocr_engine=ocr, catalog=catalog)
        )

    dossier = ParsedDossier(case_id=case_id, case_type=case_type, chunks=all_chunks)
    if output_json:
        out_path = Path(output_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(dossier.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return dossier


def parse_zip_file(
    zip_path: str | Path,
    case_id: str,
    case_type: str,
    output_json: Optional[str | Path] = None,
) -> ParsedDossier:
    """供 Z 的 FastAPI ZIP 卷宗包上传接口直接调用（自动解压、读取证据目录、排序解析）。"""
    with tempfile.TemporaryDirectory(prefix="dossier_zip_") as tmpdir:
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(tmpdir)
        all_files = [
            p for p in Path(tmpdir).rglob("*")
            if p.is_file() and not p.name.startswith(".") and "__MACOSX" not in p.parts
        ]
        catalog: Dict[str, Dict[str, str]] = {}
        for p in all_files:
            if p.name == "02_证据目录.csv":
                catalog = load_evidence_catalog(p)
                break
        extracted = [p for p in all_files if p.suffix.lower() in SUPPORTED_EXTS]
        return parse_uploaded_files(
            extracted,
            case_id=case_id,
            case_type=case_type,
            output_json=output_json,
            catalog=catalog,
        )


def parse_dossier_dir(
    dossier_dir: str | Path,
    case_id: str,
    case_type: str,
    output_json: Optional[str | Path] = None,
) -> ParsedDossier:
    """批量解析一个案件文件夹下的全部证据文件，产出标准 parsed_dossier.json。"""
    folder = Path(dossier_dir)
    cat_path = folder / "02_证据目录.csv"
    catalog = load_evidence_catalog(cat_path) if cat_path.exists() else {}
    files = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS]
    return parse_uploaded_files(files, case_id=case_id, case_type=case_type, output_json=output_json, catalog=catalog)


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 4:
        print("用法: python src/parser.py <卷宗文件夹或.zip路径> <case_id> <case_type> [输出json路径]")
        sys.exit(0)
    target = Path(sys.argv[1])
    out = sys.argv[4] if len(sys.argv) > 4 else f"output/{sys.argv[2]}_parsed.json"
    if target.suffix.lower() == ".zip":
        d = parse_zip_file(target, sys.argv[2], sys.argv[3], out)
    elif (target / "01_卷内材料.md").exists():
        d = parse_l_case_dir(target, sys.argv[2], sys.argv[3], out)
    else:
        d = parse_dossier_dir(target, sys.argv[2], sys.argv[3], out)
    print(f"解析完成: {d.case_id}, 共 {len(d.chunks)} 个溯源切块 -> {out}")
