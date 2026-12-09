# CICTBot

CICTBot là trợ lý tư vấn của Trường Công nghệ Thông tin và Truyền thông, Đại học Cần Thơ.
Chatbot trả lời câu hỏi về chương trình đào tạo, học phần và quy chế học vụ dựa trên dữ liệu được nạp vào Neo4j.

## Kiến trúc chatbot

```mermaid
flowchart TD
    Q[Người dùng đặt câu hỏi] --> R["Qwen3 4B phân tích ý định và trích xuất thực thể"]
    R --> C{"Cần tra cứu dữ liệu?"}
    C -- Không --> A["Qwen3 4B sinh câu trả lời"]
    C -- Có --> T{"Có mẫu truy vấn phù hợp?"}
    T -- Có --> E["Đối chiếu mã, Full-text và BGE-M3 để chuẩn hóa thực thể"]
    E --> N["Chạy mẫu Cypher tham số hóa trong Neo4j"]
    N -- Có dữ liệu --> A
    N -- Thống kê số học phần --> F
    T -- Không --> V["Tìm vector và mở rộng đồ thị 1–2 hop"]
    N -- Thiếu dữ liệu --> V
    V -- Có dữ liệu --> A
    V -- Thiếu dữ liệu --> M[Thông báo chưa tìm thấy dữ liệu]
    A --> F[Lọc emoji và trả kết quả]
```

1. **Định tuyến.** Qwen3 trả về JSON gồm `needs_rag`, `domain`, `intent`, `slots` và `rewritten_query`. Các slot chứa mã hoặc tên học phần, ngành, đơn vị, khối kiến thức, khóa và hệ đào tạo. Câu hỏi nối tiếp có thể kế thừa thông tin từ lịch sử hội thoại.
2. **Tầng chính.** Chatbot đối chiếu mã học phần và mã ngành với Neo4j. Danh mục bí danh, chỉ mục Full-text và BGE-M3 hỗ trợ chuẩn hóa tên. Những intent có mẫu chạy Cypher tham số hóa với bộ lọc lấy từ các slot.
3. **Tầng dự phòng.** BGE-M3 tìm các node liên quan trên `global_knowledge_index`. Chatbot lấy thêm đường dẫn dài 1–2 cạnh quanh mỗi node để bổ sung ngữ cảnh. Câu hỏi quy chế hoặc câu hỏi mở thường đi qua tầng này.
4. **Trả lời.** Qwen3 dùng dữ liệu truy xuất được để trả lời bằng tiếng Việt, giữ riêng thông tin từng ngành, khóa và hệ. Backend lọc emoji và biểu tượng trang trí trong phản hồi.

| Câu hỏi ví dụ | Cách xử lý |
| --- | --- |
| Ngành KHMT có bao nhiêu học phần? | Đếm mã học phần duy nhất riêng cho từng khóa và hệ có dữ liệu, gồm danh mục tự chọn. Trả số liệu trực tiếp từ truy vấn. |
| KHMT khóa 51 có bao nhiêu tín chỉ? | Lấy tổng tín chỉ đã lưu trong chương trình đào tạo theo khóa. |
| CT174 có những môn tiên quyết nào? | Tra quan hệ tiên quyết tối đa 5 cấp và học phần song hành. |
| Đã học CT101 thì đăng ký CT174 được không? | Đối chiếu các ràng buộc học phần với danh sách đã hoàn thành. |
| Quy định về bảo lưu kết quả học tập là gì? | Tìm trích đoạn quy chế và các node liên quan trong đồ thị. |

Số học phần phản ánh các mã đã được nạp vào đồ thị. Khi thiếu khóa hoặc hệ, kết quả thống kê hiển thị từng phiên bản chương trình có dữ liệu. Với câu hỏi mở ngoài các mẫu, mức độ đầy đủ phụ thuộc vào các trích đoạn và quan hệ truy xuất được.

Neo4j tạo chỉ mục khi backend khởi động và khi ingestion chuẩn bị nạp dữ liệu. Các chỉ mục gồm `hocphan_names_fulltext`, `nganh_names_fulltext`, `khoikienthuc_fulltext` và `global_knowledge_index`.

## Nạp và duyệt tài liệu

