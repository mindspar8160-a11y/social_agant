"""
Step 2: Indian Mythology Script Writer Agent (`writer_agent.py`).

Reads pending topics from `topic.json`, loads 3 modular skills from `skills/`:
  1. `social-media-skills.md` (short-form hook, pacing, visual direction)
  2. `mythology-script-writer.md` (accuracy, 45-60s Shorts structure, Hinglish/Hindi, JSON output)
  3. `story-architect.md` (self-check, canon & narrative polish)

Runs a 2-stage Grok API pipeline (Draft -> Story Architect Review) and saves
the final script(s) to `scripts.json`.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

from dotenv import load_dotenv
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from paths import (
    PROJECT_ROOT,
    SKILLS_DIR,
    TOPIC_FILE,
    get_topic_dir,
    load_all_scripts,
)

BASE_DIR = PROJECT_ROOT

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
XAI_API_URL = "https://api.x.ai/v1/chat/completions"
DEFAULT_GROQ_MODEL = "llama-3.3-70b-versatile"
DEFAULT_XAI_MODEL = "grok-3-mini"


def resolve_llm_config() -> tuple[str, str, str]:
  """Resolve (api_url, api_key, model) from .env (supports Groq and xAI)."""
  load_dotenv(BASE_DIR / ".env")
  groq_key = os.getenv("GROQ_API_KEY", "").strip()
  if groq_key:
    model = (
        os.getenv("GROQ_MODEL")
        or os.getenv("DEFAULT_MODEL")
        or DEFAULT_GROQ_MODEL
    ).strip()
    return GROQ_API_URL, groq_key, model

  xai_key = os.getenv("XAI_API_KEY", "").strip()
  if xai_key:
    model = os.getenv("GROK_MODEL", DEFAULT_XAI_MODEL).strip()
    return XAI_API_URL, xai_key, model

  return "", "", ""


def load_json_array(path: Path) -> list[dict[str, Any]]:
  """Load a JSON array from disk, returning [] if missing or empty."""
  if not path.exists():
    return []
  raw = path.read_text(encoding="utf-8").strip()
  if not raw:
    return []
  data = json.loads(raw)
  if not isinstance(data, list):
    raise ValueError(f"{path.name} must contain a JSON array.")
  return data


def save_json_array(items: list[dict[str, Any]], path: Path) -> None:
  """Write a JSON array to disk with UTF-8 encoding."""
  path.write_text(
      json.dumps(items, indent=2, ensure_ascii=False) + "\n",
      encoding="utf-8",
  )


def load_skill(filename: str) -> str:
  """Read a skill markdown file from the skills/ directory."""
  skill_path = SKILLS_DIR / filename
  if not skill_path.exists():
    raise FileNotFoundError(f"Missing required skill file: {skill_path}")
  return skill_path.read_text(encoding="utf-8").strip()


def extract_json_object(text: str) -> dict[str, Any]:
  """Parse a JSON object from Grok output, handling optional markdown fences."""
  cleaned = text.strip()
  if cleaned.startswith("```"):
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
  return json.loads(cleaned)


def call_grok(
    api_url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.7,
) -> dict[str, Any]:
  """Send a chat completion request to Groq / xAI API and parse JSON output."""
  payload = {
      "model": model,
      "messages": [
          {"role": "system", "content": system_prompt},
          {"role": "user", "content": user_prompt},
      ],
      "temperature": temperature,
  }
  resp = requests.post(
      api_url,
      headers={
          "Authorization": f"Bearer {api_key}",
          "Content-Type": "application/json",
      },
      json=payload,
      timeout=45,
  )
  resp.raise_for_status()
  content = resp.json()["choices"][0]["message"]["content"]
  return extract_json_object(content)


def validate_script_schema(script: dict[str, Any]) -> dict[str, Any]:
  """Ensure the script matches the mythology-script-writer JSON schema."""
  scenes = script.get("scenes", [])
  if not isinstance(scenes, list) or not scenes:
    raise ValueError("Script must contain a non-empty 'scenes' list.")

  normalized_scenes: list[dict[str, Any]] = []
  total_duration = 0
  for idx, scene in enumerate(scenes, start=1):
    duration = int(scene.get("duration_sec", 8) or 8)
    total_duration += duration
    normalized_scenes.append({
        "id": int(scene.get("id", idx)),
        "narration": str(scene.get("narration", "")).strip(),
        "visual": str(scene.get("visual", "")).strip(),
        "duration_sec": duration,
    })

  return {
      "title": str(script.get("title", "")).strip(),
      "hook": str(script.get("hook", "")).strip(),
      "scenes": normalized_scenes,
      "cta": str(script.get("cta", "")).strip(),
      "source_note": str(script.get("source_note", "")).strip(),
      "total_duration_sec": total_duration,
      "review_notes": str(script.get("review_notes", "")).strip(),
  }


def draft_script(
    api_url: str,
    api_key: str,
    model: str,
    topic_item: dict[str, Any],
    social_skill: str,
    mythology_skill: str,
) -> dict[str, Any]:
  """Stage 1: Draft script using mythology-script-writer + social-media-skills."""
  system_prompt = (
      "You are an expert Indian mythology short-form video scriptwriter.\n"
      "You MUST strictly follow the Mythology Script Writer skill below, while "
      "applying the Social Media Short-Form Guidelines for hook, pacing, and "
      "visual direction. Always respond with valid JSON only.\n\n"
      f"=== SKILL 1: SOCIAL MEDIA SKILLS ===\n{social_skill}\n\n"
      f"=== SKILL 2: MYTHOLOGY SCRIPT WRITER ===\n{mythology_skill}"
  )

  user_prompt = f"""Write a 45-60 second Hindi/Hinglish YouTube Shorts / Instagram Reels script for this topic from search_agent:

