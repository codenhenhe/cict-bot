import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.security import create_access_token
from app.db.metadata import MetadataStore
from app.main import app
from app.schemas.ingestion import PROGRAM_LLM_FALLBACK_NOTICE, StagingEdge, StagingGraphPayload, StagingNode
from app.services.ingestion.extractors import CurriculumExtractor
from app.services.ingestion.llm_postprocessor import Courses, blocking_validation_errors, extract_unstructured_with_llm, postprocess_staging_payload
from app.services.ingestion.table_parser import extract_curriculum_dataframe
from app.scripts.XuLyChuongTrinhDaoTao import CurriculumETL
from app.services.storage_service import StorageService


def test_storage_and_metadata_roundtrip(tmp_path: Path):
    storage = StorageService(tmp_path / "storage")
    store = MetadataStore(tmp_path / "storage" / "metadata.db")
    asyncio.run(store.initialize())

    content = b"%PDF-1.4 fake pdf content"
    sha = storage.compute_sha256(content)
    raw_path = storage.save_raw_pdf("ChuyenNganh_DaoTao", sha, content)
    assert raw_path.exists()
    assert raw_path.name == f"{sha}.pdf"

    asyncio.run(
        store.upsert_document(
            doc_id="doc1",
            filename="test.pdf",
            category="chuyen_nganh_dao_tao",
            sha256=sha,
            file_size=len(content),
            raw_path=str(raw_path),
            status="queued",
            active_job_id="job1",
        )
    )
    asyncio.run(
        store.create_job(
            job_id="job1",
            doc_id="doc1",
            filename="test.pdf",
            category="chuyen_nganh_dao_tao",
            status="queued",
            auto_commit=False,
            uploaded_by="admin",
        )
    )

    payload = StagingGraphPayload(
        doc_id="doc1",
        filename="test.pdf",
        category="chuyen_nganh_dao_tao",
        nodes=[StagingNode(id="CT101", label="HocPhan", text="CT101 Lập trình căn bản A")],
        edges=[StagingEdge(source="P1", target="CT101", type="GOM")],
    )
    staging_path = storage.save_staging("job1", payload)
    loaded = storage.load_staging("job1")
    assert loaded.doc_id == "doc1"
    assert len(loaded.nodes) == 1
    assert staging_path.exists()

    doc = asyncio.run(store.get_document_by_hash(sha, "chuyen_nganh_dao_tao"))
    assert doc is not None
    assert doc["doc_id"] == "doc1"

    jobs = asyncio.run(store.list_jobs())
    assert len(jobs) == 1
    assert jobs[0]["auto_commit"] is False


def test_table_parser_on_sample_pdf():
    sample_pdf = BACKEND_ROOT.parent / "data" / "2024_MT_KHMT.pdf"
    if not sample_pdf.exists():
        pytest.skip("Sample PDF data/2024_MT_KHMT.pdf not found")

    df = extract_curriculum_dataframe(str(sample_pdf))
    assert df is not None
    assert len(df) > 10
    assert any("mã" in str(col).lower() or "học phần" in str(col).lower() for col in df.columns)


def test_table_parser_recovers_pdf_course_codes_with_spaced_letters():
    pdf = BACKEND_ROOT.parent / "data/pdf/ChuyenNganh_DaoTao/pdf/k50/MT_65_7320104_TruyenThongDaPhuongTien.pdf"
    frame = extract_curriculum_dataframe(str(pdf))
    codes = set(frame["Mã học phần"]) - {""}
    assert {"XH032", "FL001", "CT200"} <= codes
    assert len(codes) == 87
    assert frame.attrs["warnings"] == []


