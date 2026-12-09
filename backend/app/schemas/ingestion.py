import re
from enum import Enum
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class JobStatus(str, Enum):
    QUEUED = "queued"
    EXTRACTING = "extracting"
    PENDING_REVIEW = "pending_review"
    COMMITTING = "committing"
    COMMITTED = "committed"
    FAILED = "failed"


PROGRAM_LLM_FALLBACK_NOTICE = "Đã dùng Local LLM bổ sung một số trường tổng quan bị thiếu."
_MISSING_COURSE_CODE = re.compile(
    r"Trang (?P<page>[1-9]\d*), dòng (?P<row>\d+): không đọc được mã học phần của (?P<name>.+)\."
)


def missing_course_warning(message: str) -> dict | None:
    match = _MISSING_COURSE_CODE.fullmatch(message)
    if match is None:
        return None
    return {
        "warning": message, "page": int(match["page"]), "row": int(match["row"]),
        "name": match["name"],
    }


def review_messages(warnings: list[str], status: str) -> dict[str, list[str]]:
    if status == JobStatus.COMMITTED.value and PROGRAM_LLM_FALLBACK_NOTICE in warnings:
        return {
            "warnings": [warning for warning in warnings if warning != PROGRAM_LLM_FALLBACK_NOTICE],
            "review_notes": [PROGRAM_LLM_FALLBACK_NOTICE],
        }
    return {"warnings": warnings, "review_notes": []}


ExtractedBy = Literal["rule_based", "llm_postprocess", "llm_fallback", "manual"]


class StagingNode(BaseModel):
    id: str
    label: str
    properties: Dict[str, Any] = Field(default_factory=dict)
    text: str = ""
    extracted_by: ExtractedBy = "rule_based"


class StagingEdge(BaseModel):
    source: str
    target: str
    type: str
    properties: Dict[str, Any] = Field(default_factory=dict)
    extracted_by: ExtractedBy = "rule_based"


class StagingGraphPayload(BaseModel):
    doc_id: str
    filename: str
    category: str
    extraction_source: str = "unknown"
    extracted_text_length: int = 0
    section_count: int = 0
    extracted_preview: str = ""
    nodes: List[StagingNode] = Field(default_factory=list)
    edges: List[StagingEdge] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    resolved_warnings: List[str] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class ProgramReview(BaseModel):
    major_id: str | None = None
    unit_id: str | None = None
    khoa: int | None = Field(default=None, gt=0)
    loai_hinh: Literal["Đại trà", "Chất lượng cao"] | None = None
    tong_tin_chi: int | None = Field(default=None, ge=0)
    thoi_gian_dao_tao: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    ngon_ngu: str | None = None


class CourseReview(BaseModel):
    ten_hp: str | None = None
    so_tin_chi: str | None = None
    so_tiet_ly_thuyet: str | None = None
    so_tiet_thuc_hanh: str | None = None
    mo_ta: str | None = None
    don_vi_giang_day: str | None = None
    noi_dung_tien_quyet: str | None = None
    noi_dung_song_hanh: str | None = None
    yeu_cau_hoc_phan: str | None = None
    hoc_ky: str | None = None
    ghi_chu: str | None = None


class CourseAddition(CourseReview):
    ma_hp: str
    warning: str | None = None
    group_id: str | None = None
    trang_nguon: int | None = Field(default=None, gt=0)


class IngestionReviewPatch(BaseModel):
    program: ProgramReview | None = None
    new_courses: list[CourseAddition] = Field(default_factory=list)
    courses: dict[str, CourseReview] = Field(default_factory=dict)
    texts: dict[str, str] = Field(default_factory=dict)
