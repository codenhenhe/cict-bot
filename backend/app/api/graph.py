import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Literal
from uuid import uuid4

from dotenv import load_dotenv
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile

from fastapi.responses import FileResponse

from app.api.deps import require_admin
from app.db.metadata import MetadataStore
from app.db.neo4j_writer import Neo4jWriter
from app.schemas.ingestion import IngestionReviewPatch, JobStatus, StagingGraphPayload, missing_course_warning, review_messages
from app.services.academic_catalog import MAJORS, UNITS, apply_catalog_names
from app.services.ingestion.curriculum_review import apply_review_patch
from app.services.ingestion.extractors import EXTRACTOR_MAP
from app.services.ingestion.llm_postprocessor import blocking_validation_errors, collect_validation_warnings, refresh_review_warnings
from app.services.retrieval_service import _get_embed_model
from app.services.storage_service import StorageService

logger = logging.getLogger("app.graph")

router = APIRouter()

MAX_FILE_SIZE = 50 * 1024 * 1024  # 50MB
BACKEND_ROOT = Path(__file__).resolve().parents[2]
STORAGE_DIR = BACKEND_ROOT / "storage"

load_dotenv(BACKEND_ROOT / ".env")
load_dotenv(BACKEND_ROOT.parent / ".env")

LABELS_TO_INDEX = [
    "ChuongTrinhDaoTao",
    "HocPhan",
    "HinhThucDaoTao",
    "LoaiVanBang",
    "PhuongThucDaoTao",
    "TrinhDo",
    "Khoa",
    "BoMon",
    "Nganh",
    "Truong",
    "VanBanPhapLy",
    "ViTriViecLam",
    "MucTieuDaoTao",
    "ChuanDauRa",
    "KhaNangHocTap",
    "KhoiKienThuc",
    "ChuanThamKhao",
    "NhomHocPhanTuChon",
    "YeuCauTuChon",
    "VanBan",
    "Chuong",
    "Dieu",
    "Khoan",
    "Diem",
    "HuongDanThuTuc",
    "ThongBaoKeHoach",
    "DoanVanBan",
]

ALLOWED_CATEGORIES = {
    "chuyen_nganh_dao_tao": "ChuyenNganh_DaoTao",
    "quy_che_hoc_vu": "QuyChe_HocVu",
    "huong_dan_thu_tuc": "HuongDan_ThuTuc",
    "thong_bao_ke_hoach": "ThongBao_KeHoach",
}

metadata_store = MetadataStore(STORAGE_DIR / "metadata.db")
storage_service = StorageService(STORAGE_DIR)
ingestion_queue: asyncio.Queue | None = None
ingestion_worker_task: asyncio.Task | None = None
_schema_initialized = False
_staging_lock = asyncio.Lock()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _ensure_neo4j_schema(writer: Neo4jWriter) -> None:
    global _schema_initialized
    if not _schema_initialized:
        await writer.ensure_schema(LABELS_TO_INDEX)
        _schema_initialized = True


async def _compute_node_embeddings(payload: StagingGraphPayload) -> Dict[str, list]:
    """Use the shared singleton BGE-M3 embedding model to vectorize staging nodes."""
    nodes_with_text = [n for n in payload.nodes if n.text and n.text.strip()]
    if not nodes_with_text:
        return {}

    embed_model = _get_embed_model()
    texts = [n.text.strip() for n in nodes_with_text]
    vectors = await asyncio.to_thread(embed_model.get_embedding_batch, texts)
    return {
        node.id: list(vec)
        for node, vec in zip(nodes_with_text, vectors)
        if vec is not None
    }


async def _commit_staging_to_neo4j(job_id: str, payload: StagingGraphPayload, sha256: str) -> dict:
    apply_catalog_names(payload)
    embeddings = await _compute_node_embeddings(payload)
    writer = Neo4jWriter()
    try:
        await _ensure_neo4j_schema(writer)
        counts = await writer.commit_document_graph(payload, embeddings, sha256=sha256)
    finally:
        await writer.close()

    return {
        "message": "Ingestion Neo4j thành công",
        "ingestion_applied": True,
        "nodes": counts["nodes"],
        "edges": counts["edges"],
        "extraction_source": payload.extraction_source,
        "extracted_text_length": payload.extracted_text_length,
        "section_count": payload.section_count,
        "extracted_preview": payload.extracted_preview,
        "warnings": payload.warnings,
        "resolved_warnings": payload.resolved_warnings,
    }


