import logging
from typing import Any, Dict, List

import regex
from pydantic import BaseModel

from app.services.academic_catalog import major_by_code, major_by_name, normalize_name
from app.services.cypher_templates import TEMPLATE_HANDLERS
from app.services.llm_service import _extract_json_object, call_model_3b, call_model_7b
from app.services.retrieval_service import retrieve_chat_context

logger = logging.getLogger("app.chat")

ANSWER_STYLE = (
    "Trả lời bằng tiếng Việt tự nhiên, thân thiện và đi thẳng vào câu hỏi. "
    "Xưng mình, gọi người dùng là bạn khi cần. Dùng đoạn ngắn hoặc danh sách Markdown đơn giản, "
    "mỗi mục một dòng. Chừa tối đa một dòng trống giữa các đoạn. "
    "Không dùng emoji, biểu tượng trang trí hoặc lời chào lặp lại."
)
UNIT_CHOICE = regex.compile(
    r"\b(?:học phần|môn học|tín chỉ)\s+"
    r"(?:hay|hoặc)(?:\s+là)?\s+(?:\d+(?:[.,]\d+)?\s+)?"
    r"(?:học phần|môn học|tín chỉ)\b(?=\s*[?!.]*\s*$)",
    regex.IGNORECASE,
)
PROGRAM_DATA_INTENTS = {
    "program_overview": "Mình chưa tìm thấy thông tin tổng quan đúng chương trình bạn hỏi.",
    "program_credits": "Mình chưa có đủ dữ liệu để xác nhận tổng số tín chỉ của chương trình bạn hỏi.",
    "program_course_count": "Mình chưa có đủ dữ liệu để xác nhận số học phần của chương trình bạn hỏi.",
}
PROGRAM_INTRO = regex.compile(r"(?:(?:toi|minh|em) )?(?:muon hoi ve|muon tim hieu ve|cho (?:toi|minh|em) hoi ve) (.+)")
PROGRAM_TOTAL = regex.compile(r"(.+?) (?:co |gom )?bao nhieu (hoc phan|mon hoc|mon|tin chi)")
DECORATIVE_ICONS = regex.compile(
    r"[#*0-9][\uFE0F]?\u20E3"
    r"|\p{Regional_Indicator}"
    r"|(?:\p{Extended_Pictographic}|[✓✔✗✘])[\uFE0E\uFE0F]?\p{Emoji_Modifier}?"
    r"(?:\u200D\p{Extended_Pictographic}[\uFE0E\uFE0F]?\p{Emoji_Modifier}?)*"
    r"[\U000E0020-\U000E007F]*"
)


class RouterSlots(BaseModel):
    course: str | None
    completed_courses: list[str]
    major: str | None
    unit: str | None
    knowledge_block: str | None
    cohort: int | None
    cohorts: list[int]
    program_type: str | None
    program_types: list[str]


class RouterResult(BaseModel):
    needs_rag: bool
    domain: str
    intent: str
    slots: RouterSlots
    rewritten_query: str


def _truncate_text(text: str, limit: int = 1200) -> str:
    """Cắt bớt text dài để tránh tràn log hoặc context."""
    value = (text or "").strip()
    if len(value) <= limit:
        return value
    return value[:limit] + "...<truncated>"

