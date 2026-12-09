import hashlib
import json
from pathlib import Path

from app.schemas.ingestion import StagingGraphPayload


class StorageService:
    """Manages deduplicated raw PDF files and intermediate staging JSON payloads."""

    def __init__(self, base_dir: Path):
        self.base_dir = base_dir
        self.raw_dir = base_dir / "raw"
        self.staging_dir = base_dir / "staging"
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.staging_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def compute_sha256(content: bytes) -> str:
        return hashlib.sha256(content).hexdigest()

    def save_raw_pdf(self, category: str, sha256: str, content: bytes) -> Path:
        cat_dir = self.raw_dir / category
        cat_dir.mkdir(parents=True, exist_ok=True)
        target = cat_dir / f"{sha256}.pdf"
        if not target.exists():
            target.write_bytes(content)
        return target

    def staging_path_for_job(self, job_id: str) -> Path:
        return self.staging_dir / f"{job_id}.json"

    def save_staging(self, job_id: str, payload: StagingGraphPayload) -> Path:
        path = self.staging_path_for_job(job_id)
        path.write_text(
            json.dumps(payload.model_dump(mode="json"), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return path

    def load_staging(self, job_id: str) -> StagingGraphPayload:
        path = self.staging_path_for_job(job_id)
        if not path.exists():
            raise FileNotFoundError(f"Staging JSON not found for job {job_id}")
        raw = json.loads(path.read_text(encoding="utf-8"))
        return StagingGraphPayload.model_validate(raw)
