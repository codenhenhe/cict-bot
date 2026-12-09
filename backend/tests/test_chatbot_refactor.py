import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.main import app
from app.services import cypher_templates, entity_linker, retrieval_service


def test_entity_linker_abbreviations_and_slots():
    assert entity_linker.expand_abbreviations("KHMT") == "Khoa học máy tính"
    assert entity_linker.expand_abbreviations("KTPM") == "Kỹ thuật phần mềm"
    assert entity_linker.normalize_program_type("clc") == "Chất lượng cao"

    def fake_run_read(cypher, params):
        if "HocPhan" in cypher:
            code = params.get("code") or params.get("q")
            return [{"id": code, "code": code, "name": f"Môn {code}"}]
        if "Nganh" in cypher:
            assert params["canonical_id"] == "7480101"
            return [{"id": "7480101", "name": "Tên cũ từ tài liệu"}]
        return []

    with patch.object(entity_linker, "_run_read", side_effect=fake_run_read):
        linked = entity_linker.link_entities(
            {
                "course": "CT174",
                "completed_courses": ["CT101"],
                "major": "KHMT",
                "unit": "Khoa Mạng MT&TT",
                "cohort": "51",
                "program_type": "clc",
            }
        )
        assert linked["course"]["id"] == "CT174"
        assert linked["completed_courses"][0]["id"] == "CT101"
        assert linked["major"]["id"] == "7480101"
        assert linked["major"]["name"] == "Khoa học máy tính"
        assert linked["unit"]["id"] == "CICT_KHOA_MMT_TT"
        assert linked["cohort"] == 51
        assert linked["program_type"] == "Chất lượng cao"


def test_check_eligibility_template():
    linked = {
        "course": {"id": "CT174", "code": "CT174", "name": "Phân tích thiết kế thuật toán"},
        "completed_courses": [{"id": "CT101", "code": "CT101", "name": "Lập trình căn bản A"}],
    }
    fake_rows = [
        {"pre_id": "CT101", "pre_code": "CT101", "pre_name": "Lập trình căn bản A"},
        {"pre_id": "CT177", "pre_code": "CT177", "pre_name": "Cấu trúc dữ liệu"},
    ]
    with patch.object(cypher_templates, "_run_read", return_value=fake_rows):
        res = cypher_templates.execute_fast_path("check_eligibility", linked)
        assert "CHƯA ĐỦ ĐIỀU KIỆN" in res
        assert "CT177" in res


def test_two_tier_retrieval_fast_path_and_fallback():
    with (
        patch.object(retrieval_service, "link_entities", return_value={"course": {"id": "CT101"}}),
        patch.object(retrieval_service, "execute_fast_path", return_value="DỮ LIỆU FAST PATH CT101"),
    ):
        ctx = asyncio.run(
            retrieval_service.retrieve_graph_context(
                "Môn CT101 mấy tín chỉ?",
                intent="course_detail",
                slots={"course": "CT101"},
            )
        )
        assert "DỮ LIỆU FAST PATH CT101" in ctx

    with (
        patch.object(retrieval_service, "link_entities", return_value={}),
        patch.object(retrieval_service, "execute_fast_path", return_value=""),
        patch.object(retrieval_service, "_get_vector_context", AsyncMock(return_value="- [HocPhan] CT101")),
    ):
        ctx_fb = asyncio.run(
            retrieval_service.retrieve_graph_context(
                "Quy định học bổng?",
                intent="other",
                slots={},
            )
        )
        assert "Vector Search + Subgraph 1–2 hop" in ctx_fb


