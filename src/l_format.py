"""
L 原生卷宗格式解析器（兼容两种表头写法）
格式1：## E-01 争议转账详情  +  **第1页/P001-B01；阶段：V1**
格式2：## E-01 即时通信记录节选（V1）  +  **第1页/P001-B01；载体说明：...**
"""
from __future__ import annotations
import csv
import re
from pathlib import Path
from typing import Dict, List


_HEADING_RE = re.compile(r"^##\s+(E-\d+)\s+(.+?)\s*$")
_META_RE = re.compile(r"^\*\*第(\d+)页/(P\d{3}-B\d{2})(?:[；;](.+?))?\*\*\s*$")
_STAGE_IN_META_RE = re.compile(r"阶段[：:]\s*(V\d+(?:-V\d+)?)")
_STAGE_IN_TITLE_RE = re.compile(r"[（(](V\d+(?:-V\d+)?)[^）)]*[）)]\s*$")
_LOC_RE = re.compile(r"第(\d+)页/(P\d{3}-B\d{2})")


def parse_l_markdown(md_path: str | Path) -> List[Dict[str, object]]:
    """解析 L 格式的 01_卷内材料.md，返回结构化证据条目列表。"""
    lines = Path(md_path).read_text(encoding="utf-8-sig").splitlines()
    entries: List[Dict[str, object]] = []
    cur: Dict[str, object] | None = None
    body_lines: List[str] = []

    def _flush() -> None:
        nonlocal cur, body_lines
        if cur is not None:
            cur["body"] = "\n".join(body_lines).strip()
            entries.append(cur)
        cur = None
        body_lines = []

    for line in lines:
        m_head = _HEADING_RE.match(line.strip())
        if m_head:
            _flush()
            ev_no = m_head.group(1)
            raw_title = m_head.group(2).strip()
            m_st = _STAGE_IN_TITLE_RE.search(raw_title)
            title_stage = m_st.group(1) if m_st else None
            clean_title = _STAGE_IN_TITLE_RE.sub("", raw_title).strip() if m_st else raw_title
            cur = {
                "evidence_no": ev_no,
                "title": clean_title,
                "raw_title": raw_title,
                "page": len(entries) + 1,
                "block_id": f"P{len(entries) + 1:03d}-B01",
                "case_stage": title_stage or "V1",
                "meta_line": "",
            }
            continue

        if cur is not None and not cur["meta_line"] and not body_lines:
            m_meta = _META_RE.match(line.strip())
            if m_meta:
                cur["page"] = int(m_meta.group(1))
                cur["block_id"] = m_meta.group(2)
                extra = m_meta.group(3) or ""
                cur["meta_line"] = line.strip()
                m_ms = _STAGE_IN_META_RE.search(extra)
                if m_ms:
                    cur["case_stage"] = m_ms.group(1)
                continue

        if cur is not None:
            body_lines.append(line)

    _flush()
    return entries


def load_evidence_catalog(csv_path: str | Path) -> Dict[str, Dict[str, str]]:
    """读取 02_证据目录.csv，返回 {evidence_no: {'page': int_str, 'block_id': ..., 'case_stage': ..., 'title': ...}}。"""
    mapping: Dict[str, Dict[str, str]] = {}
    p = Path(csv_path)
    if not p.exists():
        return mapping
    with p.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            ev_no = (row.get("证据编号") or "").strip()
            if not ev_no:
                continue
            loc = (row.get("卷内定位") or "").strip()
            m = _LOC_RE.search(loc)
            mapping[ev_no] = {
                "page": m.group(1) if m else "1",
                "block_id": m.group(2) if m else "P001-B01",
                "case_stage": (row.get("版本") or "V1").strip(),
                "title": (row.get("材料名称") or ev_no).strip(),
            }
    return mapping
