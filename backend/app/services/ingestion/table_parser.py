import re
import unicodedata
from typing import Optional

import pandas as pd
import pdfplumber


TABLE_SETTINGS = {
    "vertical_strategy": "lines",
    "horizontal_strategy": "lines",
    "snap_tolerance": 3,
    "join_tolerance": 3,
}

COURSE_CODE = re.compile(r"[A-Z]{2,3}\d{3,4}[A-Z]*")
_SPACED_COURSE_CODE = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2,3}(?:\s*\d){3,4}[A-Z]*(?![A-Za-z0-9])")
COLUMN_ALIASES = {
    "TT": ("tt", "t t", "stt"),
    "Mã học phần": ("ma so hoc phan", "ma hoc phan", "ma so hp", "ma hp", "mshp", "ma so"),
    "Tên học phần": ("ten hoc phan", "ten hp"),
    "Số tín chỉ": ("so tin chi", "tin chi", "so tc", "tc"),
    "Bắt buộc": ("bat buoc", "bb"),
    "Tự chọn": ("tu chon",),
    "Số tiết LT": ("so tiet lt", "ly thuyet", "lt", "so tiet ly thuyet"),
    "Số tiết TH": ("so tiet th", "thuc hanh", "th", "so tiet thuc hanh"),
    "Học phần tiên quyết": ("hoc phan tien quyet", "hp tien quyet", "tien quyet"),
    "Học phần song hành": ("hoc phan song hanh", "hp song hanh", "song hanh"),
    "Yêu cầu học phần": ("hoc phan tien quyet/song hanh", "hoc phan tien quyet / song hanh", "tien quyet/song hanh"),
    "Học kỳ": ("hoc ky", "hk", "hk thuc hien", "hoc ky thuc hien"),
    "Ghi chú": ("ghi chu", "ghi chu khac"),
}
SECTION_HEADINGS = {
    "framework": r"khung (?:chuong trinh(?: dao tao| day hoc)?|dao tao)|danh (?:sach|muc) (?:cac )?hoc phan(?: trong chuong trinh)?",
    "schedule": r"ke hoach (?:day hoc|giang day|hoc tap|dao tao)(?: du kien)?|tien do (?:day hoc|dao tao)",
    "descriptions": r"(?:mo ta|tom tat)(?: tom tat)? (?:noi dung )?(?:cac )?(?:hoc phan|mon hoc)",
    "other": r"ma tran\b.*|phu luc\b.*|de cuong chi tiet\b.*",
}
DESCRIPTION_HEADERS = {"mo ta tom tat hoc phan", "mo ta hoc phan", "tom tat hoc phan", "noi dung tom tat",
                       "mo ta tom tat", "mo ta", "noi dung hoc phan", "mo ta noi dung hoc phan"}
TEACHING_UNIT_HEADERS = {"don vi giang day hoc phan", "don vi giang day", "don vi phu trach"}


def find_course_codes(value: str) -> list[str]:
    cleaned = re.sub(r"(?<=\d)(?:…|\.{3})(?=\d)", "", value)
    cleaned = re.sub(r"(?<!\w)([A-Z])[ \t]+([A-Z])(?=[ \t]*\d)", r"\1\2", cleaned)
    return ["".join(code.split()) for code in _SPACED_COURSE_CODE.findall(cleaned)]


def _clean_cell(value: Optional[str]) -> str:
    return " ".join(unicodedata.normalize("NFC", value or "").split())


def _normalize_header(value: str) -> str:
    return "".join(
        char for char in unicodedata.normalize("NFD", value.lower().replace("đ", "d"))
        if not unicodedata.combining(char)
    )


def _column_positions(row: list[str]) -> dict[str, int]:
    normalized = [_normalize_header(value) for value in row]
    return {
        name: next(index for index, value in enumerate(normalized) if value in aliases)
        for name, aliases in COLUMN_ALIASES.items()
        if any(value in aliases for value in normalized)
    }


def detect_curriculum_section(text: str) -> str | None:
    title = re.sub(r"[*_#]", "", _normalize_header(_clean_cell(text))).strip()
    title = re.sub(r"^(?:(?:muc|phan)\s+)?(?:[ivx]+|\d+(?:\.\d+)*)(?:[.):]|\s)+\s*", "", title)
    title = title.strip(" .*_:")
    return next((section for section, pattern in SECTION_HEADINGS.items() if re.fullmatch(pattern, title)), None)


