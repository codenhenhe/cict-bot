import logging
import re
from collections.abc import Callable
from difflib import SequenceMatcher
from typing import Any

from neo4j import READ_ACCESS

from app.db.neo4j import get_driver
from app.services.academic_catalog import CLC_CODES, major_by_code, major_by_name, normalize_name, unit_by_name

logger = logging.getLogger("app.entity_linker")

COURSE_CODE_RE = re.compile(r"\b([A-Z]{2,4}[ \t]*\d{3,4}[A-Z]*)\b", re.IGNORECASE)
MAJOR_CODE_RE = re.compile(r"\b(\d{7}[A-Z]?)\b", re.IGNORECASE)

Entity = dict[str, Any]
EmbedQuery = Callable[[str], list[float]]

# Nhãn, chỉ mục và biểu thức thuộc tính đều là hằng số của ứng dụng.
_ENTITY_FIELDS = {
    "HocPhan": ("hocphan_names_fulltext", "coalesce(node.ten_hp, node.ten, node.ten_hoc_phan, '')",
                "coalesce(node.ma_hp, node.ma_hoc_phan, node.id)"),
    "Nganh": ("nganh_names_fulltext", "coalesce(node.ten_nganh_vi, node.ten_nganh_en, '')", "node.id"),
    "KhoiKienThuc": ("khoikienthuc_fulltext", "coalesce(node.ten_khoi, node.ten, '')", "node.id"),
}


def expand_abbreviations(text: str) -> str:
    value = (text or "").strip()
    major = major_by_code(value) or major_by_name(value)
    if major:
        return major.name
    return "Chất lượng cao" if value.casefold() == "clc" else value


def _run_read(cypher: str, params: dict[str, Any]) -> list[Entity]:
    with get_driver().session(default_access_mode=READ_ACCESS) as session:
        return session.run(cypher, **params).data()


def _link_name(label: str, raw: str, embed_query: EmbedQuery | None) -> Entity | None:
    index, name, code = _ENTITY_FIELDS[label]
    key = normalize_name(raw)
    if not key:
        return None
    # Chỉ gửi token chữ/số cho Lucene, có tìm mờ trên các từ đủ dài.
    tokens = re.findall(r"[^\W_]+", raw.casefold())
    query = " ".join(f"{token}~{1 if len(token) < 6 else 2}" if len(token) >= 3 else token for token in tokens)
    candidates = []
    try:
        candidates = _run_read(
            f"""
            CALL db.index.fulltext.queryNodes($index, $q, {{limit: 12}})
            YIELD node, score
            RETURN node.id AS id, {name} AS name, {code} AS code
            ORDER BY score DESC, id
            """,
            {"index": index, "q": query},
        )
    except Exception as exc:
        logger.debug("Không dùng được full-text index %s: %s", index, exc)

    if not candidates:
        candidates = _run_read(
            f"""
            MATCH (node:{label})
            WHERE toLower({name}) CONTAINS toLower($q)
            RETURN node.id AS id, {name} AS name, {code} AS code
            ORDER BY size(name), id
            LIMIT 12
            """,
            {"q": raw},
        )

    def lexical_score(row: Entity) -> float:
        return SequenceMatcher(None, key, normalize_name(row["name"])).ratio()

    candidates.sort(key=lexical_score, reverse=True)
    if candidates and lexical_score(candidates[0]) == 1:
        exact = [row for row in candidates if lexical_score(row) == 1]
        if len(exact) == 1 or label != "HocPhan":
            return exact[0]
        return None

    if embed_query:
        try:
            vector = embed_query(raw)
            if vector:
                ranked = _run_read(
                    f"""
                    MATCH (node:{label})
                    WHERE node.embedding IS NOT NULL AND size(node.embedding) = size($vector)
                      AND (size($ids) = 0 OR node.id IN $ids)
                    WITH node, vector.similarity.cosine(node.embedding, $vector) AS similarity
                    WHERE similarity >= $minimum
                    RETURN node.id AS id, {name} AS name, {code} AS code, similarity
                    ORDER BY similarity DESC, id
                    LIMIT 8
                    """,
                    {"ids": [row["id"] for row in candidates], "vector": vector, "minimum": 0.70},
                )
                if ranked:
                    ranked.sort(
                        key=lambda row: 0.7 * row["similarity"] + 0.3 * lexical_score(row), reverse=True,
                    )
                    return ranked[0]
        except Exception as exc:
            logger.debug("Không dùng được vector để đối chiếu %s: %s", label, exc)

    if candidates and lexical_score(candidates[0]) >= 0.78:
        return candidates[0]
    return None


