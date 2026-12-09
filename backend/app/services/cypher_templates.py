from typing import Any, Callable, Dict, List, Optional

from neo4j import READ_ACCESS

from app.db.neo4j import get_driver
from app.services.ingestion.table_parser import find_course_codes


def _run_read(cypher: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
    driver = get_driver()
    with driver.session(default_access_mode=READ_ACCESS) as session:
        return session.run(cypher, **params).data()


def _program_filter_clauses(linked: Dict[str, Any]) -> tuple[str, Dict[str, Any]]:
    clauses: List[str] = []
    params: Dict[str, Any] = {}
    if linked.get("major"):
        clauses.append("n.id IN $major_ids")
        params["major_ids"] = linked["major"].get("ids", [linked["major"]["id"]])
    if linked.get("unit"):
        clauses.append(
            "EXISTS { MATCH (ctdt)-[:QUAN_LY_BOI]->(dv)-[:THUOC_VE*0..1]->(unit {id: $unit_id}) }"
        )
        params["unit_id"] = linked["unit"]["id"]
    cohorts = linked.get("cohorts") or [linked.get("cohort")]
    cohorts = [cohort for cohort in cohorts if cohort is not None]
    if cohorts:
        clauses.append("toIntegerOrNull(ctdt.khoa) IN $cohorts")
        params["cohorts"] = cohorts
    types = linked.get("program_types") or [linked.get("program_type")]
    if any(types):
        clauses.append("any(ptype IN $ptypes WHERE toLower(coalesce(ctdt.loai_hinh, ctdt.he, '')) = toLower(ptype))")
        params["ptypes"] = types
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where_sql, params


def _q_program_overview(linked: Dict[str, Any], *, credits_only: bool = False) -> str:
    where_sql, params = _program_filter_clauses(linked)
    if not params:
        return ""
    rows = _run_read(
        f"""
        MATCH (ctdt:ChuongTrinhDaoTao)-[:THUOC_VE]->(n:Nganh)
        {where_sql}
        OPTIONAL MATCH (ctdt)-[:CAP|CO_LOAI_VAN_BANG]->(vb:LoaiVanBang)
        OPTIONAL MATCH (ctdt)-[:DAO_TAO|DAO_TAO_TRINH_DO]->(td:TrinhDo)
        OPTIONAL MATCH (ctdt)-[:CO|DAO_TAO_THEO_HINH_THUC]->(ht:HinhThucDaoTao)
        OPTIONAL MATCH (ctdt)-[:CO|DAO_TAO_THEO_PHUONG_THUC]->(pt:PhuongThucDaoTao)
        OPTIONAL MATCH (ctdt)-[:QUAN_LY_BOI]->(dv)
        OPTIONAL MATCH (n)-[:THUOC_VE]->(k:Khoa)
        RETURN n.ten_nganh_vi AS nganh,
               ctdt.ma_chuong_trinh AS ma_ct,
               ctdt.khoa AS khoa,
               coalesce(ctdt.loai_hinh, ctdt.he) AS he,
               ctdt.tong_tin_chi AS tong_tin_chi,
               ctdt.thoi_gian_dao_tao AS thoi_gian,
               ctdt.ngon_ngu AS ngon_ngu,
               ctdt.thang_diem AS thang_diem,
               vb.loai_van_bang AS van_bang,
               td.ten_trinh_do AS trinh_do,
               collect(DISTINCT ht.ten_hinh_thuc) AS hinh_thuc,
               collect(DISTINCT pt.ten_phuong_thuc) AS phuong_thuc,
               coalesce(dv.ten_khoa, dv.ten_bomon, dv.ten_truong, k.ten_khoa) AS khoa_quan_ly
        ORDER BY khoa DESC, he, ma_ct
        LIMIT 12
        """,
        params,
    )
    if not rows:
        return ""
    heading = (
        "Tổng số tín chỉ theo chương trình đào tạo:"
        if credits_only else "Mình tìm thấy thông tin chương trình đào tạo sau:"
    )
    fields = {
        "thoi_gian": "Thời gian đào tạo", "van_bang": "Văn bằng",
        "trinh_do": "Trình độ", "ngon_ngu": "Ngôn ngữ", "thang_diem": "Thang điểm",
        "khoa_quan_ly": "Đơn vị quản lý", "hinh_thuc": "Hình thức", "phuong_thuc": "Phương thức",
    }
    lines = []
    for row in rows:
        details = []
        credits = row.get("tong_tin_chi")
        if credits is not None and str(credits).strip():
            details.append(f"**{credits} tín chỉ**")
        if not credits_only:
            for key, label in fields.items():
                value = row.get(key)
                if isinstance(value, list):
                    value = ", ".join(str(item) for item in value if item)
                if value is not None and str(value).strip():
                    units = " năm" if key == "thoi_gian" and isinstance(value, (int, float)) else ""
                    details.append(f"{label.lower()} {value}{units}")
        if details:
            scope = [row["nganh"]]
            if row["khoa"] is not None:
                scope.append(f"khóa {row['khoa']}")
            if row["he"]:
                scope.append(f"hệ {row['he']}")
            lines.append(f"- {', '.join(scope)}: {', '.join(details)}.")
    return "\n".join([heading, "", *lines]) if lines else ""


def _q_program_credits(linked: Dict[str, Any]) -> str:
    return _q_program_overview(linked, credits_only=True)


# Một học phần có thể nằm trực tiếp trong khối hoặc qua yêu cầu/nhóm tự chọn.
_COURSE_MEMBERSHIP = """
    MATCH path = (ctdt)-[membership:CO_KHOI_KIEN_THUC|CO_YEU_CAU_TU_CHON|CO_NHOM_THANH_PHAN|GOM_HOC_PHAN|GOM*1..4]->(h:HocPhan)
    WHERE type(last(membership)) IN ['GOM_HOC_PHAN', 'GOM']
      AND ($block_name IS NULL OR any(section IN nodes(path)
          WHERE section:KhoiKienThuc AND toLower(coalesce(section.ten_khoi, section.ten)) = toLower($block_name)))
"""

_COURSE_CODE = "coalesce(h.ma_hp, h.ma_hoc_phan, h.id)"
_COURSE_NAME = "coalesce(h.ten_hp, h.ten, h.ten_hoc_phan)"
_LEGACY_COURSE_DATA = """
    doc IS NULL AND NOT EXISTS {
        MATCH (other:ChuongTrinhDaoTao)
              -[:CO_KHOI_KIEN_THUC|CO_YEU_CAU_TU_CHON|CO_NHOM_THANH_PHAN|GOM_HOC_PHAN|GOM*1..4]->(h)
        WHERE other <> ctdt
    }
"""


def _course_scope(linked: Dict[str, Any]) -> tuple[str, Dict[str, Any]]:
    where_sql, params = _program_filter_clauses(linked)
    block = linked.get("knowledge_block")
    if not params and not block:
        return "", {}
    params["block_name"] = block["name"] if block else None
    return (
        f"MATCH (ctdt:ChuongTrinhDaoTao)-[:THUOC_VE]->(n:Nganh) {where_sql}\n" + _COURSE_MEMBERSHIP,
        params,
    )


def _program_label(row: dict) -> str:
    return f"{row['nganh']} | Khóa {row['khoa']} | {row['he']}"


def _q_program_course_count(linked: Dict[str, Any]) -> str:
    scope, params = _course_scope(linked)
    if not scope:
        return ""
    rows = _run_read(
        f"""
        {scope}
        WITH ctdt, n, count(DISTINCT toUpper({_COURSE_CODE})) AS so_hoc_phan
        RETURN n.ten_nganh_vi AS nganh, ctdt.khoa AS khoa, coalesce(ctdt.loai_hinh, ctdt.he) AS he,
               coalesce(ctdt.ma_chuong_trinh, ctdt.id) AS ma_ct, so_hoc_phan
        ORDER BY toIntegerOrNull(khoa) DESC, he, nganh, ma_ct
        """,
        params,
    )
    if not rows:
        return ""
    block = linked.get("knowledge_block")
    scope_name = f"trong khối {block['name']}" if block else "trong danh mục của từng chương trình"
    return "\n".join([
        f"Mình tìm thấy số học phần được ghi nhận {scope_name}:",
        "",
        *(f"- {row['nganh']}, khóa {row['khoa']}, hệ {row['he']} ({row['ma_ct']}): "
          f"**{row['so_hoc_phan']} học phần**." for row in rows),
    ])


def _q_course_detail(linked: Dict[str, Any]) -> str:
    course = linked.get("course")
    if not course:
        return ""
    scope, params = _course_scope(linked)
    params["course_id"] = course["id"]
    if scope:
        rows = _run_read(
            f"""
            {scope}
              AND h.id = $course_id
            OPTIONAL MATCH (ctdt)-[:TRICH_XUAT_TU]->(doc:SourceDocument)
            OPTIONAL MATCH (h)-[source:TRICH_XUAT_TU]->(doc)
            WITH n, ctdt, h, path, source, {_LEGACY_COURSE_DATA} AS use_legacy
            RETURN DISTINCT n.ten_nganh_vi AS nganh, ctdt.khoa AS khoa,
                   coalesce(ctdt.loai_hinh, ctdt.he) AS he, {_COURSE_CODE} AS ma_hp,
                   coalesce(source.ten_hp, {_COURSE_NAME}) AS ten_hp,
                   coalesce(source.so_tin_chi, CASE WHEN use_legacy THEN h.so_tin_chi END) AS so_tin_chi,
                   coalesce(source.so_tiet_ly_thuyet, CASE WHEN use_legacy THEN h.so_tiet_ly_thuyet END) AS tiet_lt,
                   coalesce(source.so_tiet_thuc_hanh, CASE WHEN use_legacy THEN h.so_tiet_thuc_hanh END) AS tiet_th,
                   CASE WHEN any(section IN nodes(path) WHERE section:YeuCauTuChon OR section:NhomHocPhanTuChon)
                        THEN 'Tự chọn'
                        WHEN any(section IN nodes(path) WHERE section:KhoiKienThuc)
                        THEN 'Bắt buộc' END AS loai
            ORDER BY khoa DESC, he, nganh
            LIMIT 12
            """,
            params,
        )
    else:
        rows = _run_read(
            f"""
            MATCH (h:HocPhan {{id: $course_id}})
            RETURN {_COURSE_CODE} AS ma_hp, {_COURSE_NAME} AS ten_hp, h.so_tin_chi AS so_tin_chi,
                   h.so_tiet_ly_thuyet AS tiet_lt, h.so_tiet_thuc_hanh AS tiet_th,
                   CASE h.bat_buoc WHEN true THEN 'Bắt buộc' WHEN false THEN 'Tự chọn' END AS loai
            """,
            params,
        )
    fields = {"so_tin_chi": "Tín chỉ", "tiet_lt": "Tiết lý thuyết", "tiet_th": "Tiết thực hành", "loai": "Loại"}
    lines = []
    for row in rows:
        details = [f"{label} {row[key]}" for key, label in fields.items()
                   if row.get(key) is not None and str(row[key]).strip()]
        if details:
            program = f"{_program_label(row)} | " if scope else ""
            lines.append(f"- {program}{row['ma_hp']} ({row['ten_hp']}) | " + " | ".join(details))
    return "CHI TIẾT HỌC PHẦN\n" + "\n".join(lines) if lines else ""


def _q_knowledge_block_courses(linked: Dict[str, Any]) -> str:
    if not linked.get("knowledge_block"):
        return ""
    scope, params = _course_scope(linked)
    rows = _run_read(
        f"""
        {scope}
        UNWIND [section IN nodes(path) WHERE section:KhoiKienThuc] AS block
        WITH DISTINCT n, ctdt, h, block
        ORDER BY h.id
        RETURN n.ten_nganh_vi AS nganh, ctdt.khoa AS khoa, coalesce(ctdt.loai_hinh, ctdt.he) AS he,
               coalesce(block.ten_khoi, block.ten) AS ten_khoi, block.tong_tin_chi AS tong_tin_chi,
               block.tin_chi_bat_buoc AS tin_chi_bat_buoc, block.tin_chi_tu_chon AS tin_chi_tu_chon,
               collect(DISTINCT {_COURSE_CODE} + ' ' + coalesce({_COURSE_NAME}, '')) AS hoc_phan
        ORDER BY khoa DESC, he, nganh
        LIMIT 8
        """,
        params,
    )
    return "\n".join(
        f"- {_program_label(row)} | {row['ten_khoi']} | Tổng {row['tong_tin_chi']} TC "
        f"| Bắt buộc {row['tin_chi_bat_buoc']} TC | Tự chọn {row['tin_chi_tu_chon']} TC"
        f"\n  Học phần: {', '.join(row['hoc_phan'])}"
        for row in rows
    )


def _get_requirements(linked: Dict[str, Any]) -> list[dict]:
    target = linked["course"]
    scope, params = _course_scope(linked)
    if not scope:
        rows = _run_read(
            """
            MATCH (h:HocPhan {id: $course_id})
            OPTIONAL MATCH path = (h)-[:YEU_CAU_TIEN_QUYET*1..5]->(pre:HocPhan)
            WHERE pre <> h
            WITH h, pre, min(length(path)) AS depth
            OPTIONAL MATCH (h)-[:CO_THE_SONG_HANH]->(co:HocPhan)
            RETURN pre.id AS pre_id, coalesce(pre.ma_hp, pre.ma_hoc_phan, pre.id) AS pre_code,
                   coalesce(pre.ten_hp, pre.ten, pre.ten_hoc_phan, '') AS pre_name, depth,
                   collect(DISTINCT coalesce(co.ma_hp, co.ma_hoc_phan, co.id)) AS corequisites,
                   [(next_hp:HocPhan)-[:YEU_CAU_TIEN_QUYET]->(h) |
                    coalesce(next_hp.ma_hp, next_hp.ma_hoc_phan, next_hp.id)] AS dependent,
                   h.noi_dung_tien_quyet AS raw_prerequisites, h.noi_dung_song_hanh AS raw_corequisites
            ORDER BY depth, pre_code
            """,
            {"course_id": target["id"]},
        )
        if not rows:
            return []
        required = {row["pre_code"]: row.get("pre_name", "") for row in rows if row.get("pre_id")}
        root = rows[0]
        raw = root.get("raw_prerequisites")
        required.update({code: required.get(code, "") for code in _codes(raw)})
        corequisites = set(root.get("corequisites", [])) | set(_codes(root.get("raw_corequisites")))
        return [{"program": "", "required": required, "corequisites": sorted(corequisites),
                 "dependent": sorted(set(root.get("dependent", []))),
                 "uncertain": _unclear_requirements(raw) or _unclear_requirements(root.get("raw_corequisites"))}]

    # Dữ liệu ở cạnh nguồn thuộc đúng chương trình. Các cạnh tiên quyết giữa node học phần có thể được dùng chung.
    rows = _run_read(
        f"""
        {scope}
        WITH DISTINCT ctdt, n, h
        OPTIONAL MATCH (ctdt)-[:TRICH_XUAT_TU]->(doc:SourceDocument)
        OPTIONAL MATCH (h)-[source:TRICH_XUAT_TU]->(doc)
        WITH n, ctdt, h, source, {_LEGACY_COURSE_DATA} AS use_legacy
        RETURN ctdt.id AS program_id, n.ten_nganh_vi AS nganh, ctdt.khoa AS khoa,
               coalesce(ctdt.loai_hinh, ctdt.he) AS he, h.id AS id,
               {_COURSE_CODE} AS code, coalesce(source.ten_hp, {_COURSE_NAME}) AS name,
               coalesce(source.noi_dung_tien_quyet, CASE WHEN use_legacy THEN h.noi_dung_tien_quyet END) AS prerequisites,
               coalesce(source.noi_dung_song_hanh, CASE WHEN use_legacy THEN h.noi_dung_song_hanh END) AS corequisites
        ORDER BY khoa DESC, he, program_id, id
        """,
        params,
    )
    return _requirements_by_program(rows, target)


def _codes(value: str | None) -> list[str]:
    return list(dict.fromkeys(find_course_codes(str(value or "").upper())))


def _unclear_requirements(value: str | None) -> bool:
    text = str(value or "").strip().casefold()
    return text not in {"", "-", "–", "—", "không", "không có"} and (
        not _codes(value) or "hoặc" in text or "/" in text
    )


def _requirements_by_program(rows: list[dict], target: dict) -> list[dict]:
    programs: dict[str, dict] = {}
    for row in rows:
        courses = programs.setdefault(row["program_id"], {})
        if row["code"] in courses:
            previous = courses[row["code"]]
            fields = ("prerequisites", "corequisites")
            if previous.get("conflicting_sources") or any(previous[field] != row[field] for field in fields):
                row = {**row, "conflicting_sources": True}
        courses[row["code"]] = row

    results = []
    for courses in programs.values():
        root = courses.get(target["code"])
        if not root:
            continue
        required = {}
        visited = {root["code"]}
        frontier = [root["code"]]
        uncertain = _unclear_requirements(root["corequisites"])
        for _ in range(5):
            next_frontier = []
            for code in frontier:
                course = courses.get(code)
                if not course or course["prerequisites"] is None or course.get("conflicting_sources"):
                    uncertain = True
                    continue
                text = course["prerequisites"]
                uncertain |= _unclear_requirements(text)
                for prerequisite in _codes(text):
                    if prerequisite not in visited:
                        visited.add(prerequisite)
                        required[prerequisite] = courses.get(prerequisite, {}).get("name") or ""
                        next_frontier.append(prerequisite)
            frontier = next_frontier
        results.append({
            "program": _program_label(root), "required": required, "corequisites": _codes(root["corequisites"]),
            "dependent": [code for code, course in courses.items()
                          if not course.get("conflicting_sources") and root["code"] in _codes(course["prerequisites"])],
            "uncertain": uncertain or root["corequisites"] is None,
        })
    return results


def _q_course_prerequisite(linked: Dict[str, Any]) -> str:
    target = linked.get("course")
    if not target:
        return ""
    results = _get_requirements(linked)
    lines = []
    for result in results:
        required = ", ".join(f"{code} ({name})" if name else code for code, name in result["required"].items())
        corequisites = ", ".join(result["corequisites"])
        dependent = ", ".join(result["dependent"])
        if result["uncertain"] and not (required or corequisites or dependent):
            continue
        absent = "Chưa xác minh được" if result["uncertain"] else "Không ghi nhận"
        program = f"{result['program']} | " if result["program"] else ""
        lines.append(
            f"- {program}Tiên quyết tối đa 5 cấp: {required or absent}"
            f" | Song hành: {corequisites or absent} | Là tiên quyết trực tiếp của: {dependent or absent}"
        )
        if result["uncertain"]:
            lines.append("  Dữ liệu ràng buộc chưa đầy đủ hoặc có điều kiện cần đối chiếu văn bản nguồn.")
    return f"RÀNG BUỘC HỌC PHẦN {target['code']} ({target['name']})\n" + "\n".join(lines) if lines else ""


def _q_check_eligibility(linked: Dict[str, Any]) -> str:
    target = linked.get("course")
    if not target:
        return ""
    results = _get_requirements(linked)
    if not results or all(result["uncertain"] and not (result["required"] or result["corequisites"]) for result in results):
        return ""
    completed = {course["code"].upper() for course in linked.get("completed_courses", [])}
    unresolved = linked.get("unresolved_completed", [])
    lines = [f"KIỂM TRA RÀNG BUỘC HỌC PHẦN {target['code']} ({target['name']})",
             f"- Đã hoàn thành: {', '.join(sorted(completed)) or 'Chưa cung cấp'}"]
    if unresolved:
        lines.append(f"- Học phần đã khai nhưng chưa đối chiếu được mã: {', '.join(unresolved)}")

    for result in results:
        missing = set(result["required"]) - completed
        corequisites = set(result["corequisites"]) - completed
        if result["uncertain"] or unresolved:
            status = "Chưa đủ dữ liệu để kết luận."
        elif missing:
            status = "CHƯA ĐỦ ĐIỀU KIỆN tiên quyết."
        elif corequisites:
            status = "Đã đáp ứng tiên quyết. Cần đối chiếu học phần song hành khi đăng ký."
        else:
            status = "ĐỦ ĐIỀU KIỆN theo các ràng buộc học phần ghi nhận được."
        lines.append(f"- {result['program'] or target['code']}: {status}")
        if missing:
            lines.append(f"  Tiên quyết chưa xác nhận đã hoàn thành: {', '.join(sorted(missing))}.")
        if corequisites:
            lines.append(f"  Song hành cần kiểm tra: {', '.join(sorted(corequisites))}.")
    return "\n".join(lines)


def _q_program_outcomes(linked: Dict[str, Any]) -> str:
    where_sql, params = _program_filter_clauses(linked)
    if not params:
        return ""
    rows = _run_read(
        f"""
        MATCH (ctdt:ChuongTrinhDaoTao)-[:THUOC_VE]->(n:Nganh)
        {where_sql}
        WITH ctdt, n,
             [(ctdt)-[:CO|DAT_CHUAN_DAU_RA]->(cdr:ChuanDauRa) | cdr.noi_dung] AS chuan_dau_ra,
             [(ctdt)-[:CO|CO_CO_HOI_VIEC_LAM]->(vt:ViTriViecLam) | vt.noi_dung] AS vi_tri_viec_lam,
             [(ctdt)-[:CO|CO_MUC_TIEU_DAO_TAO]->(mt:MucTieuDaoTao) | mt.noi_dung] AS muc_tieu,
             [(ctdt)-[:DAT_DUOC|TAO_NEN_TANG]->(kn:KhaNangHocTap) | kn.noi_dung] AS kha_nang_hoc_tap
        RETURN n.ten_nganh_vi AS nganh, ctdt.khoa AS khoa, coalesce(ctdt.loai_hinh, ctdt.he) AS he,
               chuan_dau_ra, vi_tri_viec_lam, muc_tieu, kha_nang_hoc_tap
        ORDER BY khoa DESC, he, nganh
        LIMIT 12
        """,
        params,
    )
    sections = {
        "chuan_dau_ra": "Chuẩn đầu ra", "vi_tri_viec_lam": "Vị trí việc làm",
        "muc_tieu": "Mục tiêu đào tạo", "kha_nang_hoc_tap": "Khả năng học tập sau tốt nghiệp",
    }
    parts = []
    for row in rows:
        details = []
        for key, title in sections.items():
            values = dict.fromkeys(str(value).strip() for value in row.get(key, []) if value)
            if values:
                details.append(title + "\n- " + "\n- ".join(values))
        if details:
            parts.append(f"{_program_label(row)}\n" + "\n".join(details))
    return "\n\n".join(parts)


def _q_graduation_req(linked: Dict[str, Any]) -> str:
    where_sql, params = _program_filter_clauses(linked)
    if not params:
        return ""
    rows = _run_read(
        f"""
        MATCH (ctdt:ChuongTrinhDaoTao)-[:THUOC_VE]->(n:Nganh)
        {where_sql}
        CALL {{
            WITH ctdt
            MATCH (ctdt)-[:YEU_CAU|CO|CO_DIEU_KIEN_TOT_NGHIEP]->(dk:DieuKienTotNghiep)
            RETURN collect(DISTINCT coalesce(dk.noi_dung, dk.text)) AS dieu_kien
        }}
        CALL {{
            WITH ctdt
            MATCH (ctdt)-[:CO_KHOI_KIEN_THUC|CO_YEU_CAU_TU_CHON|YEU_CAU|CO*1..2]->(yc:YeuCauTuChon)
            WHERE any(term IN ($terms + ['tốt nghiệp']) WHERE toLower(
                         coalesce(yc.noi_dung_yeu_cau, '') + ' ' + coalesce(yc.mo_ta, '') + ' ' + coalesce(yc.text, '')
                     ) CONTAINS term)
            RETURN collect(DISTINCT coalesce(yc.noi_dung_yeu_cau, yc.noi_dung, yc.text)) AS tu_chon
        }}
        CALL {{
            WITH ctdt
            MATCH (ctdt)-[:CO_KHOI_KIEN_THUC|CO_YEU_CAU_TU_CHON|CO_NHOM_THANH_PHAN|GOM_HOC_PHAN*1..4]->(h:HocPhan)
            WHERE any(term IN $terms WHERE toLower({_COURSE_NAME}) CONTAINS term)
            OPTIONAL MATCH (ctdt)-[:TRICH_XUAT_TU]->(doc:SourceDocument)
            OPTIONAL MATCH (h)-[source:TRICH_XUAT_TU]->(doc)
            WITH ctdt, h, source, {_LEGACY_COURSE_DATA} AS use_legacy
            RETURN collect(DISTINCT {{
                name: coalesce(source.ten_hp, {_COURSE_NAME}), code: {_COURSE_CODE},
                credits: coalesce(source.so_tin_chi, CASE WHEN use_legacy THEN h.so_tin_chi END)
            }}) AS hoc_phan
        }}
        RETURN n.ten_nganh_vi AS nganh, ctdt.khoa AS khoa, coalesce(ctdt.loai_hinh, ctdt.he) AS he,
               dieu_kien, tu_chon, hoc_phan
        ORDER BY khoa DESC, he, nganh
        LIMIT 12
        """,
        {**params, "terms": ["thực tập", "luận văn", "khóa luận", "đồ án tốt nghiệp"]},
    )
    lines = []
    for row in rows:
        details = [f"Điều kiện tốt nghiệp: {value}" for value in row["dieu_kien"] if value]
        details.extend(f"Yêu cầu tự chọn trong CTĐT: {value}" for value in row["tu_chon"] if value)
        for course in row["hoc_phan"]:
            credits = f" ({course['credits']} tín chỉ)" if course["credits"] is not None else ""
            details.append(f"Học phần {course['code']} {course['name']}{credits}")
        if details:
            lines.append(_program_label(row) + "\n- " + "\n- ".join(details))
    return "\n\n".join(lines)


def _q_list_programs(linked: Dict[str, Any]) -> str:
    where_sql, params = _program_filter_clauses(linked)
    rows = _run_read(
        f"""
        MATCH (ctdt:ChuongTrinhDaoTao)-[:THUOC_VE]->(n:Nganh)
        {where_sql}
        RETURN DISTINCT n.ten_nganh_vi AS nganh,
               ctdt.khoa AS khoa,
               coalesce(ctdt.loai_hinh, ctdt.he) AS he,
               ctdt.tong_tin_chi AS tong_tin_chi
        ORDER BY ctdt.khoa DESC, nganh ASC
        LIMIT 25
        """,
        params,
    )
    if not rows:
        return ""
    lines = ["DỮ LIỆU TỪ HỆ THỐNG (Fast Path - Danh sách Chương trình đào tạo):"]
    for idx, r in enumerate(rows, 1):
        lines.append(
            f"{idx}. {r.get('nganh')} | Khóa {r.get('khoa')} | {r.get('he')} | {r.get('tong_tin_chi')} TC"
        )
    return "\n".join(lines)


TEMPLATE_HANDLERS: Dict[str, Callable[[Dict[str, Any]], str]] = {
    "program_overview": _q_program_overview,
    "program_credits": _q_program_credits,
    "program_course_count": _q_program_course_count,
    "course_detail": _q_course_detail,
    "course_prerequisite": _q_course_prerequisite,
    "check_eligibility": _q_check_eligibility,
    "program_outcomes": _q_program_outcomes,
    "graduation_req": _q_graduation_req,
    "list_programs": _q_list_programs,
    "knowledge_block_courses": _q_knowledge_block_courses,
}


def execute_fast_path(intent: Optional[str], linked_entities: Dict[str, Any]) -> str:
    """Execute a parameterized Cypher template for the given intent."""
    if intent not in TEMPLATE_HANDLERS or linked_entities.get("unresolved_filters"):
        return ""
    handler = TEMPLATE_HANDLERS[intent]
    return handler(linked_entities)
