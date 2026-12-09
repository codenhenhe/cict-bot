import asyncio
from typing import Dict, List

import fitz

from app.schemas.ingestion import StagingEdge, StagingGraphPayload, StagingNode
from app.scripts.XuLyChuongTrinhDaoTao import CurriculumETL
from app.scripts.build_graph import QuyCheDocument, ReferenceExtractor
from app.scripts.pdf_processing import PDFProcessor
from app.services.ingestion.llm_postprocessor import (
    extract_unstructured_with_llm,
    postprocess_staging_payload,
)


class BaseDocumentExtractor:
    async def extract(self, doc_id: str, filename: str, category: str, file_path: str) -> StagingGraphPayload:
        raise NotImplementedError


def _read_pdf_text(file_path: str) -> str:
    doc = fitz.open(file_path)
    try:
        return "\n".join(page.get_text("text") for page in doc)
    finally:
        doc.close()


class CurriculumExtractor(BaseDocumentExtractor):
    async def extract(self, doc_id: str, filename: str, category: str, file_path: str) -> StagingGraphPayload:
        etl = CurriculumETL(file_path, init_embedder=False)
        await asyncio.to_thread(etl.process)

        nodes: List[StagingNode] = []
        seen_ids = set()
        for node in etl.nodes:
            if hasattr(node, "metadata"):
                props = dict(node.metadata or {})
                label = str(props.pop("type", "Entity"))
                node_id = str(node.node_id)
                text = str(node.text or "")
            else:
                label = str(node.get("type", "Entity"))
                node_id = str(node.get("id", ""))
                props = dict(node.get("properties") or {})
                text = str(props.get("text") or "")

            if not node_id or node_id in seen_ids:
                continue
            seen_ids.add(node_id)
            nodes.append(
                StagingNode(
                    id=node_id,
                    label=label,
                    properties=props,
                    text=text,
                    extracted_by="rule_based",
                )
            )

        edges: List[StagingEdge] = []
        for edge in etl.edges:
            src = str(edge.get("source") or "")
            tgt = str(edge.get("target") or "")
            rel_type = str(edge.get("type") or "RELATED_TO")
            if not src or not tgt:
                continue
            edges.append(
                StagingEdge(
                    source=src,
                    target=tgt,
                    type=rel_type,
                    properties=dict(edge.get("properties") or {}),
                    extracted_by="rule_based",
                )
            )

        payload = StagingGraphPayload(
            doc_id=doc_id,
            filename=filename,
            category=category,
            extraction_source=etl.extraction_source,
            extracted_text_length=etl.extracted_text_length,
            section_count=etl.section_count,
            extracted_preview=etl.extracted_preview,
            warnings=etl.extraction_warnings,
            nodes=nodes,
            edges=edges,
        )
        return await postprocess_staging_payload(payload, etl.extraction_text, use_llm=True)


