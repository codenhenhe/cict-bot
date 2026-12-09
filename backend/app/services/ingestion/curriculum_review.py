from app.schemas.ingestion import CourseAddition, IngestionReviewPatch, ProgramReview, StagingEdge, StagingGraphPayload, StagingNode, missing_course_warning
from app.services.academic_catalog import MAJORS, UNITS, apply_catalog_names, major_by_code, major_by_name
from app.services.ingestion.table_parser import COURSE_CODE, find_course_codes


def course_search_text(code: str, fields: dict) -> str:
    parts = [f"Học phần {code} - {fields.get('ten_hp', '')}".rstrip(" -")]
    for field, title in (
        ("so_tin_chi", "Tín chỉ"), ("so_tiet_ly_thuyet", "Tiết lý thuyết"),
        ("so_tiet_thuc_hanh", "Tiết thực hành"), ("don_vi_giang_day", "Đơn vị giảng dạy"),
        ("noi_dung_tien_quyet", "Tiên quyết"), ("noi_dung_song_hanh", "Song hành"),
        ("yeu_cau_hoc_phan", "Yêu cầu học phần"), ("hoc_ky", "Học kỳ"), ("ghi_chu", "Ghi chú"), ("mo_ta", "Mô tả"),
    ):
        value = fields.get(field)
        if value is not None and str(value).strip():
            parts.append(f"{title}: {value}")
    return "\n".join(parts)


def _set_manage_unit(payload: StagingGraphPayload, program_id: str, unit_id: str | None) -> None:
    if unit_id and unit_id not in UNITS:
        raise ValueError("Đơn vị quản lý chưa có trong danh mục.")

    major_ids = {node.id for node in payload.nodes if node.label == "Nganh"}
    units = {node.id for node in payload.nodes if node.label in {"Khoa", "BoMon", "Truong", "DonViChuaDoiChieu"}}
    previous = {
        edge.target for edge in payload.edges
        if (edge.source == program_id and edge.type == "QUAN_LY_BOI")
        or (edge.source in major_ids and edge.type == "THUOC_VE" and edge.target in units)
    }
    unresolved_nodes = [node for node in payload.nodes if node.label == "DonViChuaDoiChieu"]
    unresolved = {node.id for node in unresolved_nodes}
    original = next(
        (node.properties["ten_nguon"] for node in payload.nodes if node.id in previous and node.properties.get("ten_nguon")),
        "",
    )
    payload.edges = [
        edge for edge in payload.edges
        if not (edge.source == program_id and edge.type == "QUAN_LY_BOI")
        and not (edge.source in major_ids and edge.type == "THUOC_VE" and edge.target in previous)
        and edge.source not in unresolved and edge.target not in unresolved
    ]
    payload.nodes = [node for node in payload.nodes if node.id not in unresolved]
    for old_id in previous - {unit_id}:
        if not any(edge.target == old_id or (edge.source == old_id and edge.type != "THUOC_VE") for edge in payload.edges):
            payload.nodes = [node for node in payload.nodes if node.id != old_id]
            payload.edges = [edge for edge in payload.edges if edge.source != old_id]
    if not unit_id:
        return

    nodes = {node.id: node for node in payload.nodes}
    unit = UNITS[unit_id]
    if unit_id not in nodes:
        payload.nodes.append(StagingNode(
            id=unit.id, label=unit.label, properties={"ten_nguon": original}, extracted_by="manual",
        ))
    payload.edges.append(StagingEdge(source=program_id, target=unit.id, type="QUAN_LY_BOI", extracted_by="manual"))
    if unit.parent_id:
        parent = UNITS[unit.parent_id]
        if parent.id not in nodes:
            payload.nodes.append(StagingNode(id=parent.id, label=parent.label, extracted_by="manual"))
        if not any(edge.source == unit.id and edge.target == parent.id and edge.type == "THUOC_VE" for edge in payload.edges):
            payload.edges.append(StagingEdge(
                source=unit.id, target=parent.id, type="THUOC_VE", extracted_by="manual"
            ))


