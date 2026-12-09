import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from app.schemas.ingestion import StagingGraphPayload


@dataclass(frozen=True)
class Major:
    id: str
    name: str
    english_name: str
    aliases: tuple[str, ...] = ()
    clc_codes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Unit:
    id: str
    label: str
    name: str
    aliases: tuple[str, ...] = ()
    parent_id: str | None = None
    effective_from: str | None = None
    effective_until: str | None = None


catalog_path = Path(__file__).resolve().parents[1] / "data" / "academic_catalog.json"
with catalog_path.open(encoding="utf-8") as catalog_file:
    catalog = json.load(catalog_file)

MAJORS = {item["id"]: Major(**item) for item in catalog["majors"]}
UNITS = {item["id"]: Unit(**item) for item in catalog["units"]}
UNIT_NAME_FIELDS = {"Khoa": "ten_khoa", "BoMon": "ten_bomon", "Truong": "ten_truong"}
CLC_CODES = {code: major for major in MAJORS.values() for code in major.clc_codes}


def normalize_name(value: str) -> str:
    folded = unicodedata.normalize("NFD", value.casefold().replace("đ", "d").replace("&", " va "))
    plain = "".join(char for char in folded if not unicodedata.combining(char))
    return " ".join(re.findall(r"[a-z0-9]+", plain))


def _aliases(entries):
    index = {}
    for entry in entries:
        names = [entry.name, *entry.aliases]
        if isinstance(entry, Major):
            names.append(entry.english_name)
        for name in names:
            index.setdefault(normalize_name(name), set()).add(entry.id)
    return {name: ids.pop() for name, ids in index.items() if len(ids) == 1}


MAJOR_NAMES = _aliases(MAJORS.values())
UNIT_NAMES = _aliases(UNITS.values())


def major_by_code(value: str) -> Major | None:
    code = value.strip().upper()
    return MAJORS.get(code) or CLC_CODES.get(code)


def major_by_name(value: str) -> Major | None:
    key = normalize_name(value)
    key = re.sub(r"^nganh ", "", key)
    key = re.sub(r" (?:chuong trinh )?(?:chat luong cao|high quality program|clc|ctclc)$", "", key)
    return MAJORS.get(MAJOR_NAMES.get(key, ""))


def unit_by_name(value: str) -> Unit | None:
    return UNITS.get(UNIT_NAMES.get(normalize_name(value), ""))


def canonical_properties(label: str, entity_id: str) -> dict:
    if label == "Nganh" and (major := MAJORS.get(entity_id)):
        return {
            "ten_nganh_vi": major.name,
            "ten_nganh_en": major.english_name,
            "bi_danh": list(major.aliases),
        }
    if (unit := UNITS.get(entity_id)) and unit.label == label:
        properties = {UNIT_NAME_FIELDS[label]: unit.name, "bi_danh": list(unit.aliases)}
        if unit.effective_from:
            properties["hieu_luc_tu"] = unit.effective_from
        if unit.effective_until:
            properties["hieu_luc_den"] = unit.effective_until
        return properties
    return {}


def apply_catalog_names(payload: StagingGraphPayload) -> None:
    for node in payload.nodes:
        properties = canonical_properties(node.label, node.id)
        if properties:
            node.properties.update(properties)
            if node.label == "Nganh":
                node.text = f"{properties['ten_nganh_vi']} ({properties['ten_nganh_en']})"
            else:
                node.text = properties[UNIT_NAME_FIELDS[node.label]]
