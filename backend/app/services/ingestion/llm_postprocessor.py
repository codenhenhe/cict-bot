import logging
import re
from typing import List

from pydantic import BaseModel, Field

from app.schemas.ingestion import PROGRAM_LLM_FALLBACK_NOTICE, StagingEdge, StagingGraphPayload, StagingNode
from app.services.academic_catalog import UNIT_NAME_FIELDS, canonical_properties
from app.services.ingestion.table_parser import COURSE_CODE, detect_curriculum_section, find_course_codes
from app.services.llm_service import call_ingestion_model

logger = logging.getLogger("app.ingestion.llm")


class ProgramInfo(BaseModel):
    khoa: int | None = Field(default=None, gt=0)
    tong_tin_chi: int | None = Field(default=None, gt=0)
    thoi_gian_dao_tao: float | None = Field(default=None, gt=0)


class Elective(BaseModel):
    noi_dung_yeu_cau: str
    so_tin_chi_yeu_cau: int | None = Field(default=None, gt=0)


class Electives(BaseModel):
    electives: list[Elective]


class Course(BaseModel):
    ma_hp: str
    ten_hp: str
    so_tin_chi: str | None = None


class Courses(BaseModel):
    hoc_phan: list[Course]


class Summary(BaseModel):
    tieu_de: str
    tom_tat: str


MISSING_PROGRAM = "Không tìm thấy node ChuongTrinhDaoTao."
MISSING_COURSES = "Không trích xuất được học phần (HocPhan) nào từ bảng khung chương trình."
EMPTY_DOCUMENT = "Không trích xuất được nội dung từ PDF."
MISSING_FIELDS = {
    "khoa": "Thiếu thông tin khóa tuyển sinh (khoa) trong ChuongTrinhDaoTao.",
    "tong_tin_chi": "Thiếu tổng số tín chỉ (tong_tin_chi) trong ChuongTrinhDaoTao.",
    "thoi_gian_dao_tao": "Thiếu thời gian đào tạo (thoi_gian_dao_tao) trong ChuongTrinhDaoTao.",
}
CREDIT_WARNING = "Tổng tín chỉ các khối kiến thức"
COURSE_WARNING = "Học phần thiếu tên hoặc số tín chỉ"
CATALOG_WARNING = "Chưa đối chiếu danh mục"


def _positive_number(value) -> float | None:
    try:
        number = float(str(value).replace(",", "."))
    except (ValueError, TypeError):
        return None
    return number if 0 < number < float("inf") else None


def blocking_validation_errors(payload: StagingGraphPayload) -> list[str]:
    if not any(node.text.strip() for node in payload.nodes):
        return [EMPTY_DOCUMENT]
    if payload.category != "chuyen_nganh_dao_tao":
        return []
    errors = []
    if not any(node.label == "ChuongTrinhDaoTao" for node in payload.nodes):
        errors.append(MISSING_PROGRAM)
    if not any(node.label == "HocPhan" for node in payload.nodes):
        errors.append(MISSING_COURSES)
    if not any(node.label == "Nganh" for node in payload.nodes):
        errors.append(f"{CATALOG_WARNING}: tài liệu thiếu thông tin ngành.")
    for node in payload.nodes:
        if node.label == "DonViChuaDoiChieu" or (
            node.label in {"Nganh", *UNIT_NAME_FIELDS} and not canonical_properties(node.label, node.id)
        ):
            source_name = node.properties.get("ten_nguon") or node.text or node.id
            source_code = node.properties.get("ma_nguon")
            code = f" ({source_code})" if source_code else ""
            errors.append(f"{CATALOG_WARNING}: {source_name}{code}.")
    return errors