def test_document_dashboard_lists_active_pdf_once_and_filters(tmp_path: Path):
    async def run():
        store = MetadataStore(tmp_path / "metadata.db")
        await store.initialize()
        for doc_id, filename, status in (
            ("a", "Đào tạo K50.pdf", "pending_review"),
            ("b", "Quy chế.pdf", "queued"),
            ("c", "Tài liệu cũ.pdf", "deleted"),
        ):
            await store.upsert_document(
                doc_id, filename, "chuyen_nganh_dao_tao", doc_id, 10, "private.pdf",
                status, f"{doc_id}-active",
            )
            await store.create_job(
                f"{doc_id}-active", doc_id, filename, "chuyen_nganh_dao_tao",
                "extracting" if doc_id == "b" else status, False, "test",
            )
        await store.create_job(
            "a-old", "a", "Tên cũ.pdf", "chuyen_nganh_dao_tao", "committed", False, "test",
        )
        await store.update_job("a-active", staging_path="private.json", result={"warnings": ["Rà soát ngành"]})

        result = await store.list_documents(20, 0, "", "all")
        assert result["summary"] == {"all": 2, "processing": 1, "pending_review": 1, "committed": 0, "failed": 0}
        assert {row["job_id"] for row in result["documents"]} == {"a-active", "b-active"}
        found = await store.list_documents(20, 0, "ĐÀO", "pending_review")
        assert found["total"] == 1
        assert found["documents"][0]["warning_count"] == 1
        assert found["documents"][0]["has_staging"]
        assert "raw_path" not in found["documents"][0]
        processing = await store.list_documents(20, 0, "", "processing")
        assert processing["documents"][0]["status"] == "extracting"
        paged = await store.list_documents(1, 1, "", "all")
        assert len(paged["documents"]) == 1 and paged["total"] == 2

        await store.update_job("a-active", result={"warnings": [PROGRAM_LLM_FALLBACK_NOTICE, "Rà soát ngành"]})
        waiting = await store.list_documents(20, 0, "ĐÀO", "pending_review")
        assert waiting["documents"][0]["warning_count"] == 2
        assert waiting["documents"][0]["review_note_count"] == 0

        await store.update_job("a-active", status="committed")
        await store.update_document_status("a", "committed", "a-active")
        approved = await store.list_documents(20, 0, "ĐÀO", "committed")
        assert approved["documents"][0]["warning_count"] == 1
        assert approved["documents"][0]["review_note_count"] == 1
        assert (await store.get_job("a-active"))["result"]["warnings"][0] == PROGRAM_LLM_FALLBACK_NOTICE

    asyncio.run(run())


@pytest.mark.parametrize(
    ("folder", "filename", "program_id", "course_count", "course_pages"),
    [
        ("k50", "MT_73_7480101_KhoaHocMayTinh.pdf", "7480101_50_STD", 89, {10, 11}),
        ("k50", "MT_64_7480202_AnToanThongTin.pdf", "7480202_50_STD", 90, {10, 11}),
        ("k51", "K51_CTDT_NGANH_AN_TOAN_THONG_TIN.pdf", "7480202_51_STD", 90, {4, 5, 6}),
    ],
)
def test_curriculum_pipeline_preserves_courses_from_pdf(folder, filename, program_id, course_count, course_pages):
    pdf = BACKEND_ROOT.parent / "data/pdf/ChuyenNganh_DaoTao/pdf" / folder / filename
    assert pdf.is_file()
    with patch("app.services.ingestion.llm_postprocessor.call_ingestion_model", AsyncMock()) as model:
        staged = asyncio.run(CurriculumExtractor().extract("doc", filename, "chuyen_nganh_dao_tao", str(pdf)))

    courses = {node.id: node for node in staged.nodes if node.label == "HocPhan"}
    program = next(node for node in staged.nodes if node.label == "ChuongTrinhDaoTao")
    assert (program.id, program.properties["tong_tin_chi"]) == (program_id, 161)
    assert len(courses) == course_count
    assert {node.properties["trang_nguon"] for node in courses.values()} == course_pages
    assert {"QP010E", "CT233"} <= courses.keys()
    assert courses["XH024"].properties["so_tin_chi"] == "3"
    assert any(node.properties.get("noi_dung_yeu_cau") == "10 AV hoặc PV" for node in staged.nodes)
    assert ("CT182", "YEU_CAU_TIEN_QUYET", "CT176") in {(edge.source, edge.type, edge.target) for edge in staged.edges}
    if folder == "k51":
        faculty = next(node for node in staged.nodes if node.id == "CICT_KHOA_MMT_TT")
        assert faculty.properties["ten_nguon"] == "Khoa Mạng máy tính và TT"
        assert faculty.properties["ten_khoa"] == "Khoa Mạng máy tính và Truyền thông"
        assert (program_id, "QUAN_LY_BOI", faculty.id) in {(edge.source, edge.type, edge.target) for edge in staged.edges}
        assert (faculty.id, "THUOC_VE", "CICT") in {(edge.source, edge.type, edge.target) for edge in staged.edges}
        assert "mo_ta" not in courses["QP010E"].properties
    if filename.startswith("MT_64"):
        course = courses["QP010E"]
        assert course.properties["so_tiet_ly_thuyet"] == "30"
        assert course.properties["so_tiet_thuc_hanh"] == ""
        assert course.properties["trang_mo_ta"] == 15
        assert "quốc phòng" in course.properties["mo_ta"]
        assert "Trung tâm" in course.properties["don_vi_giang_day"]
    model.assert_not_awaited()


