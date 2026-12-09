import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiosqlite

from app.schemas.ingestion import review_messages


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class MetadataStore:
    """SQLite metadata store for uploaded documents and ingestion jobs."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    async def initialize(self) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("PRAGMA journal_mode=WAL;")
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    doc_id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    category TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    raw_path TEXT NOT NULL,
                    status TEXT NOT NULL,
                    active_job_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_documents_sha256_cat ON documents(sha256, category);"
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS ingestion_jobs (
                    job_id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    category TEXT NOT NULL,
                    status TEXT NOT NULL,
                    auto_commit INTEGER NOT NULL DEFAULT 1,
                    uploaded_by TEXT NOT NULL,
                    staging_path TEXT,
                    result_json TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    completed_at TEXT,
                    FOREIGN KEY (doc_id) REFERENCES documents(doc_id)
                )
                """
            )
            await db.commit()

    async def get_document_by_hash(self, sha256: str, category: str) -> Optional[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM documents WHERE sha256 = ? AND category = ? ORDER BY updated_at DESC LIMIT 1",
                (sha256, category),
            ) as cursor:
                row = await cursor.fetchone()
                return dict(row) if row else None

    async def get_document(self, doc_id: str) -> Optional[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM documents WHERE doc_id = ?", (doc_id,)) as cursor:
                row = await cursor.fetchone()
                return dict(row) if row else None

    async def list_documents(self, limit: int, offset: int, query: str, status: str) -> dict:
        processing = ("queued", "extracting", "committing")
        documents = """
            FROM documents d
            LEFT JOIN ingestion_jobs j ON j.job_id = d.active_job_id
            WHERE d.status <> 'deleted'
        """
        status_column = "COALESCE(j.status, d.status)"
        filters = []
        params = []
        if query:
            filters.append("instr(casefold(d.filename), ?) > 0")
            params.append(query.casefold())
        if status == "processing":
            filters.append(f"{status_column} IN (?, ?, ?)")
            params.extend(processing)
        elif status != "all":
            filters.append(f"{status_column} = ?")
            params.append(status)
        filtered = documents + (" AND " + " AND ".join(filters) if filters else "")
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            await db.create_function("casefold", 1, str.casefold, deterministic=True)
            await db.execute("BEGIN")
            async with db.execute(
                f"SELECT {status_column} AS status, count(*) AS total {documents} GROUP BY {status_column}"
            ) as cursor:
                counts = {row["status"]: row["total"] for row in await cursor.fetchall()}
            async with db.execute(f"SELECT count(*) AS total {filtered}", params) as cursor:
                total = (await cursor.fetchone())["total"]
            async with db.execute(
                f"""
                SELECT d.doc_id, d.filename, d.category, d.file_size, d.updated_at,
                       d.active_job_id AS job_id, {status_column} AS status,
                       j.staging_path IS NOT NULL AS has_staging, j.error,
                       json_extract(j.result_json, '$.warnings') AS warnings_json
                {filtered}
                ORDER BY d.updated_at DESC, d.doc_id
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            ) as cursor:
                rows = []
                for raw_row in await cursor.fetchall():
                    row = dict(raw_row)
                    messages = review_messages(json.loads(row.pop("warnings_json") or "[]"), row["status"])
                    row["warning_count"] = len(messages["warnings"])
                    row["review_note_count"] = len(messages["review_notes"])
                    rows.append(row)
        return {
            "documents": rows,
            "total": total,
            "summary": {
                "all": sum(counts.values()),
                "processing": sum(counts.get(state, 0) for state in processing),
                "pending_review": counts.get("pending_review", 0),
                "committed": counts.get("committed", 0),
                "failed": counts.get("failed", 0),
            },
        }

    async def upsert_document(
        self,
        doc_id: str,
        filename: str,
        category: str,
        sha256: str,
        file_size: int,
        raw_path: str,
        status: str,
        active_job_id: Optional[str] = None,
    ) -> None:
        now = _utc_now_iso()
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT INTO documents (doc_id, filename, category, sha256, file_size, raw_path, status, active_job_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_id) DO UPDATE SET
                    filename=excluded.filename,
                    raw_path=excluded.raw_path,
                    status=excluded.status,
                    active_job_id=COALESCE(excluded.active_job_id, documents.active_job_id),
                    updated_at=excluded.updated_at
                """,
                (doc_id, filename, category, sha256, file_size, raw_path, status, active_job_id, now, now),
            )
            await db.commit()

    async def update_document_status(self, doc_id: str, status: str, active_job_id: Optional[str] = None) -> None:
        now = _utc_now_iso()
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                UPDATE documents
                SET status = ?,
                    active_job_id = COALESCE(?, active_job_id),
                    updated_at = ?
                WHERE doc_id = ?
                """,
                (status, active_job_id, now, doc_id),
            )
            await db.commit()

    async def create_job(
        self,
        job_id: str,
        doc_id: str,
        filename: str,
        category: str,
        status: str,
        auto_commit: bool,
        uploaded_by: str,
    ) -> None:
        now = _utc_now_iso()
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT INTO ingestion_jobs
                (job_id, doc_id, filename, category, status, auto_commit, uploaded_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (job_id, doc_id, filename, category, status, 1 if auto_commit else 0, uploaded_by, now),
            )
            await db.commit()

    async def update_job(
        self,
        job_id: str,
        *,
        status: Optional[str] = None,
        staging_path: Optional[str] = None,
        result: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
        started_at: Optional[str] = None,
        completed_at: Optional[str] = None,
    ) -> None:
        fields = []
        values: List[Any] = []
        if status is not None:
            fields.append("status = ?")
            values.append(status)
        if staging_path is not None:
            fields.append("staging_path = ?")
            values.append(staging_path)
        if result is not None:
            fields.append("result_json = ?")
            values.append(json.dumps(result, ensure_ascii=False))
        if error is not None:
            fields.append("error = ?")
            values.append(error)
        if started_at is not None:
            fields.append("started_at = ?")
            values.append(started_at)
        if completed_at is not None:
            fields.append("completed_at = ?")
            values.append(completed_at)

        if not fields:
            return

        values.append(job_id)
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(f"UPDATE ingestion_jobs SET {', '.join(fields)} WHERE job_id = ?", values)
            await db.commit()

    def _serialize_job_row(self, row: aiosqlite.Row) -> Dict[str, Any]:
        data = dict(row)
        data["auto_commit"] = bool(data.get("auto_commit", 1))
        raw_result = data.pop("result_json", None)
        data["result"] = json.loads(raw_result) if raw_result else None
        return data

    async def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM ingestion_jobs WHERE job_id = ?", (job_id,)) as cursor:
                row = await cursor.fetchone()
                return self._serialize_job_row(row) if row else None

    async def list_jobs(self, limit: int = 50, *, prioritize_review: bool = False) -> List[Dict[str, Any]]:
        review_order = "CASE WHEN status = 'pending_review' THEN 0 ELSE 1 END, " if prioritize_review else ""
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                f"SELECT * FROM ingestion_jobs ORDER BY {review_order}created_at DESC LIMIT ?", (limit,)
            ) as cursor:
                rows = await cursor.fetchall()
                return [self._serialize_job_row(r) for r in rows]