def collect_validation_warnings(payload: StagingGraphPayload) -> List[str]:
    previous_validation = {MISSING_PROGRAM, MISSING_COURSES, EMPTY_DOCUMENT, *MISSING_FIELDS.values()}
    warnings = [
        warning for warning in payload.warnings
        if warning not in previous_validation and not warning.startswith((CREDIT_WARNING, COURSE_WARNING, CATALOG_WARNING))
    ]
    warnings.extend(blocking_validation_errors(payload))
    if payload.category == "chuyen_nganh_dao_tao":
        program = next((node for node in payload.nodes if node.label == "ChuongTrinhDaoTao"), None)
        if program:
            for key, warning in MISSING_FIELDS.items():
                if _positive_number(program.properties.get(key)) is None:
                    warnings.append(warning)
            total = _positive_number(program.properties.get("tong_tin_chi"))
            blocks = [_positive_number(node.properties.get("tong_tin_chi"))
                      for node in payload.nodes if node.label == "KhoiKienThuc"]
            if total is not None and blocks and all(value is not None for value in blocks):
                block_total = sum(value for value in blocks if value is not None)
                if block_total != total:
                    warnings.append(f"{CREDIT_WARNING} ({block_total:g}) khác tổng chương trình ({total:g}).")
        incomplete = [
            node.id for node in payload.nodes if node.label == "HocPhan"
            and (not node.properties.get("ten_hp") or not str(node.properties.get("so_tin_chi") or "").strip())
        ]
        if incomplete:
            warnings.append(f"{COURSE_WARNING} ({len(incomplete)}): {', '.join(incomplete[:12])}.")
    return list(dict.fromkeys(warnings))


def refresh_review_warnings(payload: StagingGraphPayload, previous_warnings: list[str]) -> None:
    def key(message: str) -> str:
        return next((family for family in (CREDIT_WARNING, COURSE_WARNING) if message.startswith(family)), message)

    payload.warnings = collect_validation_warnings(payload)
    active = {key(message) for message in payload.warnings}
    resolved = {key(message): message for message in [*payload.resolved_warnings, *previous_warnings]
                if key(message) not in active}
    payload.resolved_warnings = list(resolved.values())


async def _llm_fill_missing_program_info(payload: StagingGraphPayload, raw_text: str) -> None:
    """Adaptive fallback: use local LLM to recover missing ChuongTrinhDaoTao/Nganh fields."""
    ctdt_nodes = [n for n in payload.nodes if n.label == "ChuongTrinhDaoTao"]
    if not ctdt_nodes:
        return

    ctdt = ctdt_nodes[0]
    missing_khoa = _positive_number(ctdt.properties.get("khoa")) is None
    missing_tc = _positive_number(ctdt.properties.get("tong_tin_chi")) is None
    missing_time = _positive_number(ctdt.properties.get("thoi_gian_dao_tao")) is None
    if not (missing_khoa or missing_tc or missing_time):
        return

    snippet = (raw_text or "")[:4000]
    if not snippet.strip():
        return

    prompt = f"""Bạn là chuyên gia chuẩn hóa dữ liệu Chương trình đào tạo Đại học Cần Thơ.
Đoạn văn bản sau bị thiếu một số thông tin tổng quan khi trích xuất bằng rule.
Hãy đọc văn bản và trả về DUY NHẤT một JSON object hợp lệ (không giải thích thêm):
{{
  "khoa": <số nguyên khóa tuyển sinh hoặc null>,
  "tong_tin_chi": <số nguyên tổng tín chỉ hoặc null>,
  "thoi_gian_dao_tao": <số thực số năm đào tạo hoặc null>,
  "loai_hinh": "<Đại trà hoặc Chất lượng cao hoặc null>"
}}

VĂN BẢN:
{snippet}
"""
    try:
        data = await call_ingestion_model(prompt, ProgramInfo)
        updated = False
        if missing_khoa and data.khoa is not None:
            ctdt.properties["khoa"] = data.khoa
            updated = True
        if missing_tc and data.tong_tin_chi is not None:
            ctdt.properties["tong_tin_chi"] = data.tong_tin_chi
            updated = True
        if missing_time and data.thoi_gian_dao_tao is not None:
            ctdt.properties["thoi_gian_dao_tao"] = float(data.thoi_gian_dao_tao)
            updated = True
        if updated:
            ctdt.extracted_by = "llm_fallback"
            payload.warnings.append(PROGRAM_LLM_FALLBACK_NOTICE)
    except Exception as exc:
        logger.warning(f"LLM fallback skipped for missing program info: {exc}")


