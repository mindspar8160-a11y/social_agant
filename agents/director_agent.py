"""
Step 4: Cinematic Director Agent (`director_agent.py`).

Uses the `DirectorSKILL` (`skills/cinematic-director/`) to turn a script from
`scripts.json` (and optional exact timings from `audio_manifest.json`) into:
  1. A Continuity Bible (frozen subject, location, light, and negative invariants)
  2. Per-scene Keyframe Image Prompts (9-slot vertical 9:16 template)
  3. Per-scene Image-to-Video Motion Prompts (7-slot template, 40-80 words)

Saves the production prompt sheet to `prompts/topic_<id>_prompts.json`.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

from dotenv import load_dotenv
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from paths import PROJECT_ROOT, SKILLS_DIR, get_topic_dir, load_all_scripts

BASE_DIR = PROJECT_ROOT
DIRECTOR_SKILL_DIR = SKILLS_DIR / "cinematic-director"

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
XAI_API_URL = "https://api.x.ai/v1/chat/completions"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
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


def load_json(path: Path) -> Any:
  """Load JSON file if it exists, otherwise return None."""
  if not path.exists():
    return None
  raw = path.read_text(encoding="utf-8").strip()
  return json.loads(raw) if raw else None


def read_skill_excerpt(rel_path: str, max_lines: int = 150) -> str:
  """Read the core section of a DirectorSKILL markdown file."""
  target = DIRECTOR_SKILL_DIR / rel_path
  if not target.exists():
    raise FileNotFoundError(f"Missing DirectorSKILL file: {target}")
  lines = target.read_text(encoding="utf-8").splitlines()
  return "\n".join(lines[:max_lines])


def extract_json_object(text: str) -> dict[str, Any]:
  """Parse a JSON object from LLM output, handling markdown or surrounding prose."""
  cleaned = text.strip()
  if cleaned.startswith("```"):
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
  try:
    return json.loads(cleaned)
  except json.JSONDecodeError:
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
      return json.loads(cleaned[start : end + 1])
    raise


def call_llm(
    api_url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.5,
) -> dict[str, Any]:
  """Call Groq / xAI chat completions with 429 & JSON retry."""
  for attempt in range(1, 10):
    resp = requests.post(
        api_url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "max_tokens": 2048,
        },
        timeout=60,
    )
    if resp.status_code == 429 and attempt < 9:
      wait_s = int(resp.headers.get("Retry-After", 12))
      print(f"[warn] Rate limited (429); retrying in {wait_s}s...")
      time.sleep(wait_s)
      continue
    resp.raise_for_status()
    content = (resp.json()["choices"][0]["message"].get("content") or "").strip()
    try:
      return extract_json_object(content)
    except (json.JSONDecodeError, ValueError) as exc:
      if attempt < 9:
        print(f"[warn] Invalid JSON from LLM ({exc}); retrying...")
        time.sleep(2)
        continue
      raise
  raise RuntimeError("LLM call failed after retries.")


def build_continuity_bible(
    api_url: str,
    api_key: str,
    model: str,
    script_item: dict[str, Any],
    skill_core: str,
    aspect_ratio: str,
    visual_style: str,
) -> dict[str, Any]:
  """Stage 1: Create frozen Director's Book & Continuity Bible invariants."""
  system_prompt = (
      "You are a film director and previs supervisor following the "
      "Cinematic Director Skill below.\n"
      "Ban adjective soup ('8K', 'masterpiece', 'hyperrealistic', 'dramatic'). "
      "Use observable physical description, concrete era/material details, "
      "and named negative exclusions. Respond with valid JSON only.\n\n"
      f"=== CINEMATIC DIRECTOR SKILL ===\n{skill_core}"
  )

  user_prompt = f"""Create a Continuity Bible for this Indian mythology vertical short ({aspect_ratio}, visual medium: {visual_style}):

Title: {script_item.get("title", "")}
Topic: {script_item.get("topic", "")}
Source: {script_item.get("source_note", "")}
Scenes:
{json.dumps(script_item.get("scenes", []), indent=2, ensure_ascii=False)}

Return ONLY a JSON object with:
{{
  "visual_medium": "specific film/illustration stock, grain, and color palette in plain color words",
  "subject_invariants": {{
    "PRIMARY_SUBJECT": "frozen physical/visual description used verbatim across shots"
  }},
  "location_invariants": {{
    "PRIMARY_SETTING": "frozen location, era, architecture, and texture description"
  }},
  "light_invariant": "world-space light source, height, color temperature, shadow ratio",
  "neg_base": "comma-separated named exclusions only (e.g. no modern clothing, no wristwatch, no plastic, no rendered text, no watermark, no extra limbs)"
}}"""

  return call_llm(api_url, api_key, model, system_prompt, user_prompt, 0.4)