def _update_program(payload: StagingGraphPayload, review: ProgramReview) -> dict[str, str]:
    changes = review.model_dump(exclude_unset=True)
    change_unit = "unit_id" in changes
    unit_id = changes.pop("unit_id", None)
    requested_major = changes.pop("major_id", None)
    program = next((node for node in payload.nodes if node.label == "ChuongTrinhDaoTao"), None)
    major_node = next((node for node in payload.nodes if node.label == "Nganh"), None)
    old_program_id = program.id if program else "UNKNOWN"
    major = MAJORS.get(major_node.id) if major_node else None
    if requested_major:
        major = major_by_code(requested_major) or major_by_name(requested_major)
        if not major:
            raise ValueError("Ngành chưa có trong danh mục.")

    fields = {**(program.properties if program else {}), **changes}
    cohort = fields.get("khoa")
    program_type = fields.get("loai_hinh")
    new_program_id = old_program_id
    if major and cohort and program_type:
        suffix = "CLC" if program_type == "Chất lượng cao" else "STD"
        new_program_id = f"{major.id}_{cohort}_{suffix}"
    elif requested_major or not program or {"khoa", "loai_hinh"} & changes.keys():
        raise ValueError("Chọn ngành, khóa tuyển sinh và loại hình để xác định mã chương trình.")

    if program is None:
        program = StagingNode(id=old_program_id, label="ChuongTrinhDaoTao")
        payload.nodes.append(program)
    if major and major_node is None:
        major_node = StagingNode(id=major.id, label="Nganh", extracted_by="manual")
        payload.nodes.append(major_node)

    identifiers = {}
    if new_program_id != old_program_id:
        identifiers[old_program_id] = new_program_id
        identifiers.update({
            node.id: new_program_id + node.id[len(old_program_id):]
            for node in payload.nodes if node.id.startswith(old_program_id + "_")
        })
    if major and major_node and major_node.id != major.id:
        identifiers[major_node.id] = major.id
        major_node.extracted_by = "manual"
    next_ids = [identifiers.get(node.id, node.id) for node in payload.nodes]
    if len(set(next_ids)) != len(next_ids):
        raise ValueError("Mã ngành hoặc chương trình mới trùng với một thực thể trong bản duyệt.")

    for node in payload.nodes:
        node.id = identifiers.get(node.id, node.id)
    for edge in payload.edges:
        edge.source = identifiers.get(edge.source, edge.source)
        edge.target = identifiers.get(edge.target, edge.target)

    if major_node and not any(edge.source == program.id and edge.target == major_node.id and edge.type == "THUOC_VE"
                              for edge in payload.edges):
        payload.edges.append(StagingEdge(source=program.id, target=major_node.id, type="THUOC_VE", extracted_by="manual"))
    program.properties = {key: value for key, value in fields.items() if value is not None}
    program.properties["ma_chuong_trinh"] = program.id
    program.extracted_by = "manual"
    program.text = " · ".join(str(value) for value in (
        f"Chương trình đào tạo {major.name}" if major else "Chương trình đào tạo",
        f"Khóa {cohort}" if cohort else None, program_type,
        f"{fields['tong_tin_chi']} tín chỉ" if fields.get("tong_tin_chi") else None,
        f"{fields['thoi_gian_dao_tao']} năm" if fields.get("thoi_gian_dao_tao") else None, fields.get("ngon_ngu"),
    ) if value)
    if change_unit:
        _set_manage_unit(payload, program.id, unit_id)
    return identifiers