async def _llm_normalize_electives(payload: StagingGraphPayload, raw_text: str) -> None:
    """Post-process prose elective blocks when rule-based missed YeuCauTuChon."""
    has_elective_req = any(n.label == "YeuCauTuChon" for n in payload.nodes)
    if has_elective_req or "tự chọn" not in (raw_text or "").lower():
        return

    # Find short snippets mentioning "tự chọn" + "tín chỉ"
    matches = re.findall(r".{0,120}tự chọn.{0,220}", raw_text, flags=re.IGNORECASE)
    if not matches:
        return

    snippet = "\n".join(matches[:8])[:3000]
    prompt = f"""Trích xuất các yêu cầu tự chọn (số tín chỉ cần chọn và tên nhóm nếu có) từ các đoạn sau.
Chỉ trả về JSON hợp lệ dạng:
{{
  "electives": [
    {{"noi_dung_yeu_cau": "Chọn X tín chỉ ...", "so_tin_chi_yeu_cau": 4}}
  ]
}}

ĐOẠN VĂN BẢN:
{snippet}
"""
    try:
        data = await call_ingestion_model(prompt, Electives)
        electives = data.electives
        ctdt_nodes = [n for n in payload.nodes if n.label == "ChuongTrinhDaoTao"]
        ctdt_id = ctdt_nodes[0].id if ctdt_nodes else None
        for idx, item in enumerate(electives[:10], 1):
            desc = item.noi_dung_yeu_cau.strip()
            if not desc:
                continue
            node_id = f"{payload.doc_id}_YC_LLM_{idx}"
            payload.nodes.append(
                StagingNode(
                    id=node_id,
                    label="YeuCauTuChon",
                    properties={
                        "noi_dung_yeu_cau": desc,
                        "so_tin_chi_yeu_cau": item.so_tin_chi_yeu_cau,
                    },
                    text=desc,
                    extracted_by="llm_postprocess",
                )
            )
            if ctdt_id:
                payload.edges.append(
                    StagingEdge(
                        source=ctdt_id,
                        target=node_id,
                        type="CO_YEU_CAU_TU_CHON",
                        extracted_by="llm_postprocess",
                    )
                )
    except Exception as exc:
        logger.warning(f"LLM elective post-processing skipped: {exc}")


async def _llm_recover_courses(payload: StagingGraphPayload, raw_text: str) -> None:
    if any(node.label == "HocPhan" for node in payload.nodes):
        return
    rows = []
    in_framework = False
    for line in raw_text.splitlines():
        section = detect_curriculum_section(line)
        if section == "framework":
            in_framework = True
        elif section and in_framework:
            break
        elif in_framework and find_course_codes(line):
            rows.append(line)
    recovered = set()
    for start in range(0, len(rows), 20):
        batch = rows[start:start + 20]
        if not batch:
            break
        snippet = "\n".join(batch)
        prompt = (
            "Trích xuất mã, tên và số tín chỉ của học phần. Chỉ chép dữ kiện có trong "
            "cùng dòng với mã học phần, giữ nguyên tên nguồn và để null cho số tín chỉ chưa rõ.\n"
            + snippet
        )
        try:
            data = await call_ingestion_model(prompt, Courses)
        except Exception as exc:
            logger.warning("LLM course fallback stopped: %s", exc)
            payload.warnings.append("Không hoàn tất trích xuất học phần bằng Local LLM.")
            break
        for course in data.hoc_phan:
            code = course.ma_hp.strip()
            name = " ".join(course.ten_hp.split())
            if not COURSE_CODE.fullmatch(code) or code in recovered or not name:
                continue
            if not any(code in find_course_codes(line) and name.casefold() in
                       " ".join(line.split()).casefold() for line in batch):
                continue
            recovered.add(code)
            payload.nodes.append(StagingNode(
                id=code, label="HocPhan", extracted_by="llm_fallback",
                properties={"ma_hp": code, "ten_hp": name, "so_tin_chi": course.so_tin_chi or ""},
                text=f"Học phần {code} - {name}",
            ))
    if recovered:
        payload.warnings.append("Local LLM đã bổ sung học phần. Cần kiểm tra tín chỉ, khối kiến thức và quan hệ học phần theo PDF.")