def test_chat_endpoint_two_tier_flow():
    router_json = (
        '{"needs_rag": true, "domain": "ctdt", "intent": "course_detail", '
        '"slots": {"course": "CT101"}, "rewritten_query": "Môn CT101 có bao nhiêu tín chỉ?"}'
    )
    with (
        patch("app.services.chat_service.call_model_3b", AsyncMock(return_value=router_json)),
        patch(
            "app.services.chat_service.retrieve_chat_context",
            AsyncMock(return_value=retrieval_service.RetrievedContext("DỮ LIỆU TỪ HỆ THỐNG: CT101 - 4 tín chỉ")),
        ),
        patch("app.services.chat_service.call_model_7b", AsyncMock(return_value="Môn CT101 có 4 tín chỉ.")),
        patch("app.main.warmup_embedding_model"),
        patch("app.main.ensure_search_indexes"),
    ):
        with TestClient(app) as client:
            import json
            res = client.post("/chat", json={"message": "CT101 mấy tín chỉ?", "history": []})
            assert res.status_code == 200
            decoded = json.loads(res.text.strip().removeprefix("0:"))
            assert "4 tín chỉ" in decoded


def test_unknown_course_code_never_resolves_to_a_prefix_match():
    with patch.object(entity_linker, "_run_read", return_value=[]) as read:
        assert entity_linker.link_course("Môn CT 174") is None
    read.assert_called_once()
    query, params = read.call_args.args
    assert params == {"code": "CT174"}
    assert "STARTS WITH" not in query
    assert "CONTAINS" not in query


def test_entity_linking_reranks_fuzzy_candidates_with_bge():
    candidates = [
        {"id": "CT175", "name": "Cấu trúc máy tính", "code": "CT175"},
        {"id": "CT177", "name": "Cấu trúc dữ liệu", "code": "CT177"},
    ]
    ranked = [
        {**candidates[1], "similarity": 0.95},
        {**candidates[0], "similarity": 0.72},
    ]
    with patch.object(entity_linker, "_run_read", side_effect=[candidates, ranked]) as read:
        result = entity_linker.link_course("Cấu trúc DL", lambda _: [0.2, 0.3])
    assert result["id"] == "CT177"
    assert set(read.call_args.args[1]["ids"]) == {"CT177", "CT175"}
    assert "MATCH (node:HocPhan)" in read.call_args.args[0]


def test_scoped_eligibility_uses_program_specific_prerequisites():
    program = {"nganh": "Kỹ thuật phần mềm", "he": "Đại trà"}
    rows = [
        {**program, "program_id": "K51", "khoa": 51, "code": "CT174", "name": "Môn đích",
         "prerequisites": "CT177", "corequisites": ""},
        {**program, "program_id": "K51", "khoa": 51, "code": "CT177", "name": "Cấu trúc dữ liệu",
         "prerequisites": "CT101", "corequisites": ""},
        {**program, "program_id": "K51", "khoa": 51, "code": "CT101", "name": "Lập trình",
         "prerequisites": "", "corequisites": ""},
        {**program, "program_id": "K50", "khoa": 50, "code": "CT174", "name": "Môn đích",
         "prerequisites": "", "corequisites": ""},
    ]
    linked = {
        "course": {"id": "CT174", "code": "CT174", "name": "Môn đích"},
        "major": {"id": "7480103"},
        "cohorts": [50, 51],
        "program_type": "Đại trà",
        "completed_courses": [{"code": "CT177"}],
    }
    with patch.object(cypher_templates, "_run_read", return_value=rows) as read:
        result = cypher_templates.execute_fast_path("check_eligibility", linked)
    assert "Khóa 51 | Đại trà: CHƯA ĐỦ ĐIỀU KIỆN" in result
    assert "chưa xác nhận đã hoàn thành: CT101" in result
    assert "Khóa 50 | Đại trà: ĐỦ ĐIỀU KIỆN" in result
    query, params = read.call_args.args
    assert "source.noi_dung_tien_quyet" in query
    assert params["cohorts"] == [50, 51]
    assert params["major_ids"] == ["7480103"]
    assert params["ptypes"] == ["Đại trà"]