1. Quản trị viên tải PDF lên tại `/admin`. Backend đưa tệp vào hàng đợi và dùng PyMuPDF, pdfplumber cùng Ollama để trích xuất dữ liệu.
2. Backend lưu PDF, bản trích xuất trung gian và trạng thái xử lý trong `backend/storage/`. Quản trị viên kiểm tra thông tin chương trình, học phần và cảnh báo trích xuất trước khi xác nhận nạp.
3. Backend chuẩn hóa định danh, tạo embedding BGE-M3 rồi lưu node, quan hệ và liên kết tài liệu nguồn vào Neo4j.

Đồ thị liên kết chương trình với ngành qua `THUOC_VE`, với khối kiến thức qua `CO_KHOI_KIEN_THUC` và với học phần qua `GOM_HOC_PHAN`. Học phần tự chọn có thể nằm trong `YeuCauTuChon` hoặc `NhomHocPhanTuChon`. Quan hệ `YEU_CAU_TIEN_QUYET` đi từ học phần cần đăng ký đến học phần cần học trước. Cạnh `TRICH_XUAT_TU` lưu thông tin theo từng tài liệu để chatbot phân biệt các phiên bản dùng chung mã học phần. Với tài liệu cũ thiếu chi tiết trên cạnh nguồn, dùng **Trích xuất lại nếu PDF đã có** để bổ sung dữ liệu.

Chatbot và ingestion dùng chung [danh mục ngành và đơn vị](backend/app/data/academic_catalog.json). Mỗi ngành có mã gốc, tên chính thức, bí danh và danh sách mã chương trình chất lượng cao nếu có. Khi cập nhật danh mục, đối chiếu bí danh với tài liệu gốc và khởi động lại backend để tải danh mục mới.

## Chạy cục bộ

Cần Python 3.11, Node.js từ 20.9, Neo4j 5.26 hoặc Aura hỗ trợ chỉ mục vector, và Ollama đang chạy.

Từ thư mục gốc dự án:

```bash
cp .env.example .env
ollama pull qwen3:4b-instruct
```

Đặt thông tin kết nối Neo4j trong `.env`. `OLLAMA_MODEL_3B` và `OLLAMA_MODEL_7B` lần lượt cấu hình model định tuyến và trả lời, mặc định cả hai dùng `qwen3:4b-instruct`. `OLLAMA_INGEST_MODEL` cấu hình model trích xuất cho ingestion. BGE-M3 chạy trên CPU theo mặc định và lưu trọng số ở `my_model_weights/bge_m3` trừ khi đã cấu hình `EMBEDDING_CACHE_FOLDER`.

### Backend

```bash
cd backend
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

### Frontend

Trong terminal khác, từ thư mục gốc dự án:

```bash
cd frontend
npm ci
npm run dev
```

- Chatbot tại `http://localhost:3000`.
- Quản trị tại `http://localhost:3000/admin`. Mã nguồn hiện có tài khoản phát triển `admin` / `123456`. Cấu hình xác thực này dành cho chạy cục bộ.
- Swagger tại `http://localhost:8000/docs`.

### Kiểm thử

Trong thư mục `backend`, sau khi kích hoạt môi trường ảo:

```bash
python -m pytest -q tests
```

## Điểm vào mã nguồn

| Đường dẫn | Trách nhiệm |
| --- | --- |
| `backend/app/services/chat_service.py` | Định tuyến, tạo prompt và làm sạch câu trả lời |
| `backend/app/services/entity_linker.py` | Chuẩn hóa mã, bí danh và tên thực thể |
| `backend/app/services/cypher_templates.py` | Các mẫu truy vấn Cypher, gồm thống kê số học phần |
| `backend/app/services/retrieval_service.py` | Điều phối truy xuất hai tầng |
| `backend/app/db/search_indexes.py` | Khởi tạo chỉ mục Neo4j |
| `backend/app/api/graph.py` | API quản trị tài liệu, xử lý và duyệt ingestion |
| `frontend/app/` | Giao diện chatbot, proxy API và trang quản trị |

API chính gồm `POST /chat` để hỏi chatbot, `POST /admin/login` để lấy JWT, `POST /graph/upload` để tải tài liệu và `GET /graph/upload/status/{job_id}` để kiểm tra tiến độ.

Tài liệu đề xuất trong workspace nằm tại `updates/cai_tien_chatbot.md` và `updates/cai_tien_ingest.md`.