async def _ingestion_worker() -> None:
    while True:
        job = await ingestion_queue.get()
        job_id = job["job_id"]
        doc_id = job["doc_id"]
        try:
            await metadata_store.update_job(
                job_id,
                status=JobStatus.EXTRACTING.value,
                started_at=_utc_now_iso(),
            )
            await metadata_store.update_document_status(doc_id, JobStatus.EXTRACTING.value, job_id)

            extractor = EXTRACTOR_MAP.get(job["category"])
            if not extractor:
                raise RuntimeError(f"No extractor configured for category: {job['category']}")

            payload = await extractor.extract(
                doc_id=doc_id,
                filename=job["filename"],
                category=job["category"],
                file_path=job["raw_path"],
            )
            payload.warnings = collect_validation_warnings(payload)
            staging_path = storage_service.save_staging(job_id, payload)

            if not job.get("auto_commit", False) or payload.warnings:
                result = {
                    "message": "Trích xuất hoàn tất, đang chờ Admin kiểm duyệt.",
                    "ingestion_applied": False,
                    "nodes": len(payload.nodes),
                    "edges": len(payload.edges),
                    "extraction_source": payload.extraction_source,
                    "extracted_text_length": payload.extracted_text_length,
                    "section_count": payload.section_count,
                    "extracted_preview": payload.extracted_preview,
                    "warnings": payload.warnings,
                }
                await metadata_store.update_job(
                    job_id,
                    status=JobStatus.PENDING_REVIEW.value,
                    staging_path=str(staging_path),
                    result=result,
                )
                await metadata_store.update_document_status(doc_id, JobStatus.PENDING_REVIEW.value, job_id)
            else:
                await metadata_store.update_job(
                    job_id,
                    status=JobStatus.COMMITTING.value,
                    staging_path=str(staging_path),
                )
                result = await _commit_staging_to_neo4j(job_id, payload, sha256=job["sha256"])
                await metadata_store.update_job(
                    job_id,
                    status=JobStatus.COMMITTED.value,
                    completed_at=_utc_now_iso(),
                    result=result,
                )
                await metadata_store.update_document_status(doc_id, JobStatus.COMMITTED.value, job_id)

        except Exception as exc:
            logger.exception(f"[ingestion] Job {job_id} failed: {exc}")
            await metadata_store.update_job(
                job_id,
                status=JobStatus.FAILED.value,
                completed_at=_utc_now_iso(),
                error=str(exc),
            )
            await metadata_store.update_document_status(doc_id, JobStatus.FAILED.value, job_id)
        finally:
            ingestion_queue.task_done()


async def start_ingestion_worker() -> None:
    global ingestion_worker_task, ingestion_queue
    await metadata_store.initialize()
    loop = asyncio.get_running_loop()
    if ingestion_queue is None or getattr(ingestion_queue, "_loop", None) not in (None, loop):
        ingestion_queue = asyncio.Queue()
    if ingestion_worker_task is None or ingestion_worker_task.done():
        ingestion_worker_task = asyncio.create_task(_ingestion_worker())


async def stop_ingestion_worker() -> None:
    global ingestion_worker_task
    if ingestion_worker_task and not ingestion_worker_task.done():
        ingestion_worker_task.cancel()
        try:
            await ingestion_worker_task
        except asyncio.CancelledError:
            pass
    ingestion_worker_task = None


@router.post("/upload")
async def upload(
    file: UploadFile = File(...),
    category: str = Form(...),
    auto_commit: bool = Form(False),
    force_reingest: bool = Form(False),
    user=Depends(require_admin),
):
    if not file.filename:
        raise HTTPException(status_code=400, detail="File name is missing")
    if category not in ALLOWED_CATEGORIES:
        raise HTTPException(status_code=400, detail="Invalid category")
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are allowed")

    content = await file.read()
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(status_code=413, detail="File exceeds 50MB limit")

    await metadata_store.initialize()
    sha256 = StorageService.compute_sha256(content)
    async with _staging_lock:
        existing_doc = await metadata_store.get_document_by_hash(sha256, category)

        active_statuses = {JobStatus.QUEUED.value, JobStatus.EXTRACTING.value, JobStatus.PENDING_REVIEW.value,
                           JobStatus.COMMITTING.value}
        replace_review = (
            force_reingest and existing_doc and existing_doc["status"] == JobStatus.PENDING_REVIEW.value
        )
        if existing_doc and existing_doc["status"] in active_statuses and not replace_review:
            return {
                "msg": "Tài liệu trùng SHA-256 đang được xử lý hoặc chờ duyệt.",
                "duplicate": True,
                "doc_id": existing_doc["doc_id"],
                "job_id": existing_doc["active_job_id"],
                "status": existing_doc["status"],
                "filename": existing_doc["filename"],
                "category": category,
            }

        if existing_doc and existing_doc["status"] == JobStatus.COMMITTED.value and not force_reingest:
            return {
                "msg": "Tài liệu này đã được nạp trước đó (trùng SHA-256). Dùng force_reingest=true nếu muốn nạp lại.",
                "duplicate": True,
                "doc_id": existing_doc["doc_id"],
                "job_id": existing_doc.get("active_job_id"),
                "status": "completed",
                "filename": existing_doc["filename"],
                "category": category,
            }

        doc_id = existing_doc["doc_id"] if existing_doc else uuid4().hex
        job_id = uuid4().hex
        raw_path = storage_service.save_raw_pdf(ALLOWED_CATEGORIES[category], sha256, content)

        await metadata_store.upsert_document(
            doc_id=doc_id,
            filename=file.filename,
            category=category,
            sha256=sha256,
            file_size=len(content),
            raw_path=str(raw_path),
            status=JobStatus.QUEUED.value,
            active_job_id=job_id,
        )
        await metadata_store.create_job(
            job_id=job_id,
            doc_id=doc_id,
            filename=file.filename,
            category=category,
            status=JobStatus.QUEUED.value,
            auto_commit=auto_commit,
            uploaded_by=user.get("sub", "unknown"),
        )

        if replace_review and existing_doc["active_job_id"]:
            await metadata_store.update_job(existing_doc["active_job_id"], status="superseded")

    await start_ingestion_worker()
    await ingestion_queue.put(
        {
            "job_id": job_id,
            "doc_id": doc_id,
            "filename": file.filename,
            "category": category,
            "raw_path": str(raw_path),
            "sha256": sha256,
            "auto_commit": auto_commit,
        }
    )

    return {
        "msg": "Upload thành công, đã đưa vào hàng đợi ingestion",
        "job_id": job_id,
        "doc_id": doc_id,
        "status": "queued",
        "filename": file.filename,
        "category": category,
        "size": len(content),
        "saved_to": str(raw_path),
        "queue_size": ingestion_queue.qsize(),
        "uploaded_by": user.get("sub", "unknown"),
    }