def build_scene_prompts(
    api_url: str,
    api_key: str,
    model: str,
    script_item: dict[str, Any],
    bible: dict[str, Any],
    shots: list[dict[str, Any]],
    keyframe_template: str,
    video_template: str,
    aspect_ratio: str,
) -> dict[str, Any]:
  """Stage 2: Generate keyframe image_prompt + video_prompt per shot."""
  system_prompt = (
      "You are a previs director generating production-ready keyframe image "
      "prompts (Mode E) and image-to-video motion prompts (Mode F) in English.\n"
      "Hard rules:\n"
      "- Never use banned hype words: 8K, masterpiece, hyperrealistic, epic, dramatic.\n"
      "- Image prompts: static pose/composition, lens focal length in mm, camera height, frozen invariants verbatim, vertical 9:16 safe-zone framing, medium/palette.\n"
      "- Video prompts: 40-80 words, 1 camera move (or locked), 1 primary physical action with pace & explicit end state, 1 environmental motion, compressed continuity lock.\n"
      "Respond with valid JSON only.\n\n"
      f"=== KEYFRAME TEMPLATE (MODE E) ===\n{keyframe_template}\n\n"
      f"=== VIDEO PROMPT TEMPLATE (MODE F) ===\n{video_template}"
  )

  generated_shots: list[dict[str, Any]] = []
  for idx, shot in enumerate(shots, start=1):
    print(f"    [{idx}/{len(shots)}] Directing {shot['shot_id']} ({shot['label']})...")
    user_prompt = f"""Generate 1 keyframe image prompt and 1 image-to-video motion prompt for this shot.

Aspect Ratio: {aspect_ratio}
Continuity Bible (copy invariants verbatim):
{json.dumps(bible, indent=2, ensure_ascii=False)}

Shot to direct:
{json.dumps(shot, indent=2, ensure_ascii=False)}

Return ONLY a JSON object:
{{
  "shot_id": "{shot['shot_id']}",
  "label": "{shot['label']}",
  "duration_sec": {shot['duration_sec']},
  "shot_size_and_lens": "e.g. medium close-up, eye level, 50mm",
  "camera_move": "e.g. slow push-in | locked | gentle tilt-up",
  "image_prompt": "full 9-slot keyframe prompt in English",
  "negative_prompt": "NEG_BASE + shot-specific named exclusions",
  "video_prompt": "40-80 word image-to-video motion prompt with explicit end state"
}}"""
    shot_result = call_llm(
        api_url, api_key, model, system_prompt, user_prompt, 0.5
    )
    generated_shots.append(shot_result)

  return {"shots": generated_shots}


def collect_shots(
    script_item: dict[str, Any], audio_manifest: dict[str, Any] | None
) -> list[dict[str, Any]]:
  """Combine script scenes with exact audio durations if available."""
  dur_map: dict[str, float] = {}
  if audio_manifest:
    for seg in audio_manifest.get("segments", []):
      dur_map[str(seg.get("label", ""))] = float(seg.get("duration_sec", 5.0))

  shots: list[dict[str, Any]] = []
  if script_item.get("hook"):
    shots.append({
        "shot_id": "SH00_HOOK",
        "label": "hook",
        "narration": script_item["hook"],
        "visual_hint": script_item["scenes"][0].get("visual", "") if script_item.get("scenes") else "",
        "duration_sec": dur_map.get("hook", 3.5),
    })

  for scene in script_item.get("scenes", []):
    sid = int(scene.get("id", len(shots) + 1))
    label = f"scene_{sid}"
    shots.append({
        "shot_id": f"SH{sid:02d}",
        "label": label,
        "narration": scene.get("narration", ""),
        "visual_hint": scene.get("visual", ""),
        "duration_sec": dur_map.get(label, float(scene.get("duration_sec", 7.0))),
    })

  if script_item.get("cta"):
    shots.append({
        "shot_id": "SH99_CTA",
        "label": "cta",
        "narration": script_item["cta"],
        "visual_hint": "Calm closing frame inviting viewers to reflect and comment.",
        "duration_sec": dur_map.get("cta", 5.0),
    })

  return shots


