"""
Pending GPU Job Queue (`gpu_job_queue.py`).

Decouples the fast CPU-only Video Factory (Steps 1-4: Manager -> Research ->
Writer -> Director) from the Kaggle GPU Worker (Steps 5-8: OmniVoice ->
MiniMax H3 -> Editor -> SEO -> Release Queue).

Each prepared job is stored as a small JSON file inside `pending_jobs/`
containing `topic`, `script`, and `prompts` so the GPU worker can run
independently and retry across all 3 Kaggle accounts until a GPU is free.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from paths import PROJECT_ROOT, get_topic_dir, load_json_safe

PENDING_JOBS_DIR = PROJECT_ROOT / "pending_jobs"


def _write_json(path: Path, data: Any) -> None:
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def enqueue_job(topic_id: int, slot: str, date_str: str) -> Path:
  """Bundle a topic's prepared metadata/script/prompts into `pending_jobs/`."""
  tdir = get_topic_dir(topic_id)
  topic_data = load_json_safe(tdir / "topic.json")
  script_data = load_json_safe(tdir / "script.json")
  prompts_data = load_json_safe(tdir / "prompts" / f"topic_{topic_id}_prompts.json")

  if not topic_data or not script_data or not prompts_data:
    raise FileNotFoundError(
        f"Cannot enqueue Topic #{topic_id}: missing topic.json, script.json, or prompts in {tdir}"
    )

  PENDING_JOBS_DIR.mkdir(parents=True, exist_ok=True)
  job_path = PENDING_JOBS_DIR / f"job_{date_str}_{slot}_t{topic_id}.json"
  payload = {
      "topic_id": int(topic_id),
      "slot": slot,
      "date": date_str,
      "created_at": datetime.now(timezone.utc).isoformat(),
      "topic": topic_data,
      "script": script_data,
      "prompts": prompts_data,
  }
  _write_json(job_path, payload)
  return job_path


def list_pending_jobs() -> list[Path]:
  """Return pending job JSON files ordered oldest-first."""
  if not PENDING_JOBS_DIR.exists():
    return []
  return sorted(PENDING_JOBS_DIR.glob("job_*.json"))


def load_and_stage_job(job_path: Path) -> dict[str, Any]:
  """Load a pending job and materialize its files into `output/<topic_dir>/`."""
  job = load_json_safe(job_path)
  if not isinstance(job, dict):
    raise ValueError(f"Invalid job file: {job_path}")

  topic_id = int(job["topic_id"])
  topic_data = job["topic"]
  created_at = str(topic_data.get("created_at") or job.get("created_at") or "")
  tdir = get_topic_dir(topic_id, created_at=created_at or None)

  _write_json(tdir / "topic.json", topic_data)
  _write_json(tdir / "script.json", job["script"])
  _write_json(tdir / "prompts" / f"topic_{topic_id}_prompts.json", job["prompts"])
  return job


def mark_job_done(job_path: Path) -> None:
  """Remove a completed job file from `pending_jobs/`."""
  if job_path.exists():
    job_path.unlink()