def _apply_course_fields(payload: StagingGraphPayload, node: StagingNode, changes: dict) -> None:
    node.properties.update(changes)
    node.text = course_search_text(node.id, node.properties)
    node.extracted_by = "manual"
    for field, relation in (("noi_dung_tien_quyet", "YEU_CAU_TIEN_QUYET"), ("noi_dung_song_hanh", "CO_THE_SONG_HANH")):
        if field in changes:
            payload.edges = [edge for edge in payload.edges if not (edge.source == node.id and edge.type == relation)]
            payload.edges.extend(StagingEdge(
                source=node.id, target=code, type=relation, extracted_by="manual",
            ) for code in dict.fromkeys(find_course_codes(changes[field])) if code != node.id)


def _add_course(payload: StagingGraphPayload, addition: CourseAddition, identifiers: dict[str, str]) -> None:
    code = "".join(addition.ma_hp.upper().split())
    if not COURSE_CODE.fullmatch(code) or not (addition.ten_hp or "").strip():
        raise ValueError("Nhập mã học phần hợp lệ (ví dụ CT101) và tên học phần.")
    if any(node.id == code for node in payload.nodes):
        raise ValueError(f"Mã học phần {code} đã có trong bản duyệt.")

    warning = None
    if addition.warning:
        warning = missing_course_warning(addition.warning) if addition.warning in payload.warnings else None
        if not warning:
            raise ValueError("Cảnh báo này đã thay đổi. Mở lại bản duyệt để cập nhật.")

    program = next((node for node in payload.nodes if node.label == "ChuongTrinhDaoTao"), None)
    group_id = identifiers.get(addition.group_id, addition.group_id) if addition.group_id else None
    if group_id and not any(
        node.id == group_id and node.label in {"KhoiKienThuc", "NhomHocPhanTuChon", "YeuCauTuChon"}
        for node in payload.nodes
    ):
        raise ValueError("Khối hoặc nhóm học phần không có trong bản duyệt.")
    if not program:
        raise ValueError("Cần lưu thông tin chương trình đào tạo để thêm học phần.")

    node = StagingNode(id=code, label="HocPhan", properties={"ma_hp": code}, extracted_by="manual")
    page = warning["page"] if warning else addition.trang_nguon
    if page is not None:
        node.properties["trang_nguon"] = page
    if warning:
        node.properties["dong_nguon"] = int(warning["row"])
    fields = {
        key: (value or "").strip()
        for key, value in addition.model_dump(exclude={"ma_hp", "warning", "group_id", "trang_nguon"}, exclude_unset=True).items()
    }
    _apply_course_fields(payload, node, fields)
    payload.nodes.append(node)
    payload.edges.append(StagingEdge(
        source=group_id or program.id, target=code, type="GOM_HOC_PHAN", extracted_by="manual",
    ))
    if warning:
        payload.warnings.remove(warning["warning"])


def apply_review_patch(payload: StagingGraphPayload, review: IngestionReviewPatch) -> None:
    identifiers = {}
    if review.program:
        if payload.category != "chuyen_nganh_dao_tao":
            raise ValueError("Tài liệu này không có chương trình đào tạo.")
        identifiers = _update_program(payload, review.program)

    if review.new_courses and payload.category != "chuyen_nganh_dao_tao":
        raise ValueError("Chỉ có thể thêm học phần vào chương trình đào tạo.")
    for addition in review.new_courses:
        _add_course(payload, addition, identifiers)

    nodes = {node.id: node for node in payload.nodes}
    for course_id, edits in review.courses.items():
        node = nodes.get(course_id)
        if not node or node.label != "HocPhan":
            raise ValueError(f"Học phần {course_id} không có trong bản duyệt.")
        changes = {key: (value or "").strip() for key, value in edits.model_dump(exclude_unset=True).items()}
        _apply_course_fields(payload, node, changes)

    for node_id, text in review.texts.items():
        node = nodes.get(node_id)
        if payload.category == "chuyen_nganh_dao_tao" or not node:
            raise ValueError("Không thể sửa nội dung tại mục này.")
        node.text = text.strip()
        if "noi_dung" in node.properties:
            node.properties["noi_dung"] = node.text
        node.extracted_by = "manual"

    apply_catalog_names(payload)