@router.get("/upload/status/{job_id}")
async def upload_status(job_id: str, user=Depends(require_admin)):
    """Backward-compatible status endpoint for existing admin UI."""
    job = await metadata_store.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    raw_status = job["status"]
    legacy_status = raw_status
    if raw_status in {JobStatus.EXTRACTING.value, JobStatus.COMMITTING.value}:
        legacy_status = "processing"
    elif raw_status in {JobStatus.COMMITTED.value, JobStatus.PENDING_REVIEW.value}:
        legacy_status = "completed"

    return {**job, "status": legacy_status, "detailed_status": raw_status}


@router.get("/jobs")
async def list_jobs(limit: int = 50, prioritize_review: bool = False, user=Depends(require_admin)):
    await metadata_store.initialize()
    return {"jobs": await metadata_store.list_jobs(limit=limit, prioritize_review=prioritize_review)}


@router.get("/documents")
async def list_documents(
    q: str = Query("", max_length=250),
    status: Literal["all", "processing", "pending_review", "committed", "failed"] = "all",
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user=Depends(require_admin),
):
    return await metadata_store.list_documents(limit, offset, q.strip(), status)


@router.get("/review-catalog")
async def get_review_catalog(user=Depends(require_admin)):
    return {
        "majors": [{"id": major.id, "name": major.name, "english_name": major.english_name,
                    "aliases": major.aliases} for major in MAJORS.values()],
        "units": [{"id": unit.id, "name": unit.name} for unit in UNITS.values()],
    }


@router.get("/jobs/{job_id}")
async def get_job(job_id: str, user=Depends(require_admin)):
    job = await metadata_store.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job["result"]:
        job["result"].update(review_messages(job["result"].get("warnings") or [], job["status"]))
    return job


@router.get("/jobs/{job_id}/pdf")
async def get_source_pdf(job_id: str, user=Depends(require_admin)):
    job = await metadata_store.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    doc = await metadata_store.get_document(job["doc_id"])
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    path = Path(doc["raw_path"]).resolve()
    if not path.is_relative_to(storage_service.raw_dir.resolve()) or not path.is_file():
        raise HTTPException(status_code=404, detail="Không tìm thấy PDF gốc.")
    return FileResponse(path, media_type="application/pdf", filename=job["filename"],
                        content_disposition_type="inline")


async def _get_review_job(job_id: str) -> tuple[dict, dict]:
    job = await metadata_store.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    doc = await metadata_store.get_document(job["doc_id"])
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    if job["status"] != JobStatus.PENDING_REVIEW.value or doc["active_job_id"] != job_id or doc["status"] == "deleted":
        raise HTTPException(status_code=409, detail="Chỉ có thể thao tác với lần trích xuất hiện tại đang chờ duyệt.")
    return job, doc


