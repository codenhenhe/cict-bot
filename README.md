# CICTBot — Trợ lý ảo Hỏi đáp Thông tin Giáo dục Đại học (CTU GraphRAG)

**CICTBot** là hệ thống trợ lý ảo hỗ trợ hỏi đáp thông tin **Chương trình đào tạo (CTĐT)** và **Quy chế học vụ (QCHV)** cho **Trường Công nghệ Thông tin và Truyền thông – Đại học Cần Thơ (CTU)**, được xây dựng dựa trên kiến trúc **GraphRAG** (kết hợp **Mô hình ngôn ngữ lớn**, **Đồ thị tri thức Neo4j** và **Tìm kiếm ngữ nghĩa Vector**).

---

## Kiến trúc tổng thể hệ thống

Hệ thống được thiết kế gồm 2 phân hệ chính: **Website Chatbot tư vấn** và **Pipeline xây dựng & khai thác Đồ thị tri thức (GraphRAG)**.

### 1. Quy trình xử lý truy vấn người dùng

```mermaid
flowchart TD
    U[Người dùng gửi câu hỏi] --> A["Bộ phân tích tổng hợp (Qwen3.5-9B)"]
    A --> B{"Cần truy vấn?"}
    B -- Không --> G["LLM sinh câu trả lời"]
    B -- Có --> C{"Xác định phân hệ"}
    C -- "QCHV" --> D[Xử lý Quy chế học vụ]
    C -- "CTĐT" --> E["Graph Search (Text-to-Cypher trên Neo4j)"]
    D --> F{"Đánh giá kết quả (Context Evaluator)"}
    E --> F
    F -- "Đủ thông tin hoặc đã fallback" --> G
    F -- "Chưa đủ thông tin (Fallback tối đa 1 lần)" --> H["Vector Search (BGE-M3) / Query Rewrite"]
    H --> F
    G --> I[Câu trả lời cuối cùng]
```

Chi tiết từng bước:
1. **Bộ phân tích tổng hợp (`Qwen3.5-9B`)**:
   - Xác định câu hỏi có cần tra cứu cơ sở dữ liệu hay không (`need_query`).
   - Phân loại phân hệ (`ctdt` hoặc `quy_che`) và ý định (`factual`, `relational`, `rule`).
   - Trích xuất thực thể (`entities`) và viết lại truy vấn (`rewritten_query`) theo bảng chuẩn hóa từ viết tắt CTU (`KHMT`, `KTPM`, `CNTT`, `HTTT`, `MMT & TTDL`, `ATTT`, `TTNT`, `KHDL`, `TC`, `HP`, `CTĐT`, `QCHV`, `HK`).
2. **Truy xuất thông tin theo phân hệ**:
   - **CTĐT (Graph Search)**: Chuyển đổi câu hỏi đã chuẩn hóa thành truy vấn **Cypher** dựa trên Graph Schema Neo4j, kiểm tra an toàn trước khi thực thi và định dạng kết quả thành ngữ cảnh có cấu trúc.
   - **QCHV**: Định tuyến sang pipeline xử lý văn bản quy chế học vụ.
3. **Đánh giá ngữ cảnh (Context Evaluator)**:
   - Kiểm tra ngữ cảnh thu được đã đủ để trả lời câu hỏi hay chưa.
   - Nếu thiếu thông tin hoặc Graph Search không trả về kết quả, hệ thống kích hoạt **Fallback (tối đa 1 lần)** sang **Vector Search** (sử dụng embedding `BGE-M3`) hoặc viết lại truy vấn (`query rewrite`).
4. **Sinh câu trả lời ràng buộc ngữ cảnh (Context-Grounded Generation)**:
   - Tổng hợp ngữ cảnh và câu hỏi đưa vào LLM (`Qwen3.5-9B`) với ràng buộc nghiêm ngặt: chỉ sử dụng thông tin có trong ngữ cảnh truy xuất được, không suy đoán hay thêm kiến thức bên ngoài.

