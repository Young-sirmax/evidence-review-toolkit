"""
Y → Z 数据接口契约与评测数据结构（与案由无关，通用可扩展）
保证每条证据切块 100% 保留 doc_id + page + evidence_no + block_id + quote_text 强溯源坐标。
"""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
from typing import List, Optional, Dict, Any


@dataclass
class EvidenceChunk:
    chunk_id: str          # 唯一ID，如 E-01_P001-B01_S1（L格式）或 EV02_P1_S1
    doc_id: str            # 来源文件名/文档ID
    evidence_no: str       # 证据编号，如 E-01 或 EV02
    evidence_title: str    # 证据名称，如 借条（扫描件）
    source_type: str       # pdf_text | pdf_scan_ocr | image_ocr | text
    page: int              # 页码（从1开始）
    char_start: int        # 页内起始字符偏移（便于前端精准高亮）
    char_end: int          # 页内结束字符偏移
    quote_text: str        # 原始脱敏文本片段
    ocr_confidence: Optional[float] = None  # 若经OCR识别，记录平均置信度
    block_id: Optional[str] = None        # 块号，如 P001-B01
    case_stage: Optional[str] = None      # 审查阶段，如 V1 / V2 / V1-V2

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ParsedDossier:
    case_id: str
    case_type: str
    desensitized: bool = True
    disclaimer: str = "智能辅助、仅供参考"
    source_note: str = "基于公开裁判文书事实框架整理并完全脱敏虚构"
    chunks: List[EvidenceChunk] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "case_id": self.case_id,
            "case_type": self.case_type,
            "desensitized": self.desensitized,
            "disclaimer": self.disclaimer,
            "source_note": self.source_note,
            "total_chunks": len(self.chunks),
            "chunks": [c.to_dict() for c in self.chunks],
        }