Topic: {topic_item.get("topic", "")}
Category: {topic_item.get("category", "")}
Summary: {topic_item.get("summary", "")}
Hook Idea: {topic_item.get("hook", "")}
Reference URL: {topic_item.get("source_url", "")}

Follow the exact JSON output format from mythology-script-writer:
{{
  "title": "",
  "hook": "",
  "scenes": [
    {{"id": 1, "narration": "", "visual": "", "duration_sec": 0}}
  ],
  "cta": "",
  "source_note": "kis granth/manyata par based hai"
}}"""

  return call_grok(
      api_url, api_key, model, system_prompt, user_prompt, temperature=0.7
  )


def review_script_with_architect(
    api_url: str,
    api_key: str,
    model: str,
    topic_item: dict[str, Any],
    draft: dict[str, Any],
    mythology_skill: str,
    architect_skill: str,
) -> dict[str, Any]:
  """Stage 2: Self-check and polish the draft using beatlib story-architect."""
  system_prompt = (
      "You are a senior Story Architect performing a strict self-check and "
      "polish pass on a draft Indian mythology video script.\n"
      "Verify factual accuracy against the Mythology Script Writer rules and "
      "improve narrative flow, pacing (45-60 sec total), and visual clarity "
      "using the Story Architect skill. Respond with valid JSON only.\n\n"
      f"=== MYTHOLOGY SCRIPT WRITER RULES ===\n{mythology_skill}\n\n"
      f"=== SKILL 3: STORY ARCHITECT ===\n{architect_skill}"
  )

  user_prompt = f"""Original Topic:
{json.dumps(topic_item, indent=2, ensure_ascii=False)}

Draft Script to Review & Polish:
{json.dumps(draft, indent=2, ensure_ascii=False)}