### 2. Quy trình nạp dữ liệu bởi Quản trị viên (Human-in-the-loop)

```mermaid
flowchart LR
    A[Admin upload PDF] --> B["Module xử lý PDF (PyMuPDF + PDFPlumber)"]
    B --> C["JSON trung gian (Nodes & Relationships)"]
    C --> D["Admin kiểm tra & chỉnh sửa"]
    D -- "Xác nhận nạp" --> E["Chuẩn hóa ID, tạo text & vector BGE-M3"]
    E --> F["Nạp vào Neo4j Graph Database"]
```

1. **Tiếp nhận & Phân tích PDF**: Sử dụng `PyMuPDF` để trích xuất văn bản và `PDFPlumber` để trích xuất bảng biểu (xử lý các ô gộp/merged cells), nhận diện tiêu đề theo cấu trúc phân cấp thành cây section.
2. **Trích xuất thực thể & JSON trung gian**: Ánh xạ thông tin tổng quan, học phần, khối kiến thức, chuẩn đầu ra... thành cấu trúc JSON gồm `nodes` và `relationships`.
3. **Kiểm duyệt dữ liệu**: Trả dữ liệu JSON về giao diện quản trị để Admin rà soát, chỉnh sửa trước khi xác nhận nạp vào hệ thống.
4. **Vector hóa & Nạp Neo4j**: Tạo định danh duy nhất (`id`), tổng hợp thuộc tính `text`, sinh vector `embedding` bằng **BGE-M3**, thiết lập ràng buộc duy nhất (`unique constraints`), nạp nodes/edges và đánh chỉ mục (index).

---

## Lược đồ Đồ thị Tri thức (CTĐT Graph Schema)

Hệ thống mô hình hóa dữ liệu Chương trình đào tạo theo chuẩn Thông tư 17/2021/TT-BGDĐT xoay quanh thực thể trung tâm `ChuongTrinhDaoTao`:

- **21 loại Node**: `ChuongTrinhDaoTao`, `HocPhan`, `KhoiKienThuc`, `Nganh`, `Khoa`, `BoMon`, `TrinhDo`, `LoaiVanBang`, `HinhThucDaoTao`, `PhuongThucDaoTao`, `MucTieuDaoTao`, `ChuanDauRa`, `DoiTuongTuyenSinh`, `DieuKienTotNghiep`, `ViTriViecLam`, `KhaNangHocTap`, `VanBanPhapLy`, `ChuanThamKhao`, `DanhGiaKiemDinh`, `NhomHocPhanTuChon`, `YeuCauTuChon`.
  - Mỗi node đều có thêm thuộc tính `text` (mô tả ngữ nghĩa cô đọng) và `embedding` (vector `BGE-M3`).
- **Các nhóm quan hệ chính**:
  - Phân cấp & tổ chức: `THUOC_VE` (`ChuongTrinhDaoTao` → `Nganh` → `BoMon` / `Khoa`).
  - Mô tả chương trình: `DAO_TAO`, `CAP`, `CO`, `YEU_CAU`, `DAT_DUOC`.
  - Cấu trúc học phần: `GOM` (`ChuongTrinhDaoTao` / `KhoiKienThuc` / `YeuCauTuChon` / `NhomHocPhanTuChon` → `HocPhan`), `DOI_VOI`.
  - Ràng buộc học thuật: `YEU_CAU_TIEN_QUYET`, `CO_THE_SONG_HANH`.
  - Tham chiếu & pháp lý: `BAN_HANH_THEO`, `THAM_CHIEU`.

---

## Công nghệ sử dụng

- **Mô hình ngôn ngữ lớn (LLM)**: `Qwen3.5-9B` (triển khai qua Ollama).
- **Mô hình Embedding**: `BAAI/bge-m3` (`BGE-M3`).
- **Cơ sở dữ liệu đồ thị**: Neo4j (Local + Neo4j Aura).
- **Backend**: Python, FastAPI, Uvicorn, LlamaIndex, PyMuPDF (`fitz`), `pdfplumber`, `python-jose`, `httpx`.
- **Frontend**: Next.js 16, React 19, TypeScript, Tailwind CSS v4, `react-markdown`, `remark-gfm`.