def test_unresolved_scope_and_empty_templates_trigger_vector_fallback():
    assert cypher_templates.execute_fast_path(
        "program_overview", {"unresolved_filters": True, "cohort": 51},
    ) == ""
    with (
        patch.object(retrieval_service, "link_entities", return_value={"unresolved_filters": True}),
        patch.object(retrieval_service, "_get_vector_context", AsyncMock(return_value="")) as vector,
    ):
        result = asyncio.run(retrieval_service.retrieve_graph_context("Ngành chưa rõ khóa 51", "program_overview"))
    assert result == ""
    vector.assert_awaited_once()


def test_vector_paths_preserve_direction_and_intermediate_node():
    rows = [{
        "txt": "Điều 12",
        "label": "Dieu",
        "paths": [{"nodes": ["Điều 12", "Khoản 1", "Điểm a"], "edges": ["CO_KHOAN", "CO_DIEM"],
                   "outgoing": [True, False]}],
    }]
    with (
        patch.object(retrieval_service, "_embed_query", return_value=[0.2, 0.3]),
        patch.object(retrieval_service, "_execute_query_with_params", return_value=rows) as read,
    ):
        result = asyncio.run(retrieval_service._get_vector_context("Điều 12"))
    assert "Điều 12 -[CO_KHOAN]-> Khoản 1 <-[CO_DIEM]- Điểm a" in result
    assert "[*1..2]" in read.call_args.args[0]


def test_no_context_does_not_call_answer_model():
    from app.services import chat_service

    with (
        patch.object(chat_service, "call_model_3b", AsyncMock(return_value='{"needs_rag": true}')),
        patch.object(chat_service, "retrieve_chat_context", AsyncMock(return_value=retrieval_service.RetrievedContext(""))),
        patch.object(chat_service, "call_model_7b", AsyncMock()) as answer,
    ):
        result = asyncio.run(chat_service.chat_handler("CT101 mấy tín chỉ?", []))
    assert "chưa tìm thấy dữ liệu" in result
    answer.assert_not_called()


def test_chat_returns_counts_without_letting_model_combine_programs():
    from app.services import chat_service

    router = AsyncMock()
    context = AsyncMock(return_value=retrieval_service.RetrievedContext(
        "Khoa học máy tính, khóa 51, hệ Đại trà: 64 học phần.", from_template=True,
    ))
    answer = AsyncMock(return_value="KHMT có tổng cộng 127 học phần.")
    with (
        patch.object(chat_service, "call_model_3b", router),
        patch.object(chat_service, "retrieve_chat_context", context),
        patch.object(chat_service, "call_model_7b", answer),
    ):
        result = asyncio.run(chat_service.chat_handler("Ngành KHMT có bao nhiêu học phần?", []))

    context.assert_awaited_once_with(
        "Ngành KHMT có bao nhiêu học phần?", intent="program_course_count", slots={"major": "nganh khmt"},
    )
    assert "64 học phần" in result
    answer.assert_not_awaited()


def test_course_count_returns_each_program_variant_without_combining_counts():
    rows = [
        {"nganh": "Khoa học máy tính", "khoa": 51, "he": "Đại trà", "ma_ct": "7480101_51_STD", "so_hoc_phan": 64},
        {"nganh": "Khoa học máy tính", "khoa": 50, "he": "Đại trà", "ma_ct": "7480101_50_STD", "so_hoc_phan": 61},
    ]
    with patch.object(cypher_templates, "_run_read", return_value=rows) as read:
        result = cypher_templates.execute_fast_path("program_course_count", {"major": {"id": "7480101"}})

    query, params = read.call_args.args
    assert "count(DISTINCT" in query
    assert params == {"major_ids": ["7480101"], "block_name": None}
    assert "khóa 51, hệ Đại trà (7480101_51_STD): **64 học phần**" in result
    assert "khóa 50, hệ Đại trà (7480101_50_STD): **61 học phần**" in result
    assert "125 học phần" not in result


def test_greeting_filters_icons_and_keeps_vietnamese():
    from app.services import chat_service

    answer = AsyncMock(return_value="👋🏽 Chào bạn! 🙂")
    with patch.object(chat_service, "call_model_7b", answer):
        result = asyncio.run(chat_service.chat_handler("Chào!", []))

    assert result == "Chào bạn!"
    assert "Không dùng emoji" in answer.call_args.args[0]