def test_catalog_preserves_program_variant_and_historical_unit():
    current = CurriculumETL("unused.pdf", init_embedder=False)
    current._parse_general_information(
        "Ngành: Kỹ thuật Phần mềm – Chương trình chất lượng cao\n"
        "(Software Engineering – High Quality Program) Mã ngành: 7480103C\n"
        "Đơn vị quản lý: Khoa Công nghệ phần mềm, Trường Công nghệ Thông Tin & Truyền Thông",
        "Áp dụng cho khóa 51.",
    )
    major = next(node for node in current.nodes if node.metadata["type"] == "Nganh")
    assert major.id_ == "7480103"
    assert current.program_id == "7480103_51_CLC"
    assert major.metadata["ten_nganh_en"] == "Software Engineering"
    assert "High Quality Program" in major.metadata["ten_nguon"]

    historical = CurriculumETL("unused.pdf", init_embedder=False)
    historical._parse_general_information(
        "Ngành: Mạng máy tính và Truyền thông dữ liệu\nMã ngành: 7480102\n"
        "Đơn vị quản lý: Bộ môn Mạng máy tính và TT",
        "Áp dụng cho khóa 46.",
    )
    manager = next(node for node in historical.nodes if node.metadata["type"] == "BoMon")
    assert manager.id_ == "CICT_BOMON_MMT_TT"
    assert manager.metadata["hieu_luc_den"] == "2022-09-29"
    assert not any(node.id_ == "CICT_KHOA_MMT_TT" for node in historical.nodes)


def test_unknown_academic_entities_block_commit():
    payload = StagingGraphPayload(
        doc_id="doc", filename="sample.pdf", category="chuyen_nganh_dao_tao",
        nodes=[
            StagingNode(id="test-program", label="ChuongTrinhDaoTao", text="CTĐT"),
            StagingNode(id="CT101", label="HocPhan", text="Lập trình"),
            StagingNode(id="7999999", label="Nganh", text="Ngành chưa khớp"),
            StagingNode(id="unknown-unit", label="DonViChuaDoiChieu", properties={"ten_nguon": "Khoa Chưa có"}),
        ],
    )
    errors = blocking_validation_errors(payload)
    assert len(errors) == 2
    assert any("Ngành chưa khớp" in error for error in errors)
    assert any("Khoa Chưa có" in error for error in errors)