---

## Cấu trúc thư mục

```text
.
├── backend/
│   ├── app/
│   │   ├── api/            # Endpoints: auth.py, chat.py, graph.py, deps.py
│   │   ├── core/           # Cấu hình bảo mật JWT (security.py)
│   │   ├── db/             # Kết nối Neo4j driver (neo4j.py)
│   │   ├── scripts/        # ETL PDF, xử lý CTĐT, quy chế, embedding & build graph
│   │   ├── services/       # Pipeline xử lý hội thoại, truy xuất Graph/Vector, gọi LLM
│   │   └── main.py         # Entrypoint FastAPI
│   └── requirements.txt    # Danh sách thư viện Python
├── frontend/
│   ├── app/
│   │   ├── admin/          # Giao diện đăng nhập, upload PDF & kiểm duyệt dữ liệu (/admin)
│   │   ├── api/chat/       # Next.js API route proxy tới FastAPI /chat
│   │   ├── page.tsx        # Giao diện Chatbot CICTBot (/)
│   │   └── layout.tsx
│   └── package.json
├── data/                   # Dữ liệu mẫu (PDF CTĐT K50/K51, quy chế, tập đánh giá)
├── uploads/                # Thư mục lưu trữ file PDF được upload từ trang Admin
└── .env                    # Biến môi trường
```

---

## Cấu hình biến môi trường (`.env`)

Tạo file `.env` ở thư mục gốc (hoặc trong `backend/.env`):

```env
# Neo4j
NEO4J_URI=bolt://localhost:7687
NEO4J_USERNAME=neo4j
NEO4J_PASSWORD=your_neo4j_password
NEO4J_DATABASE=neo4j
AURA_INSTANCEID=

# Ollama (khuyến nghị cấu hình model Qwen3.5-9B theo thiết kế hệ thống)
OLLAMA_HOST=http://localhost:11434
OLLAMA_MODEL_7B=qwen3.5:9b
OLLAMA_MODEL_3B=qwen3.5:9b
OLLAMA_TIMEOUT_SECONDS=180
OLLAMA_NUM_GPU=

# Embedding & HuggingFace
HF_TOKEN=your_huggingface_token
EMBEDDING_DEVICE=cuda # hoặc cpu / mps (để trống để tự động nhận diện)
```

---

## Hướng dẫn cài đặt và chạy

### 1. Yêu cầu hệ thống
- Python 3.10+
- Node.js 18+ (hoặc 20+)
- Neo4j Database (Local hoặc Neo4j Aura)
- [Ollama](https://ollama.com/) đang chạy và đã pull model `qwen3.5:9b` (hoặc model tương ứng trong `.env`)

### 2. Chạy Backend (FastAPI)

```bash
cd backend
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -r requirements.txt

uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

API docs (Swagger UI): `http://localhost:8000/docs`.

### 3. Chạy Frontend (Next.js)

```bash
cd frontend
npm install
npm run dev
```

Truy cập ứng dụng:
- **Chatbot CICTBot**: `http://localhost:3000`
- **Trang Quản trị**: `http://localhost:3000/admin` (tài khoản mặc định trong `backend/app/api/auth.py`: `admin` / `123456` — cần thay đổi trước khi triển khai thực tế).

---

## API Endpoints chính

| Method | Endpoint | Mô tả | Yêu cầu Auth |
| :--- | :--- | :--- | :--- |
| `GET` | `/` | Kiểm tra trạng thái API | Không |
| `POST` | `/chat` | Gửi câu hỏi tới chatbot GraphRAG | Không |
| `POST` | `/admin/login` | Đăng nhập lấy JWT access token | Không |
| `POST` | `/graph/upload` | Upload PDF & đưa vào hàng đợi ingestion | Admin JWT |
| `GET` | `/graph/upload/status/{job_id}` | Kiểm tra tiến độ xử lý file PDF | Admin JWT |