def test_factual_answer_removes_icons_and_preserves_markdown():
    from app.services import chat_service

    answer = AsyncMock(return_value="📚 KHMT khóa 51\n- 64 học phần ✅\n- 🇻🇳\n- Môn CT101 có 3 tín chỉ.")
    with (
        patch.object(chat_service, "call_model_3b", AsyncMock(return_value='{"needs_rag": true}')),
        patch.object(chat_service, "retrieve_chat_context", AsyncMock(
            return_value=retrieval_service.RetrievedContext("Dữ liệu chương trình"),
        )),
        patch.object(chat_service, "call_model_7b", answer),
    ):
        result = asyncio.run(chat_service.chat_handler("Hỏi về KHMT khóa 51", []))

    assert "Không dùng emoji" in answer.call_args.args[0]
    assert "64 học phần" in result and "- Môn CT101 có 3 tín chỉ." in result
    assert all(icon not in result for icon in ("📚", "✅", "🇻🇳"))


def test_attt_overview_and_unit_followup_use_neo4j_credit_values():
    from app.services import chat_service

    rows = [
        {"nganh": "An toàn thông tin", "khoa": cohort, "he": "Đại trà", "tong_tin_chi": 161}
        for cohort in (51, 50)
    ]
    router = AsyncMock()
    with (
        patch.object(chat_service, "call_model_3b", router),
        patch.object(chat_service, "call_model_7b", AsyncMock(return_value="161 học phần")) as model,
        patch.object(entity_linker, "_run_read", return_value=[{"id": "7480202"}]),
        patch.object(cypher_templates, "_run_read", return_value=rows) as read,
    ):
        question = "tôi muốn hỏi về ngành an toàn thông tin"
        overview = asyncio.run(chat_service.chat_handler(question, []))
        correction = asyncio.run(chat_service.chat_handler("161 học phần hay 161 tín chỉ?", [
            {"role": "user", "content": question},
            {"role": "assistant", "content": "Ngành ATTT có 161 học phần."},
        ]))

    for answer in (overview, correction):
        assert answer.count("**161 tín chỉ**") == 2
        assert "161 học phần" not in answer
        assert "khóa 51" in answer and "khóa 50" in answer
    assert correction.startswith("Tổng số tín chỉ theo chương trình đào tạo")
    assert read.call_count == 2
    router.assert_not_awaited()
    assert all(call.args[1]["major_ids"] == ["7480202"] for call in read.call_args_list)
    model.assert_not_awaited()


def test_credit_followup_does_not_relabel_a_vector_excerpt():
    from app.services import chat_service

    with (
        patch.object(chat_service, "call_model_3b", AsyncMock(return_value='{"intent": "other"}')),
        patch.object(chat_service, "retrieve_chat_context", AsyncMock(
            return_value=retrieval_service.RetrievedContext("Một đoạn tham khảo đề cập 161 học phần."),
        )),
        patch.object(chat_service, "call_model_7b", AsyncMock()) as model,
    ):
        result = asyncio.run(chat_service.chat_handler("161 tín chỉ hay là 161 học phần?", []))

    assert "chưa có đủ dữ liệu" in result
    model.assert_not_awaited()


def test_answer_spacing_keeps_paragraphs_lists_and_explicit_line_breaks():
    from app.services.chat_service import _clean_answer

    assert _clean_answer(
        "Thông tin đào tạo\r\n\r\n\r\n  \r\n- Khóa 51: **161 tín chỉ**\r\n"
        "- Khóa 50: **161 tín chỉ**\r\n\r\nĐoạn tiếp theo.  \r\nDòng tiếp theo."
    ) == (
        "Thông tin đào tạo\n\n- Khóa 51: **161 tín chỉ**\n- Khóa 50: **161 tín chỉ**"
        "\n\nĐoạn tiếp theo.  \nDòng tiếp theo."
    )
