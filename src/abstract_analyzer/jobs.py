"""Job management for tracking and resuming processing runs."""

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import JOBS_DIR
from .utils import parse_datetime_safe


@dataclass
class JobConfig:
    """Configuration for a processing job."""

    input_file: str
    output_file: str
    models: list[str]
    runs_per_model: int
    limit: int | None
    concurrency: int
    created_at: datetime
    updated_at: datetime
    input_file_hash: str | None = None  # MD5 hash of input file for modification detection


def _job_from_dict(data: dict[str, Any]) -> JobConfig:
    """Create JobConfig from dictionary."""
    return JobConfig(
        input_file=data["input_file"],
        output_file=data["output_file"],
        models=data["models"],
        runs_per_model=data["runs_per_model"],
        limit=data["limit"],
        concurrency=data["concurrency"],
        created_at=parse_datetime_safe(data["created_at"]),
        updated_at=parse_datetime_safe(data["updated_at"]),
        input_file_hash=data.get("input_file_hash"),
    )


def _get_job_path(input_file: str) -> Path:
    """Get job file path from input filename.

    Uses hash of absolute path to avoid collisions when different directories
    have files with the same name.
    """
    abs_path = str(Path(input_file).resolve())
    path_hash = hashlib.md5(abs_path.encode()).hexdigest()[:12]
    sanitized = Path(input_file).name.replace(" ", "_")
    return JOBS_DIR / f"{sanitized}_{path_hash}.json"


def job_exists(input_file: str) -> bool:
    """Check if a job exists for the given input file."""
    return _get_job_path(input_file).exists()


def load_job(input_file: str) -> JobConfig | None:
    """Load job config from file. Returns None if not found."""
    path = _get_job_path(input_file)
    if not path.exists():
        return None

    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return _job_from_dict(data)
    except (json.JSONDecodeError, KeyError):
        return None


def save_job(config: JobConfig) -> None:
    """Save job config to file."""
    JOBS_DIR.mkdir(parents=True, exist_ok=True)

    path = _get_job_path(config.input_file)
    data = asdict(config)
    data["created_at"] = config.created_at.isoformat()
    data["updated_at"] = config.updated_at.isoformat()

    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def update_job_timestamp(input_file: str) -> None:
    """Update the job's updated_at timestamp."""
    job = load_job(input_file)
    if job:
        job.updated_at = datetime.now(timezone.utc)
        save_job(job)


def delete_job(input_file: str) -> bool:
    """Delete job file. Returns True if deleted, False if not found."""
    path = _get_job_path(input_file)
    if path.exists():
        path.unlink()
        return True
    return False


def list_jobs() -> list[JobConfig]:
    """List all active jobs."""
    if not JOBS_DIR.exists():
        return []

    jobs = []
    for path in JOBS_DIR.glob("*.json"):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            jobs.append(_job_from_dict(data))
        except (json.JSONDecodeError, KeyError):
            # Skip malformed job files
            continue
    return jobs