def link_course(course_query: str | None, embed_query: EmbedQuery | None = None) -> Entity | None:
    raw = (course_query or "").strip()
    if not raw:
        return None
    codes = {"".join(code.upper().split()) for code in COURSE_CODE_RE.findall(raw)}
    if len(codes) == 1:
        code = codes.pop()
        rows = _run_read(
            """
            MATCH (h:HocPhan)
            WHERE h.id = $code OR toUpper(h.id) = $code
               OR toUpper(h.ma_hp) = $code OR toUpper(h.ma_hoc_phan) = $code
            RETURN h.id AS id, $code AS code, coalesce(h.ten_hp, h.ten, h.ten_hoc_phan, '') AS name
            ORDER BY CASE WHEN h.id = $code THEN 0 ELSE 1 END, id
            LIMIT 1
            """,
            {"code": code},
        )
        return rows[0] if rows else None
    return _link_name("HocPhan", raw, embed_query) if not codes else None


def link_major(major_query: str | None, embed_query: EmbedQuery | None = None) -> Entity | None:
    raw = (major_query or "").strip()
    if not raw:
        return None
    code = MAJOR_CODE_RE.search(raw)
    major = major_by_code(code[1] if code else raw) or major_by_name(raw)
    if major or code:
        canonical_id = major.id if major else code[1].upper()
        ids = [canonical_id, *major.clc_codes] if major else [canonical_id]
        rows = _run_read(
            """
            MATCH (n:Nganh)
            WHERE n.id IN $codes OR toUpper(n.ma_nganh) IN $codes
            RETURN n.id AS id, n.ten_nganh_vi AS name
            ORDER BY CASE WHEN n.id = $canonical_id THEN 0 ELSE 1 END, id
            """,
            {"codes": ids, "canonical_id": canonical_id},
        )
        if not rows:
            return None
        return {**rows[0], "ids": [row["id"] for row in rows], "name": major.name if major else rows[0]["name"]}

    return _link_name("Nganh", raw, embed_query)


def normalize_program_type(program_type: str | None) -> str | None:
    if not program_type:
        return None
    low = normalize_name(program_type)
    if low in {"clc", "ctclc"} or "chat luong cao" in low:
        return "Chất lượng cao"
    if low in {"chuan", "std"} or "dai tra" in low:
        return "Đại trà"
    return program_type.strip()


def normalize_cohort(cohort: Any) -> int | None:
    match = re.fullmatch(r"(?:k(?:hóa|hoa)?\s*)?(\d{1,3})", str(cohort).strip(), re.IGNORECASE)
    return int(match[1]) if match else None


def _slot_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _slot_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value] if value is not None else []


def link_entities(slots: dict[str, Any] | None, *, embed_query: EmbedQuery | None = None) -> dict[str, Any]:
    slots = slots or {}
    course = _slot_text(slots.get("course"))
    major = _slot_text(slots.get("major"))
    unit = _slot_text(slots.get("unit"))
    block = _slot_text(slots.get("knowledge_block"))
    program_type = _slot_text(slots.get("program_type"))
    code = MAJOR_CODE_RE.search(major)
    if not program_type and (
        (code and code[1].upper() in CLC_CODES)
        or normalize_name(major).endswith((" clc", " chat luong cao", " ctclc"))
    ):
        program_type = "Chất lượng cao"

    completed_nodes = []
    unresolved_completed = []
    completed = dict.fromkeys(filter(None, map(_slot_text, _slot_list(slots.get("completed_courses")))))
    for value in completed:
        node = link_course(value, embed_query)
        if node:
            completed_nodes.append(node)
        else:
            unresolved_completed.append(value)

    linked = {
        "course": link_course(course, embed_query),
        "completed_courses": completed_nodes,
        "unresolved_completed": unresolved_completed,
        "major": link_major(major, embed_query),
        "unit": unit_by_name(unit),
        "cohort": normalize_cohort(slots.get("cohort")),
        "cohorts": sorted({cohort for value in _slot_list(slots.get("cohorts"))
                           if (cohort := normalize_cohort(value)) is not None}),
        "program_type": normalize_program_type(program_type),
        "program_types": list(dict.fromkeys(filter(None, (
            normalize_program_type(_slot_text(value)) for value in _slot_list(slots.get("program_types"))
        )))),
        "knowledge_block": _link_name("KhoiKienThuc", block, embed_query) if block else None,
    }
    linked["unresolved_filters"] = any(
        value and not linked[key] for key, value in (
            ("major", major), ("unit", unit), ("knowledge_block", block),
            ("cohort", slots.get("cohort")), ("cohorts", slots.get("cohorts")),
        )
    )
    if linked["unit"]:
        linked["unit"] = {"id": linked["unit"].id, "name": linked["unit"].name}
    return linked