def test_manual_course_addition_resolves_only_the_selected_source_warning():
    from app.schemas.ingestion import IngestionReviewPatch
    from app.services.ingestion.curriculum_review import apply_review_patch
    from app.services.ingestion.llm_postprocessor import refresh_review_warnings

    repaired = "Trang 10, dòng 10: không đọc được mã học phần của Anh văn tăng cường 2 (*)."
    open_warning = "Trang 10, dòng 11: không đọc được mã học phần của Anh văn tăng cường 3 (*)."
    payload = StagingGraphPayload(
        doc_id="doc", filename="sample.pdf", category="chuyen_nganh_dao_tao",
        nodes=[
            StagingNode(id="test-program", label="ChuongTrinhDaoTao", text="CTĐT",
                        properties={"khoa": 50, "tong_tin_chi": 161, "thoi_gian_dao_tao": 4.5}),
            StagingNode(id="7320104", label="Nganh", text="Truyền thông đa phương tiện"),
            StagingNode(id="group", label="KhoiKienThuc"),
        ],
        warnings=[repaired, open_warning],
    )
    review = IngestionReviewPatch.model_validate({
        "new_courses": [{"ma_hp": "xh 032", "ten_hp": "Anh văn tăng cường 2",
                         "so_tin_chi": "3", "group_id": "group", "warning": repaired}],
        "courses": {"XH032": {"noi_dung_song_hanh": "XH031"}},
    })
    previous = payload.warnings.copy()
    apply_review_patch(payload, review)
    refresh_review_warnings(payload, previous)
    assert payload.warnings == [open_warning]
    assert payload.resolved_warnings == [repaired]
    course = payload.nodes[-1]
    assert course.id == "XH032" and course.properties["trang_nguon"] == 10
    assert course.properties["dong_nguon"] == 10
    assert {(edge.source, edge.target, edge.type) for edge in payload.edges} == {
        ("group", "XH032", "GOM_HOC_PHAN"), ("XH032", "XH031", "CO_THE_SONG_HANH"),
    }
    with pytest.raises(ValueError, match="đã có"):
        apply_review_patch(payload, review)
    assert payload.resolved_warnings == [repaired]


def test_review_form_rekeys_catalog_and_preserves_course_source_fields():
    from app.schemas.ingestion import IngestionReviewPatch
    from app.services.ingestion.curriculum_review import apply_review_patch

    old_program = "NGANH_CHUA_DOI_CHIEU_50_STD"
    payload = StagingGraphPayload(
        doc_id="doc", filename="sample.pdf", category="chuyen_nganh_dao_tao",
        nodes=[
            StagingNode(id=old_program, label="ChuongTrinhDaoTao", properties={"khoa": 50, "loai_hinh": "Đại trà"}),
            StagingNode(id="NGANH_CHUA_DOI_CHIEU", label="Nganh", properties={"ten_nguon": "ATTT"}),
            StagingNode(id=old_program + "_COSO", label="KhoiKienThuc"),
            StagingNode(id=old_program + "_DON_VI_0", label="DonViChuaDoiChieu", properties={"ten_nguon": "Khoa MMT"}),
            StagingNode(id="CT101", label="HocPhan", properties={"ten_hp": "Lập trình", "trang_nguon": 10, "trang_mo_ta": 21}),
        ],
        edges=[
            StagingEdge(source=old_program, target="NGANH_CHUA_DOI_CHIEU", type="THUOC_VE"),
            StagingEdge(source=old_program, target=old_program + "_COSO", type="CO_KHOI_KIEN_THUC"),
            StagingEdge(source=old_program, target=old_program + "_DON_VI_0", type="QUAN_LY_BOI"),
            StagingEdge(source=old_program + "_COSO", target="CT101", type="GOM_HOC_PHAN"),
        ],
    )
    review = IngestionReviewPatch.model_validate({
        "program": {"major_id": "An toàn thông tin", "unit_id": "CICT_KHOA_MMT_TT", "khoa": 51},
        "courses": {"CT101": {"mo_ta": "Mô tả đã đối chiếu", "noi_dung_tien_quyet": "CT099"}},
    })
    apply_review_patch(payload, review)
    nodes = {node.id: node for node in payload.nodes}
    program_id = "7480202_51_STD"
    assert nodes[program_id].properties["ma_chuong_trinh"] == program_id
    assert nodes["7480202"].properties["ten_nguon"] == "ATTT"
    assert nodes["7480202"].properties["ten_nganh_vi"] == "An toàn thông tin"
    assert nodes["CICT_KHOA_MMT_TT"].properties["ten_nguon"] == "Khoa MMT"
    assert nodes["CT101"].properties["trang_mo_ta"] == 21
    assert nodes["CT101"].text.endswith("Mô tả: Mô tả đã đối chiếu")
    edges = {(edge.source, edge.target, edge.type) for edge in payload.edges}
    assert (program_id + "_COSO", "CT101", "GOM_HOC_PHAN") in edges
    assert (program_id, "CICT_KHOA_MMT_TT", "QUAN_LY_BOI") in edges
    assert ("CT101", "CT099", "YEU_CAU_TIEN_QUYET") in edges
    assert not any(old_program in source + target for source, target, _ in edges)