async def postprocess_staging_payload(
    payload: StagingGraphPayload, raw_text: str, use_llm: bool = True
) -> StagingGraphPayload:
    """Run hybrid LLM post-processing / adaptive fallback and deterministic validation."""
    if use_llm and payload.category == "chuyen_nganh_dao_tao":
        await _llm_fill_missing_program_info(payload, raw_text)
        await _llm_normalize_electives(payload, raw_text)
        await _llm_recover_courses(payload, raw_text)

    payload.warnings = collect_validation_warnings(payload)
    return payload


async def extract_unstructured_with_llm(
    doc_id: str, filename: str, category: str, raw_text: str
) -> StagingGraphPayload:
    """
    Extractor for HuongDan_ThuTuc and ThongBao_KeHoach using chunking + local LLM summary,
    with safe fallback to raw text chunks if Ollama is unreachable.
    """
    clean_text = (raw_text or "").strip()
    label = "HuongDanThuTuc" if category == "huong_dan_thu_tuc" else "ThongBaoKeHoach"

    # Split into ~1800-char chunks for vector search & graph representation
    chunk_size = 1800
    chunks = [clean_text[i : i + chunk_size] for i in range(0, len(clean_text), chunk_size) if clean_text[i : i + chunk_size].strip()]

    nodes: List[StagingNode] = []
    edges: List[StagingEdge] = []
    warnings: List[str] = []

    root_id = f"{doc_id}_ROOT"
    summary_text = clean_text[:600]
    extracted_by = "rule_based"

    if clean_text:
        prompt = f"""Tóm tắt ngắn gọn văn bản sau (tối đa 5 ý chính: đối tượng áp dụng, quy trình/nội dung chính, mốc thời gian nếu có).
Chỉ trả về JSON hợp lệ:
{{
  "tieu_de": "...",
  "tom_tat": "..."
}}

VĂN BẢN:
{clean_text[:3500]}
"""
        try:
            data = await call_ingestion_model(prompt, Summary)
            if data.tom_tat.strip():
                summary_text = f"{data.tieu_de.strip() or filename}: {data.tom_tat.strip()}"
                extracted_by = "llm_fallback"
        except Exception as exc:
            logger.warning(f"LLM unstructured summary skipped: {exc}")
            warnings.append("Không gọi được Local LLM để tóm tắt; đã lưu các đoạn văn bản thô.")

    nodes.append(
        StagingNode(
            id=root_id,
            label=label,
            properties={"ten_tai_lieu": filename, "category": category},
            text=summary_text,
            extracted_by=extracted_by,  # type: ignore[arg-type]
        )
    )

    for idx, chunk in enumerate(chunks, 1):
        chunk_id = f"{doc_id}_CHUNK_{idx}"
        nodes.append(
            StagingNode(
                id=chunk_id,
                label="DoanVanBan",
                properties={"thu_tu": idx, "ten_tai_lieu": filename},
                text=chunk,
                extracted_by="rule_based",
            )
        )
        edges.append(
            StagingEdge(source=root_id, target=chunk_id, type="GOM_DOAN", extracted_by="rule_based")
        )

    return StagingGraphPayload(
        doc_id=doc_id,
        filename=filename,
        category=category,
        extraction_source="pymupdf_llm_hybrid",
        extracted_text_length=len(clean_text),
        section_count=len(chunks),
        extracted_preview=clean_text[:12000],
        nodes=nodes,
        edges=edges,
        warnings=warnings,
    )
