import logging
from pathlib import Path
from uuid import UUID

from backend.core.config import settings


def cleanup_upload(job_id: str, file_path: str | None) -> None:
    """Only unlink this job's own staging file. Legacy unbound names are left alone."""
    if not file_path:
        return
    try:
        if UUID(job_id).hex != job_id:
            return
        directory = settings.data_dir / "uploads"
        target = directory / f"{job_id}.docx"
        if Path(file_path) != target or target.is_symlink():
            return
        if directory.resolve() != settings.data_dir.resolve() / "uploads":
            return
        target.unlink(missing_ok=True)
    except (OSError, ValueError, RuntimeError) as exc:
        logging.getLogger(__name__).warning("Upload cleanup skipped: %s", type(exc).__name__)