def select_target_script(
    scripts: list[dict[str, Any]], topic_id: int | None
) -> dict[str, Any]:
  """Select script by topic_id, or the first script without prompts."""
  if topic_id is not None:
    for item in scripts:
      if item.get("topic_id") == topic_id:
        return item
    raise ValueError(f"Topic id={topic_id} not found in scripts.json.")

  for item in scripts:
    tid = item.get("topic_id")
    tdir = get_topic_dir(int(tid))
    if not (tdir / "prompts" / f"topic_{tid}_prompts.json").exists():
      return item
  return scripts[-1]


def run(
    topic_id: int | None = None,
    aspect_ratio: str = "9:16",
    visual_style: str = "mythological cinematic painting with warm 35mm film grain",
    dry_run: bool = False,
) -> int:
  """Main execution flow for Step 4 (director_agent.py)."""
  api_url, api_key, model = resolve_llm_config()
  if not api_key:
    print("[error] Neither GROQ_API_KEY nor XAI_API_KEY is set in .env.")
    return 1

  scripts = load_all_scripts()
  if not scripts:
    print("[info] No script.json found in output/. Run writer_agent.py first.")
    return 1

  script_item = select_target_script(scripts, topic_id)
  tid = int(script_item.get("topic_id", 1))
  tdir = get_topic_dir(tid)
  audio_manifest = load_json(tdir / "audio" / "audio_manifest.json")
  shots = collect_shots(script_item, audio_manifest)

  print(
      f"[info] Directing topic #{tid}: "
      f"{script_item.get('title', script_item.get('topic'))} "
      f"({len(shots)} shots, {aspect_ratio})"
  )

  skill_core = read_skill_excerpt("SKILL.md", max_lines=45)
  keyframe_tpl = read_skill_excerpt("assets/keyframe-prompt-template.md", max_lines=35)
  video_tpl = read_skill_excerpt("assets/video-prompt-template.md", max_lines=35)

  print("[info] Stage 1: Building Continuity Bible...")
  bible = build_continuity_bible(
      api_url=api_url,
      api_key=api_key,
      model=model,
      script_item=script_item,
      skill_core=skill_core,
      aspect_ratio=aspect_ratio,
      visual_style=visual_style,
  )

  print("[info] Stage 2: Generating per-shot image & video prompts...")
  directed = build_scene_prompts(
      api_url=api_url,
      api_key=api_key,
      model=model,
      script_item=script_item,
      bible=bible,
      shots=shots,
      keyframe_template=keyframe_tpl,
      video_template=video_tpl,
      aspect_ratio=aspect_ratio,
  )

  output = {
      "topic_id": tid,
      "title": script_item.get("title", ""),
      "aspect_ratio": aspect_ratio,
      "visual_style": visual_style,
      "continuity_bible": bible,
      "shots": directed.get("shots", []),
      "created_at": datetime.now(timezone.utc).isoformat(),
  }

  if dry_run:
    print("\n[dry-run] Directed prompt sheet:")
    print(json.dumps(output, indent=2, ensure_ascii=False))
    return 0

  out_path = tdir / "prompts" / f"topic_{tid}_prompts.json"
  out_path.parent.mkdir(parents=True, exist_ok=True)
  out_path.write_text(
      json.dumps(output, indent=2, ensure_ascii=False) + "\n",
      encoding="utf-8",
  )
  print(f"\n[saved] Director prompt sheet: {out_path} ({len(output['shots'])} shots)")
  return 0


def parse_args() -> argparse.Namespace:
  """Parse command-line arguments."""
  parser = argparse.ArgumentParser(
      description=(
          "Step 4: Generate DirectorSKILL image & video prompts from scripts.json."
      )
  )
  parser.add_argument(
      "--topic-id",
      type=int,
      default=None,
      help="Specific topic ID from scripts.json to direct.",
  )
  parser.add_argument(
      "--aspect",
      default="9:16",
      help="Target aspect ratio (default: 9:16 for Shorts/Reels).",
  )
  parser.add_argument(
      "--style",
      default="mythological cinematic painting with warm 35mm film grain",
      help="Visual medium/style description.",
  )
  parser.add_argument(
      "--dry-run",
      action="store_true",
      help="Preview generated prompts without saving.",
  )
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  sys.exit(
      run(
          topic_id=args.topic_id,
          aspect_ratio=args.aspect,
          visual_style=args.style,
          dry_run=args.dry_run,
      )
  )