class RegulationExtractor(BaseDocumentExtractor):
    async def extract(self, doc_id: str, filename: str, category: str, file_path: str) -> StagingGraphPayload:
        processor = PDFProcessor(file_path)
        json_path = await asyncio.to_thread(processor.process)
        doc = QuyCheDocument(json_path)
        ref_extractor = ReferenceExtractor()

        vb_id = doc.get_vanban_id()
        vb_name = doc.get_vanban_name()
        src_file = doc.metadata.get("ten_file") or filename

        nodes: List[StagingNode] = [
            StagingNode(
                id=vb_id,
                label="VanBan",
                properties={"ten": vb_name, "nguon": src_file},
                text=vb_name,
                extracted_by="rule_based",
            )
        ]
        edges: List[StagingEdge] = []
        dieu_index: Dict[str, str] = {}
        khoan_index: Dict[tuple, str] = {}
        diem_index: Dict[tuple, str] = {}
        text_parts: List[str] = [vb_name]
        section_count = 0

        for chuong in doc.raw.get("quy_dinh_chi_tiet", []):
            section_count += 1
            cid = f"{vb_id}_{chuong['chuong'].replace(' ', '')}"
            nodes.append(
                StagingNode(
                    id=cid,
                    label="Chuong",
                    properties={"ten": chuong["ten"]},
                    text=chuong["ten"],
                    extracted_by="rule_based",
                )
            )
            edges.append(StagingEdge(source=vb_id, target=cid, type="co_chuong", extracted_by="rule_based"))
            text_parts.append(chuong["ten"])

            for dieu in chuong.get("cac_dieu", []):
                section_count += 1
                dso = dieu["id"].replace("Điều", "").strip()
                did = f"{cid}_Dieu{dso}"
                dieu_index[dso] = did
                dieu_text = f"Điều {dso}: {dieu.get('tieu_de', '')} {dieu.get('noi_dung', '')}".strip()
                nodes.append(
                    StagingNode(
                        id=did,
                        label="Dieu",
                        properties={"so": dso, "tieu_de": dieu.get("tieu_de", "")},
                        text=dieu_text,
                        extracted_by="rule_based",
                    )
                )
                edges.append(StagingEdge(source=cid, target=did, type="co_dieu", extracted_by="rule_based"))
                text_parts.append(dieu_text)

                for k in dieu.get("cac_khoan", []):
                    kso = k["so"]
                    kid = f"{did}_Khoan{kso}"
                    khoan_index[(dso, kso)] = kid
                    nodes.append(
                        StagingNode(
                            id=kid,
                            label="Khoan",
                            properties={"so": kso, "noi_dung": k["noi_dung"]},
                            text=k["noi_dung"],
                            extracted_by="rule_based",
                        )
                    )
                    edges.append(StagingEdge(source=did, target=kid, type="co_khoan", extracted_by="rule_based"))
                    text_parts.append(k["noi_dung"])

                    for dm in k.get("cac_diem", []):
                        ky = dm["ky_hieu"]
                        mid = f"{kid}_Diem{ky}"
                        diem_index[(dso, kso, ky)] = mid
                        nodes.append(
                            StagingNode(
                                id=mid,
                                label="Diem",
                                properties={"ky_hieu": ky, "noi_dung": dm["noi_dung"]},
                                text=dm["noi_dung"],
                                extracted_by="rule_based",
                            )
                        )
                        edges.append(StagingEdge(source=kid, target=mid, type="co_diem", extracted_by="rule_based"))
                        text_parts.append(dm["noi_dung"])

        # Add cross-references (tham_chieu)
        def _resolve_refs(source_id: str, text: str) -> None:
            for r in ref_extractor.extract(text or ""):
                tgt = diem_index.get(r) or khoan_index.get((r[0], r[1])) or dieu_index.get(r[0])
                if tgt:
                    edges.append(StagingEdge(source=source_id, target=tgt, type="tham_chieu", extracted_by="rule_based"))

        for chuong in doc.raw.get("quy_dinh_chi_tiet", []):
            for dieu in chuong.get("cac_dieu", []):
                dso = dieu["id"].replace("Điều", "").strip()
                did = dieu_index[dso]
                _resolve_refs(did, f"{dieu.get('tieu_de', '')} {dieu.get('noi_dung', '')}")
                for k in dieu.get("cac_khoan", []):
                    kid = khoan_index[(dso, k["so"])]
                    _resolve_refs(kid, k["noi_dung"])
                    for dm in k.get("cac_diem", []):
                        mid = diem_index[(dso, k["so"], dm["ky_hieu"])]
                        _resolve_refs(mid, dm["noi_dung"])

        full_text = "\n".join(t for t in text_parts if t)
        return StagingGraphPayload(
            doc_id=doc_id,
            filename=filename,
            category=category,
            extraction_source="pdf_processing_fitz",
            extracted_text_length=len(full_text),
            section_count=section_count,
            extracted_preview=full_text[:12000],
            nodes=nodes,
            edges=edges,
        )


class UnstructuredDocExtractor(BaseDocumentExtractor):
    async def extract(self, doc_id: str, filename: str, category: str, file_path: str) -> StagingGraphPayload:
        raw_text = await asyncio.to_thread(_read_pdf_text, file_path)
        return await extract_unstructured_with_llm(doc_id, filename, category, raw_text)


EXTRACTOR_MAP: Dict[str, BaseDocumentExtractor] = {
    "chuyen_nganh_dao_tao": CurriculumExtractor(),
    "quy_che_hoc_vu": RegulationExtractor(),
    "huong_dan_thu_tuc": UnstructuredDocExtractor(),
    "thong_bao_ke_hoach": UnstructuredDocExtractor(),
}