def _section_map(pages) -> dict[int, list[tuple[float, str]]]:
    current = "unknown"
    result = {}
    for page in pages:
        boundaries = [(0.0, current)]
        for line in sorted(page.extract_text_lines(), key=lambda item: item["top"]):
            section = detect_curriculum_section(line["text"])
            if section and section != current:
                current = section
                boundaries.append((line["top"], section))
        result[page.page_number] = boundaries
    return result


def _table_section(boundaries: list[tuple[float, str]], top: float) -> str:
    return next(section for offset, section in reversed(boundaries) if offset <= top)


def _extract_table_with_merged_fill(table) -> list[list[str]]:
    raw_grid = table.extract()
    rows = table.rows
    if not rows:
        return []

    column_starts = sorted({cell[0] for cell in table.cells})
    merged_values = [
        (bbox, value)
        for row, raw_row in zip(rows, raw_grid)
        for bbox, raw in zip(row.cells, raw_row)
        if bbox is not None and (value := _clean_cell(raw))
    ]

    filled_rows = []
    for row, raw_row in zip(rows, raw_grid):
        top = row.bbox[1]
        filled_rows.append([
            _clean_cell(raw) if bbox is not None else next((
                value for (x0, y0, x1, y1), value in merged_values
                if x0 <= left < x1 and y0 <= top < y1
            ), "")
            for left, bbox, raw in zip(column_starts, row.cells, raw_row)
        ])
    return filled_rows


def extract_program_information(pdf_path: str) -> dict[str, str]:
    """Read the summary key/value table used by curriculum descriptions."""
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages[:4]:
            for table in page.find_tables(table_settings=TABLE_SETTINGS):
                fields = {
                    _normalize_header(_clean_cell(row[0])): _clean_cell(row[1])
                    for row in table.extract() if len(row) == 2
                }
                if {"ten chuong trinh (tieng viet)", "ma so nganh dao tao"} <= fields.keys():
                    return fields
    return {}


def extract_curriculum_dataframe(pdf_path: str) -> Optional[pd.DataFrame]:
    """Extract course tables into canonical columns with source PDF page numbers."""
    data_rows: list[dict[str, str]] = []
    source_pages: list[int] = []
    warnings: list[str] = []
    previous_layout: tuple[float, ...] = ()
    previous_positions: dict[str, int] = {}
    previous_page = 0
    framework_started = False
    framework_complete = False

    with pdfplumber.open(pdf_path) as pdf:
        sections = _section_map(pdf.pages)
        explicit_framework = any(section == "framework" for markers in sections.values() for _, section in markers)
        allowed_section = "framework" if explicit_framework else "unknown"
        for page in pdf.pages:
            if framework_complete:
                break
            boundaries = sections[page.page_number]
            if not any(section == allowed_section for _, section in boundaries):
                continue
            for table in page.find_tables(table_settings=TABLE_SETTINGS):
                if _table_section(boundaries, table.bbox[1]) != allowed_section:
                    continue
                rows = _extract_table_with_merged_fill(table)
                layout = tuple(sorted({round(cell[0], 1) for cell in table.cells}))
                header_index = None
                positions = {}
                for index, row in enumerate(rows):
                    positions = _column_positions(row)
                    if {"Mã học phần", "Tên học phần", "Số tín chỉ"} <= positions.keys():
                        header_index = index
                        break

                if header_index is not None and any(
                    _normalize_header(value) in DESCRIPTION_HEADERS for value in rows[header_index]
                ):
                    continue

                if header_index is None:
                    if not previous_positions or page.page_number != previous_page + 1:
                        continue
                    if len(layout) != len(previous_layout) or any(
                        abs(left - right) > 3 for left, right in zip(layout, previous_layout)
                    ):
                        continue
                    positions = previous_positions
                    code_index = positions["Mã học phần"]
                    if not any(find_course_codes(row[code_index]) for row in rows if len(row) > code_index):
                        continue
                else:
                    rows = rows[header_index + 1:]

                has_block_heading = any(
                    len(values := {value for value in row if value}) == 1
                    and next(iter(values)).lower().startswith("khối kiến thức")
                    for row in rows
                )
                semester_table = any(value.lower().startswith("học kỳ ") for row in rows[:4] for value in row)
                if framework_started and semester_table and not has_block_heading:
                    continue
                if has_block_heading and not framework_started:
                    framework_started = True
                    data_rows.clear()
                    source_pages.clear()
                    warnings.clear()

                previous_layout = layout
                previous_positions = positions
                previous_page = page.page_number

                for row in rows:
                    if not any(row):
                        continue
                    values = list(dict.fromkeys(value for value in row if value))
                    data = {name: row[index] for name, index in positions.items() if index < len(row)}
                    first_value = values[0]
                    if len(values) == 1 and "khối kiến thức" in first_value.lower():
                        data = {"TT": f"BLOCK_HEADER:{first_value}"}
                    elif first_value.casefold().startswith(("cộng", "tổng cộng")):
                        data = {"TT": first_value}
                    else:
                        codes = find_course_codes(data.get("Mã học phần", ""))
                        if not codes:
                            if data.get("TT", "").isdigit() and data.get("Tên học phần"):
                                warnings.append(
                                    f"Trang {page.page_number}, dòng {data['TT']}: "
                                    f"không đọc được mã học phần của {data['Tên học phần']}."
                                )
                            continue
                        data["Mã học phần"] = ", ".join(codes)
                    data_rows.append(data)
                    source_pages.append(page.page_number)
                    if framework_started and first_value.casefold().startswith("tổng cộng"):
                        framework_complete = True
                        break
                if framework_complete:
                    break

    if not data_rows:
        return None
    frame = pd.DataFrame(data_rows, columns=list(COLUMN_ALIASES)).fillna("")
    frame.attrs["source_pages"] = source_pages
    frame.attrs["warnings"] = warnings
    return frame