Return ONLY the final improved JSON object with keys:
"title", "hook", "scenes" (each with "id", "narration", "visual", "duration_sec"), "cta", "source_note", and "review_notes"."""

  return call_grok(
      api_url, api_key, model, system_prompt, user_prompt, temperature=0.4
  )


def find_pending_topics(
    topics: list[dict[str, Any]],
    scripts: list[dict[str, Any]],
    topic_id: int | None,
    process_all: bool,
) -> list[dict[str, Any]]:
  """Select topic(s) from topic.json that do not yet have a script."""
  done_ids = {s.get("topic_id") for s in scripts if s.get("topic_id") is not None}
  done_titles = {
      str(s.get("topic", "")).strip().lower() for s in scripts if s.get("topic")
  }

  if topic_id is not None:
    matched = [t for t in topics if t.get("id") == topic_id]
    if not matched:
      raise ValueError(f"Topic id={topic_id} not found in {TOPIC_FILE.name}.")
    return matched

  pending = [
      t
      for t in topics
      if t.get("id") not in done_ids
      and str(t.get("topic", "")).strip().lower() not in done_titles
  ]
  if not pending:
    return []
  return pending if process_all else [pending[0]]


def run(
    topic_id: int | None = None,
    process_all: bool = False,
    dry_run: bool = False,
) -> int:
  """Main execution flow for Step 2 (writer_agent.py)."""
  api_url, api_key, model = resolve_llm_config()

  if not api_key:
    print(
        "[error] Neither GROQ_API_KEY nor XAI_API_KEY is set in .env."
    )
    return 1

  topics = load_json_array(TOPIC_FILE)
  if not topics:
    print(
        f"[info] {TOPIC_FILE.name} is empty. Run `python agents/search_agent.py` "
        "first to generate a topic."
    )
    return 1

  scripts = load_all_scripts()
  targets = find_pending_topics(topics, scripts, topic_id, process_all)
  if not targets:
    print(
        f"[info] All {len(topics)} topic(s) in {TOPIC_FILE.name} already have "
        "a script.json in their output folder."
    )
    return 0

  social_skill = load_skill("social-media-skills.md")
  mythology_skill = load_skill("mythology-script-writer.md")
  architect_skill = load_skill("story-architect.md")

  written = 0
  for topic_item in targets:
    print(
        f"\n[info] Drafting script for topic #{topic_item.get('id')}: "
        f"{topic_item.get('topic')}"
    )
    draft = draft_script(
        api_url=api_url,
        api_key=api_key,
        model=model,
        topic_item=topic_item,
        social_skill=social_skill,
        mythology_skill=mythology_skill,
    )
    print("[info] Running Story Architect self-check & polish...")
    polished = review_script_with_architect(
        api_url=api_url,
        api_key=api_key,
        model=model,
        topic_item=topic_item,
        draft=draft,
        mythology_skill=mythology_skill,
        architect_skill=architect_skill,
    )
    validated = validate_script_schema(polished)

    tid = int(topic_item.get("id", 1))
    entry = {
        "topic_id": tid,
        "topic": topic_item.get("topic"),
        **validated,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    written += 1
    if not dry_run:
      tdir = get_topic_dir(tid, topic_item.get("created_at"))
      out_script = tdir / "script.json"
      out_script.write_text(
          json.dumps(entry, indent=2, ensure_ascii=False) + "\n",
          encoding="utf-8",
      )
      print(f"[saved] {out_script}")

    print("\n[final script]")
    print(json.dumps(entry, indent=2, ensure_ascii=False))

  if dry_run:
    print("\n[dry-run] Skipped saving script.json.")
  else:
    print(f"\n[done] Saved {written} script(s) to per-topic output folder(s).")
  return 0


def parse_args() -> argparse.Namespace:
  """Parse command-line arguments."""
  parser = argparse.ArgumentParser(
      description=(
          "Step 2: Generate & polish Hindi/Hinglish mythology video scripts "
          "from topic.json using 3 skills."
      )
  )
  parser.add_argument(
      "--topic-id",
      type=int,
      default=None,
      help="Specific topic ID from topic.json to write a script for.",
  )
  parser.add_argument(
      "--all",
      action="store_true",
      help="Write scripts for all pending topics in topic.json.",
  )
  parser.add_argument(
      "--dry-run",
      action="store_true",
      help="Preview generated script without saving to scripts.json.",
  )
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  sys.exit(
      run(topic_id=args.topic_id, process_all=args.all, dry_run=args.dry_run)
  )
