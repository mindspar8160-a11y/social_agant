"""Shared project paths and per-topic output directory helpers."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TOPIC_FILE = PROJECT_ROOT / "topic.json"
SKILLS_DIR = PROJECT_ROOT / "skills"
KAGGLE_NB_DIR = PROJECT_ROOT / "kaggle_notebooks"
REF_AUDIO_DIR = PROJECT_ROOT / "audio"
OUTPUT_ROOT = PROJECT_ROOT / "output"
DEFAULT_REF_AUDIO = REF_AUDIO_DIR / "hindi_sample_clean.wav"


def load_all_scripts() -> list[dict[str, Any]]:
  """Load per-topic script.json files for all topics in topic.json."""
  topics = load_json_safe(TOPIC_FILE, default=[]) or []
  scripts: list[dict[str, Any]] = []
  for t in topics:
    tid = t.get("id")
    if tid is None:
      continue
    sp = get_topic_dir(int(tid), t.get("created_at")) / "script.json"
    s = load_json_safe(sp)
    if isinstance(s, dict):
      scripts.append(s)
  return scripts


def load_json_safe(path: Path, default: Any = None) -> Any:
  """Load JSON from disk if present, otherwise return default."""
  if not path.exists():
    return default
  raw = path.read_text(encoding="utf-8").strip()
  return json.loads(raw) if raw else default


def format_created_at_folder(created_at: str, topic_id: int) -> str:
  """Convert ISO created_at timestamp into a Windows-safe folder name."""
  try:
    dt = datetime.fromisoformat(created_at)
    stamp = dt.strftime("%Y-%m-%d_%H-%M-%S")
  except Exception:
    stamp = created_at[:19].replace(":", "-").replace("T", "_")
  return f"{stamp}_topic_{topic_id}"


def get_topic_record(topic_id: int) -> dict[str, Any] | None:
  """Return the topic dict from root topic.json for topic_id."""
  topics = load_json_safe(TOPIC_FILE, default=[]) or []
  for item in topics:
    if item.get("id") == topic_id:
      return item
  return None


def get_topic_dir(topic_id: int, created_at: str | None = None) -> Path:
  """Return (and ensure) output/<created_at>_topic_<id>/ with asset subfolders."""
  if created_at is None:
    rec = get_topic_record(topic_id)
    if rec and rec.get("created_at"):
      created_at = str(rec["created_at"])
    else:
      created_at = datetime.utcnow().isoformat()

  folder_name = format_created_at_folder(created_at, topic_id)
  topic_dir = OUTPUT_ROOT / folder_name
  for sub in ("prompts", "images", "videos", "audio"):
    (topic_dir / sub).mkdir(parents=True, exist_ok=True)
  return topic_dir