def test_llm_course_fallback_uses_structured_response_and_checks_source():
    payload = StagingGraphPayload(doc_id="doc", filename="sample.pdf", category="chuyen_nganh_dao_tao")
    response = Courses.model_validate({
        "hoc_phan": [
            {"ma_hp": "CT101", "ten_hp": "Lập trình căn bản", "so_tin_chi": "4"},
            {"ma_hp": "CT999", "ten_hp": "Không có trong văn bản", "so_tin_chi": "3"},
        ],
    })
    with patch("app.services.ingestion.llm_postprocessor.call_ingestion_model", AsyncMock(return_value=response)) as model:
        staged = asyncio.run(postprocess_staging_payload(
            payload, "## 2. Khung chương trình\nCT101 Lập trình căn bản | 4\n## 3. Kế hoạch dạy học\nCT999 Không có trong văn bản"
        ))
    assert [(node.id, node.extracted_by) for node in staged.nodes] == [("CT101", "llm_fallback")]
    assert model.await_args.args[1] is Courses
    assert "CT999" not in model.await_args.args[0]
    assert any("LLM đã bổ sung học phần" in warning for warning in staged.warnings)


def test_unstructured_ingestion_uses_ollama_schema_and_preserves_late_text():
    text = "A" * 73000 + " nội dung cuối tài liệu"
    with patch("app.services.llm_service.call_model", AsyncMock(return_value='{"tieu_de":"Thông báo","tom_tat":"Nội dung"}')) as model:
        payload = asyncio.run(extract_unstructured_with_llm("doc", "sample.pdf", "thong_bao_ke_hoach", text))
    assert payload.nodes[0].extracted_by == "llm_fallback"
    assert payload.nodes[-1].text.endswith("nội dung cuối tài liệu")
    assert payload.section_count == len(payload.nodes) - 1
    assert model.await_args.kwargs["temperature"] == 0.0
    assert set(model.await_args.kwargs["response_schema"]["required"]) == {"tieu_de", "tom_tat"}