def _sanitize_history(history: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Làm sạch và giữ lại 8 tin nhắn gần nhất để duy trì ngữ cảnh."""
    cleaned = []
    for msg in (history or [])[-8:]:
        role = str(msg.get("role", "user")).strip().lower()
        content = str(msg.get("content", "")).strip()
        if role not in ["user", "assistant"]:
            role = "user"
        if content:
            cleaned.append({"role": role, "content": content})
    return cleaned


def _route_known_program(question: str) -> dict[str, Any] | None:
    normalized = normalize_name(question)
    total = PROGRAM_TOTAL.fullmatch(normalized)
    intro = PROGRAM_INTRO.fullmatch(normalized)
    major_name = total[1] if total else intro[1] if intro else normalized
    major = major_by_name(major_name) or major_by_code(major_name.removeprefix("nganh "))
    if not major:
        return None
    intent = "program_overview"
    if total:
        intent = "program_credits" if total[2] == "tin chi" else "program_course_count"
    # Giữ mã và hậu tố hệ để entity linker nhận ra các phiên bản chất lượng cao.
    return {
        "rewritten_query": question, "needs_rag": True, "domain": "ctdt",
        "intent": intent, "slots": {"major": major_name},
    }


async def analyze_and_route(question: str, history: List[Dict[str, str]]) -> Dict[str, Any]:
    """
    Bộ phân tích tổng hợp (Router + Intent Classification + Slot Extraction):
    1. Viết lại câu hỏi (chuẩn hóa viết tắt CTU, kế thừa thực thể từ lịch sử).
    2. Phân loại domain (ctdt/quy_che) và intent để chạy Fast Path Cypher Template.
    3. Trích xuất slots (course, completed_courses, major, cohort, program_type).
    """
    if len(question.strip()) < 3 or question.strip().lower() in ["có", "đúng", "ok", "không"]:
        return {"rewritten_query": question, "needs_rag": False, "intent": "other", "slots": {}}
    if route := _route_known_program(question):
        return route
    unit_choice = UNIT_CHOICE.search(question) if "tín chỉ" in question.casefold() else None
    if unit_choice and regex.fullmatch(r"(?:\d+(?:[.,]\d+)?\s+)?", question[:unit_choice.start()]):
        previous_question = next((message["content"] for message in reversed(history) if message["role"] == "user"), "")
        if previous := _route_known_program(previous_question):
            return {**previous, "rewritten_query": question, "intent": "program_credits"}

    history_text = "\n".join([f"{m['role']}: {m['content']}" for m in history[-4:]])

    prompt = f"""Bạn là chuyên gia phân tích truy vấn cho Chatbot Đại học Cần Thơ (CTU).
Hãy phân tích câu hỏi và trả về DUY NHẤT một JSON hợp lệ (không giải thích thêm).

### BẢNG CHUẨN HÓA VIẾT TẮT:
- KHMT -> Khoa học máy tính | KTPM -> Kỹ thuật phần mềm | CNTT -> Công nghệ thông tin
- HTTT -> Hệ thống thông tin | MMT & TTDL -> Mạng máy tính và Truyền thông dữ liệu
- ATTT -> An toàn thông tin | TTNT -> Trí tuệ nhân tạo | KHDL -> Khoa học dữ liệu
- CLC -> Chất lượng cao | TC -> Tín chỉ | HP -> Học phần | CTĐT -> Chương trình đào tạo

### DANH SÁCH INTENT:
- "program_overview": Hỏi thông tin chung CTĐT (thời gian đào tạo, văn bằng, hình thức, khoa quản lý). Ví dụ "Tôi muốn hỏi về ngành An toàn thông tin" → major="An toàn thông tin".
- "program_credits": Hỏi tổng tín chỉ của toàn CTĐT hoặc xác minh đơn vị tổng vừa nêu. Ví dụ "161 học phần hay 161 tín chỉ?" → kế thừa ngành, khóa và hệ được người dùng hỏi trước đó.
- "program_course_count": Hỏi có bao nhiêu học phần/môn trong CTĐT hoặc một khối kiến thức. Ví dụ "Ngành KHMT có bao nhiêu học phần?" → major="KHMT", cohort=null, program_type=null.
- "course_detail": Hỏi thông tin 1 học phần (số tín chỉ, số tiết LT/TH, bắt buộc/tự chọn).
- "course_prerequisite": Hỏi học phần tiên quyết hoặc học phần song hành của 1 môn.
- "check_eligibility": Hỏi đã học môn A, B thì có được đăng ký môn C hay học cùng lúc được không.
- "program_outcomes": Hỏi chuẩn đầu ra (PLO), mục tiêu đào tạo, vị trí việc làm, khả năng học tập sau tốt nghiệp.
- "graduation_req": Hỏi điều kiện tốt nghiệp, tín chỉ tối thiểu làm luận văn / thực tập.
- "knowledge_block_courses": Hỏi danh sách học phần hoặc tín chỉ của một khối kiến thức.
- "list_programs": Liệt kê các ngành / chương trình đào tạo theo khóa hoặc hệ.
- "other": Các câu hỏi quy chế chung hoặc ngoài các mẫu trên.

Chỉ điền thực thể được hỏi hoặc được kế thừa rõ ràng từ lịch sử. Dùng null hoặc mảng rỗng khi thiếu.
Khi người dùng yêu cầu xác minh đơn vị, lấy tên ngành và phạm vi từ câu hỏi của người dùng. Không dùng số liệu hoặc đơn vị do trợ lý đã nêu làm dữ kiện.
Nếu so sánh nhiều khóa hoặc hệ, điền cohorts hoặc program_types và để slot đơn tương ứng là null.
Nếu so sánh nhiều ngành hoặc học phần, dùng intent "other" và giữ đủ thực thể trong câu viết lại.
completed_courses chỉ gồm học phần đã hoàn thành. Giữ nguyên mã người dùng cung cấp.
Với điều kiện tốt nghiệp theo quy chế chung, dùng intent "other" và domain "quy_che".

Lịch sử hội thoại gần đây:
{history_text if history_text else "Không có"}

Câu hỏi hiện tại: "{question}"

OUTPUT JSON:
{{
  "needs_rag": true hoặc false,
  "domain": "ctdt" hoặc "quy_che",
  "intent": "<một trong các intent trên>",
  "slots": {{
    "course": "<mã hoặc tên môn học mục tiêu, hoặc null>",
    "completed_courses": ["<mã hoặc tên môn đã học nếu có>"],
    "major": "<mã ngành, tên ngành hoặc viết tắt của ngành nếu có, hoặc null>",
    "unit": "<tên khoa, bộ môn hoặc trường nếu được hỏi, hoặc null>",
    "knowledge_block": "<tên khối kiến thức hoặc null>",
    "cohort": <số nguyên khóa học (VD: 50, 51) hoặc null>,
    "cohorts": [],
    "program_type": "<Đại trà hoặc Chất lượng cao hoặc null>",
    "program_types": []
  }},
  "rewritten_query": "<câu hỏi đã chuẩn hóa tiếng Việt đầy đủ>"
}}"""
    try:
        response = await call_model_3b(prompt, temperature=0.1, response_schema=RouterResult.model_json_schema())
        parsed = _extract_json_object(response)
        rewritten = parsed.get("rewritten_query")
        needs_rag = parsed.get("needs_rag", parsed.get("need_query"))
        intent = parsed.get("intent")
        if intent == "check_prerequisite":
            intent = "check_eligibility"
        if not isinstance(intent, str) or intent not in TEMPLATE_HANDLERS:
            intent = "other"
        slots = parsed.get("slots")
        if unit_choice:
            intent = "program_credits"
            rewritten = question
        if intent in PROGRAM_DATA_INTENTS:
            needs_rag = True
        return {
            "rewritten_query": rewritten.strip() if isinstance(rewritten, str) and rewritten.strip() else question,
            "needs_rag": needs_rag if isinstance(needs_rag, bool) else True,
            "domain": "quy_che" if intent == "other" and parsed.get("domain") == "quy_che" else "ctdt",
            "intent": intent,
            "slots": slots if isinstance(slots, dict) else {},
        }
    except Exception as e:
        logger.error(f"[chat][route] Lỗi khi phân tích và định tuyến: {e}")

    return {"rewritten_query": question, "needs_rag": True, "intent": "other", "slots": {}}

def build_final_prompt(question: str, context: str, history: List[Dict[str, str]]) -> str:
    """Xây dựng Prompt cuối cùng để sinh câu trả lời."""
    if context.strip():
        return f"""Bạn là Trợ lý tư vấn đào tạo của Đại học Cần Thơ (CTU).
{ANSWER_STYLE}

Chỉ dùng dữ liệu bên dưới để trả lời. Nếu thiếu dữ liệu đúng phạm vi câu hỏi, nói rõ phần chưa xác minh.
Giữ riêng kết quả của từng ngành, khóa và hệ. Khi hỏi tổng số học phần, dùng số liệu thống kê nếu có.
Giữ nguyên đơn vị của số liệu. Tổng tín chỉ và số học phần là hai chỉ số riêng.
Không suy ra tổng số học phần từ một danh sách trích đoạn hoặc cộng gộp các phiên bản chương trình.
Khi kiểm tra đăng ký, chỉ kết luận trong phạm vi ràng buộc học phần được nêu.

DỮ LIỆU TỪ CTU:
{context}

Câu hỏi: {question}
Câu trả lời:"""

    history_text = "\n".join(f"{m['role']}: {m['content']}" for m in history)
    return f"""Bạn là Trợ lý tư vấn đào tạo của Đại học Cần Thơ (CTU).
{ANSWER_STYLE}
Lịch sử:
{history_text if history_text else "(Trống)"}

Câu hỏi: {question}

Không tự đưa ra thông tin cụ thể về CTU."""


def _clean_answer(answer: str | None) -> str:
    cleaned = DECORATIVE_ICONS.sub("", (answer or "").replace("\r\n", "\n"))
    cleaned = regex.sub(r"(?m)^([ \t]*[-*+])[ \t]+$", "", cleaned)
    return regex.sub(r"\n(?:[ \t]*\n){2,}", "\n\n", cleaned).strip()

async def chat_handler(question: str, history: List[Dict[str, Any]]):
    """Pipeline chính xử lý yêu cầu chat."""
    
    clean_history = _sanitize_history(history or [])
    logger.info(f"[chat][request] question={_truncate_text(question, 200)} history_len={len(clean_history)}")

    # --- BƯỚC 1: FAST-TRACK (Ngắt mạch cho câu xã giao) ---
    q_norm = question.strip().lower()
    social_keywords = ["chào", "hi", "hello", "cảm ơn", "thanks", "tạm biệt", "bye", "chúc ngủ ngon"]
    if q_norm.strip(" .!?…") in social_keywords:
        logger.info("[chat][fast-track] Phát hiện câu hỏi xã giao ngắn.")
        fast_prompt = (
            f"Bạn là Trợ lý tư vấn đào tạo của Đại học Cần Thơ. {ANSWER_STYLE}\n"
            f"Người dùng nói: {question}\nTrả lời xã giao bằng một câu."
        )
        try:
            answer = _clean_answer(await call_model_7b(fast_prompt, temperature=0.4))
        except Exception:
            answer = ""
        return answer or "Mình có thể giúp gì cho bạn về chương trình đào tạo của CTU?"

    # --- BƯỚC 2: ROUTER, INTENT & SLOT EXTRACTION ---
    analysis = await analyze_and_route(question, clean_history)
    rewritten_query = analysis.get("rewritten_query", question)
    needs_rag = analysis.get("needs_rag", True)
    intent = analysis.get("intent", "other")
    slots = analysis.get("slots") or {}

    logger.info(
        f"[chat][router] needs_rag={needs_rag} intent={intent} slots={slots} rewritten={_truncate_text(rewritten_query, 200)}"
    )

    # --- BƯỚC 3: RETRIEVAL ---
    context = ""
    if needs_rag:
        try:
            retrieved = await retrieve_chat_context(rewritten_query, intent=intent, slots=slots)
            context = retrieved.text
            if intent in PROGRAM_DATA_INTENTS:
                if retrieved.from_template:
                    return _clean_answer(context)
                return PROGRAM_DATA_INTENTS[intent]
            logger.info(f"[chat][retrieval] Lấy được context: {_truncate_text(context, 400)}")
        except Exception as e:
            logger.error(f"[chat][retrieval] Lỗi khi lấy context: {e}")

    if needs_rag and not context.strip():
        return "Mình chưa tìm thấy dữ liệu phù hợp trong hệ thống để trả lời câu hỏi này."

    final_prompt = build_final_prompt(rewritten_query, context, clean_history)
    
    try:
        answer = _clean_answer(await call_model_7b(final_prompt, temperature=0.2))
    except Exception:
        logger.exception("[chat][model] Lỗi gọi mô hình sinh phản hồi")
        return "Hệ thống tạm thời không phản hồi được. Vui lòng thử lại sau ít phút."

    logger.info(f"[chat][result] answer={_truncate_text(answer, 200)}")
    return answer or "Không tìm thấy thông tin."