def extract_course_descriptions(pdf_path: str, course_ids: set[str]) -> dict[str, dict]:
    """Read optional descriptions only from a table with an explicit description column."""
    details: dict[str, dict] = {}
    if not course_ids:
        return details
    with pdfplumber.open(pdf_path) as pdf:
        sections = _section_map(pdf.pages)
        explicit = any(section == "descriptions" for markers in sections.values() for _, section in markers)
        allowed_sections = {"descriptions"} if explicit else {"unknown", "descriptions"}
        for page in pdf.pages:
            boundaries = sections[page.page_number]
            if not any(section in allowed_sections for _, section in boundaries):
                continue
            for table in page.find_tables(table_settings=TABLE_SETTINGS):
                if _table_section(boundaries, table.bbox[1]) not in allowed_sections:
                    continue
                rows = table.extract()
                for index, row in enumerate(rows[:4]):
                    cells = [_normalize_header(_clean_cell(value)) for value in row]
                    columns = _column_positions([_clean_cell(value) for value in row])
                    description = next((i for i, value in enumerate(cells) if value in DESCRIPTION_HEADERS), None)
                    if "Mã học phần" in columns and description is not None:
                        break
                else:
                    continue
                teaching_unit = next((i for i, value in enumerate(cells) if value in TEACHING_UNIT_HEADERS), None)
                code_column = columns["Mã học phần"]
                for row in rows[index + 1:]:
                    codes = find_course_codes(_clean_cell(row[code_column]))
                    if len(codes) != 1 or codes[0] not in course_ids:
                        continue
                    fields = {
                        "mo_ta": _clean_cell(row[description]),
                        "don_vi_giang_day": _clean_cell(row[teaching_unit]) if teaching_unit is not None else "",
                    }
                    if any(fields.values()):
                        stored = details.setdefault(codes[0], {"trang_mo_ta": page.page_number})
                        for key, value in fields.items():
                            if value and not stored.get(key):
                                stored[key] = value

            if not any(section == "descriptions" for _, section in boundaries):
                continue
            lines = [
                _clean_cell(line["text"]) for line in page.extract_text_lines()
                if _table_section(boundaries, line["top"]) == "descriptions"
            ]
            text = "\n".join(lines)
            entries = list(re.finditer(
                rf"(?m)^\s*(?:\d+[.)]\s+)?({COURSE_CODE.pattern})\s*[-:–]\s*[^\n]+\n", text
            ))
            for index, entry in enumerate(entries):
                code = entry.group(1)
                if code not in course_ids or details.get(code, {}).get("mo_ta"):
                    continue
                stop = entries[index + 1].start() if index + 1 < len(entries) else len(text)
                description = text[entry.end():stop].strip()
                if description:
                    details.setdefault(code, {}).update(mo_ta=description, trang_mo_ta=page.page_number)
    return details