@pytest.mark.parametrize("incomplete", [False, True])
def test_two_phase_upload_review_commit(tmp_path: Path, incomplete: bool):
    from app.api import graph as graph_api

    test_storage = StorageService(tmp_path / "storage")
    test_store = MetadataStore(tmp_path / "storage" / "metadata.db")

    sample_payload = StagingGraphPayload(
        doc_id="placeholder",
        filename="sample.pdf",
        category="huong_dan_thu_tuc",
        extraction_source="pymupdf_llm_hybrid",
        extracted_text_length=100,
        section_count=1,
        extracted_preview="Hướng dẫn đăng ký học phần",
        warnings=[PROGRAM_LLM_FALLBACK_NOTICE],
        nodes=[
            StagingNode(
                id="doc_ROOT",
                label="HuongDanThuTuc",
                properties={"ten_tai_lieu": "sample.pdf"},
                text="Hướng dẫn đăng ký học phần",
            )
        ],
        edges=[],
    )

    class FakeExtractor:
        async def extract(self, doc_id, filename, category, file_path):
            return sample_payload.model_copy(update={
                "doc_id": doc_id, "filename": filename, "category": category,
                "nodes": [] if incomplete else sample_payload.nodes,
            })

    category = "chuyen_nganh_dao_tao" if incomplete else "huong_dan_thu_tuc"

    mock_writer = AsyncMock()
    mock_writer.ensure_schema = AsyncMock()
    mock_writer.commit_document_graph = AsyncMock(return_value={"nodes": 1, "edges": 0})
    mock_writer.close = AsyncMock()

    token = create_access_token({"sub": "admin", "role": "admin"})
    headers = {"Authorization": f"Bearer {token}"}

    with (
        patch.object(graph_api, "storage_service", test_storage),
        patch.object(graph_api, "metadata_store", test_store),
        patch.dict(graph_api.EXTRACTOR_MAP, {category: FakeExtractor()}),
        patch.object(graph_api, "_compute_node_embeddings", AsyncMock(return_value={"doc_ROOT": [0.1] * 1024})),
        patch.object(graph_api, "Neo4jWriter", return_value=mock_writer),
        patch("app.main.warmup_embedding_model"),
        patch("app.main.ensure_search_indexes"),
    ):
        with TestClient(app) as client:
            res = client.post(
                "/graph/upload",
                headers=headers,
                files={"file": ("sample.pdf", b"%PDF-1.4 test", "application/pdf")},
                data={"category": category, "auto_commit": str(incomplete).lower()},
            )
            assert res.status_code == 200
            job_id = res.json()["job_id"]
            doc_id = res.json()["doc_id"]

            # Wait briefly for async worker to finish Phase 1 (extract -> pending_review)
            import time
            for _ in range(30):
                job_res = client.get(f"/graph/jobs/{job_id}", headers=headers)
                if job_res.json()["status"] == "pending_review":
                    break
                time.sleep(0.05)

            assert job_res.json()["status"] == "pending_review"
            assert client.get("/graph/documents").status_code == 401
            documents = client.get("/graph/documents?status=pending_review", headers=headers).json()
            assert documents["summary"]["pending_review"] == 1
            assert documents["documents"][0]["job_id"] == job_id

            # Check staging endpoint
            stg_res = client.get(f"/graph/jobs/{job_id}/staging", headers=headers)
            assert stg_res.status_code == 200
            stg_data = stg_res.json()
            assert stg_data["doc_id"] == doc_id
            assert client.get(f"/graph/jobs/{job_id}/pdf").status_code == 401
            raw = client.get(f"/graph/jobs/{job_id}/pdf", headers=headers)
            assert raw.headers["content-type"] == "application/pdf"
            assert raw.content == b"%PDF-1.4 test"

            if incomplete:
                cmt_res = client.post(f"/graph/jobs/{job_id}/commit", headers=headers)
                assert cmt_res.status_code == 422
                mock_writer.commit_document_graph.assert_not_awaited()
                replacement = client.post(
                    "/graph/upload", headers=headers,
                    files={"file": ("sample.pdf", b"%PDF-1.4 test", "application/pdf")},
                    data={"category": category, "force_reingest": "true"},
                ).json()
                assert replacement["doc_id"] == doc_id
                assert replacement["job_id"] != job_id
                assert client.get(f"/graph/jobs/{job_id}", headers=headers).json()["status"] == "superseded"
                return

            catalog = client.get("/graph/review-catalog", headers=headers).json()
            assert any(major["id"] == "7480202" for major in catalog["majors"])
            stg_data["nodes"][0]["text"] = "Nội dung đã được kiểm duyệt"
            response = client.patch(
                f"/graph/jobs/{job_id}/review", headers=headers,
                json={"texts": {stg_data["nodes"][0]["id"]: stg_data["nodes"][0]["text"]}},
            )
            assert response.status_code == 200
            assert response.json()["payload"]["nodes"][0]["text"] == stg_data["nodes"][0]["text"]
            saved = client.put(f"/graph/jobs/{job_id}/staging", headers=headers, json=stg_data)
            assert saved.status_code == 200
            assert client.get(f"/graph/jobs/{job_id}/staging", headers=headers).json()["nodes"][0]["text"] == stg_data["nodes"][0]["text"]

            # Commit Phase 2
            cmt_res = client.post(f"/graph/jobs/{job_id}/commit", headers=headers)
            assert cmt_res.status_code == 200
            assert cmt_res.json()["nodes"] == 1
            assert cmt_res.json()["warnings"] == []
            assert cmt_res.json()["review_notes"] == [PROGRAM_LLM_FALLBACK_NOTICE]

            # Verify final job status
            final_job = client.get(f"/graph/jobs/{job_id}", headers=headers).json()
            assert final_job["status"] == "committed"
            assert final_job["result"]["warnings"] == []
            assert final_job["result"]["review_notes"] == [PROGRAM_LLM_FALLBACK_NOTICE]
            reviewed = client.get(f"/graph/jobs/{job_id}/staging", headers=headers).json()
            assert reviewed["warnings"] == []
            assert reviewed["review_notes"] == [PROGRAM_LLM_FALLBACK_NOTICE]
            assert client.put(f"/graph/jobs/{job_id}/staging", headers=headers, json=stg_data).status_code == 409