@router.get("/jobs/{job_id}/staging")
async def get_staging(job_id: str, user=Depends(require_admin)):
    job = await metadata_store.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    try:
        payload = storage_service.load_staging(job_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Staging payload not ready")
    return _review_payload(payload, job["status"])


def _review_payload(payload: StagingGraphPayload, status: str) -> dict:
    return {
        **payload.model_dump(mode="json"),
        **review_messages(payload.warnings, status),
        "missing_course_warnings": [
            item for warning in payload.warnings if (item := missing_course_warning(warning)) is not None
        ],
    }


@router.put("/jobs/{job_id}/staging")
async def update_staging(job_id: str, payload: StagingGraphPayload, user=Depends(require_admin)):
    async with _staging_lock:
        job, _ = await _get_review_job(job_id)
        if (payload.doc_id, payload.filename, payload.category) != (job["doc_id"], job["filename"], job["category"]):
            raise HTTPException(status_code=400, detail="Thông tin tài liệu không khớp với phiên kiểm duyệt.")

        read_result = job["result"] or {}
        payload.resolved_warnings = read_result.get("resolved_warnings") or []
        await _save_review(job, payload, read_result.get("warnings") or [])
    return {"msg": "Đã lưu chỉnh sửa", "warnings": payload.warnings, "payload": _review_payload(payload, job["status"])}


async def _save_review(job: dict, payload: StagingGraphPayload, previous_warnings: list[str]) -> None:
    apply_catalog_names(payload)
    refresh_review_warnings(payload, previous_warnings)
    staging_path = storage_service.save_staging(job["job_id"], payload)
    result = {**(job["result"] or {}), "nodes": len(payload.nodes), "edges": len(payload.edges),
              "warnings": payload.warnings, "resolved_warnings": payload.resolved_warnings}
    await metadata_store.update_job(job["job_id"], staging_path=str(staging_path), result=result)


@router.patch("/jobs/{job_id}/review")
async def patch_review(job_id: str, review: IngestionReviewPatch, user=Depends(require_admin)):
    async with _staging_lock:
        job, _ = await _get_review_job(job_id)
        try:
            payload = storage_service.load_staging(job_id)
            previous_warnings = payload.warnings.copy()
            apply_review_patch(payload, review)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="Staging payload not found")
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        await _save_review(job, payload, previous_warnings)
    return {"msg": "Đã lưu chỉnh sửa", "warnings": payload.warnings, "payload": _review_payload(payload, job["status"])}


@router.post("/jobs/{job_id}/commit")
async def commit_job(job_id: str, user=Depends(require_admin)):
    async with _staging_lock:
        _, doc = await _get_review_job(job_id)
        try:
            payload = storage_service.load_staging(job_id)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="Staging payload not found")
        errors = blocking_validation_errors(payload)
        if errors:
            raise HTTPException(status_code=422, detail=" ".join(errors))

        await metadata_store.update_job(job_id, status=JobStatus.COMMITTING.value)
        await metadata_store.update_document_status(doc["doc_id"], JobStatus.COMMITTING.value, job_id)
    try:
        result = await _commit_staging_to_neo4j(job_id, payload, sha256=doc["sha256"])
        await metadata_store.update_job(
            job_id,
            status=JobStatus.COMMITTED.value,
            completed_at=_utc_now_iso(),
            result=result,
            error="",
        )
        await metadata_store.update_document_status(doc["doc_id"], JobStatus.COMMITTED.value, job_id)
        return {
            "msg": "Commit vào Neo4j thành công", **result,
            **review_messages(result["warnings"], JobStatus.COMMITTED.value),
        }
    except Exception as exc:
        logger.exception("Commit failed for job %s", job_id)
        await metadata_store.update_job(job_id, status=JobStatus.PENDING_REVIEW.value, error=str(exc))
        await metadata_store.update_document_status(doc["doc_id"], JobStatus.PENDING_REVIEW.value, job_id)
        raise HTTPException(status_code=500, detail="Nạp Neo4j thất bại. Bản chỉnh sửa vẫn có thể mở lại để thử lại.") from exc


@router.delete("/documents/{doc_id}")
async def delete_document(doc_id: str, user=Depends(require_admin)):
    async with _staging_lock:
        doc = await metadata_store.get_document(doc_id)
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found")
        active_job_id = doc["active_job_id"]
        job = await metadata_store.get_job(active_job_id) if active_job_id else None
        if job and job["status"] in {JobStatus.QUEUED.value, JobStatus.EXTRACTING.value, JobStatus.COMMITTING.value}:
            raise HTTPException(status_code=409, detail="Tài liệu đang được xử lý.")

        writer = Neo4jWriter()
        try:
            await writer.delete_document_subgraph(doc_id)
        finally:
            await writer.close()

        await metadata_store.update_document_status(doc_id, "deleted")
        if active_job_id:
            await metadata_store.update_job(active_job_id, status="deleted")
    return {"msg": f"Đã xóa dữ liệu của tài liệu {doc['filename']} khỏi Neo4j", "doc_id": doc_id}
