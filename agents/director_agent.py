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

MAX_ATTEMPTS = 8
MIN_CALL_GAP = 8.0  # seconds between requests (free-tier friendly)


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


def read_skill_sections(rel_path: str, headings: list[str]) -> str:
  """Return only the named sections of a skill file (keeps token use small)."""
  target = DIRECTOR_SKILL_DIR / rel_path
  if not target.exists():
    raise FileNotFoundError(f"Missing DirectorSKILL file: {target}")
  out: list[str] = []
  level = 0  # heading depth of the section being copied
  for line in target.read_text(encoding="utf-8").splitlines():
    marks = len(line) - len(line.lstrip("#"))
    if marks and line[marks:].startswith(" "):
      if line[marks:].strip() in headings:
        level = marks
      elif level and marks <= level:
        level = 0
    if level:
      out.append(line)
  if not out and rel_path == "SKILL.md" and (DIRECTOR_SKILL_DIR / "skill.md").exists():
    return read_skill_sections("skill.md", headings)
  if not out:
    return read_skill_excerpt(rel_path, max_lines=60)
  return "\n".join(out)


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


class LLMError(RuntimeError):
  """LLM kept failing to return usable JSON for one request."""


_last_call_at = 0.0


def _retry_after(resp: requests.Response, default: float) -> float:
  """Read Retry-After safely (may be missing, decimal or non-numeric)."""
  try:
    return float(resp.headers.get("Retry-After", default))
  except (TypeError, ValueError):
    return default


def call_llm(
    api_url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.5,
) -> dict[str, Any]:
  """Call Groq / xAI chat completions with throttling and retries."""
  global _last_call_at
  max_tokens = 3000
  use_json_mode = True
  last_error = "unknown error"

  for attempt in range(1, MAX_ATTEMPTS + 1):
    gap = MIN_CALL_GAP - (time.monotonic() - _last_call_at)
    if gap > 0:
      time.sleep(gap)

    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if use_json_mode:
      payload["response_format"] = {"type": "json_object"}
    if api_url == GROQ_API_URL and "gpt-oss" in model:
      # Reasoning tokens count against max_tokens; keep them small.
      payload["reasoning_effort"] = "low"
      payload["include_reasoning"] = False

    backoff = min(90, 5 * 2 ** (attempt - 1))
    _last_call_at = time.monotonic()
    try:
      resp = requests.post(
          api_url,
          headers={
              "Authorization": f"Bearer {api_key}",
              "Content-Type": "application/json",
          },
          json=payload,
          timeout=120,
      )
    except (requests.ConnectionError, requests.Timeout) as exc:
      last_error = f"network error: {exc}"
      print(f"[warn] {last_error}; retrying in {backoff}s...")
      time.sleep(backoff)
      continue

    if resp.status_code == 429 or resp.status_code >= 500:
      wait_s = _retry_after(resp, backoff)
      last_error = f"HTTP {resp.status_code}: {resp.text[:300]}"
      if wait_s > 300:
        raise RuntimeError(f"Quota exhausted (wait {wait_s:.0f}s). {last_error}")
      print(f"[warn] HTTP {resp.status_code}; retrying in {wait_s + 1:.0f}s...")
      time.sleep(wait_s + 1)
      continue

    if resp.status_code == 400 and use_json_mode:
      # Strict JSON mode can reject output; retry without it.
      last_error = f"HTTP 400: {resp.text[:300]}"
      print(f"[warn] {last_error}; retrying without JSON mode...")
      use_json_mode = False
      continue

    if not resp.ok:
      raise RuntimeError(f"LLM API error {resp.status_code}: {resp.text[:500]}")

    try:
      choice = resp.json()["choices"][0]
      content = (choice["message"].get("content") or "").strip()
      result = extract_json_object(content)
      if not isinstance(result, dict):
        raise ValueError("response is not a JSON object")
      return result
    except (ValueError, KeyError, IndexError, TypeError) as exc:
      finish = None
      try:
        finish = resp.json()["choices"][0].get("finish_reason")
      except (ValueError, KeyError, IndexError, TypeError):
        pass
      last_error = f"invalid JSON ({exc}), finish_reason={finish}"
      if finish == "length":
        max_tokens = min(max_tokens + 1000, 5000)
      print(f"[warn] {last_error}; retrying...")

  raise LLMError(f"LLM call failed after {MAX_ATTEMPTS} attempts: {last_error}")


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
    bible: dict[str, Any],
    shots: list[dict[str, Any]],
    style: str,
    skill_video: str,
) -> dict[str, Any]:
  """Stage 2: one LLM call per clip; each clip holds 1-3 timed shots."""
  system_prompt = (
      "You are a film director writing shots for the MiniMax H3 TEXT-TO-VIDEO "
      "model. One clip holds several shots joined by hard cuts. The model has no "
      "images and no memory of other clips.\n"
      "Rules for every shot description (English, 25-45 words):\n"
      "- Show exactly what that beat's words talk about.\n"
      "- Start with the shot size and angle given for the beat.\n"
      "- Describe each visible character or object fully, copying the Continuity "
      "Bible wording, so it looks the same everywhere.\n"
      "- One action and one camera move that fit in 2-3 seconds.\n"
      "- Every cut must show a new subject, place or viewpoint.\n"
      "- No on-screen text, no double quotes, no talking to camera.\n"
      "- Keep faces large in frame, at most two main people, simple hand poses.\n"
      "- Wrists carry only traditional bangles or rudraksha beads.\n"
      "- Never show two copies of the same character unless the story needs it.\n"
      "Respond with valid JSON only.\n\n"
      "Follow this director skill for craft. Where it conflicts with the rules "
      "above (length, format, image-to-video), the rules above win.\n"
      f"=== DIRECTOR SKILL ===\n{skill_video}"
  )

  failed = 0
  previous = ""
  for n, clip in enumerate(shots, start=1):
    beats = clip["beats"]
    print(f"    [{n}/{len(shots)}] Directing {clip['label']}: {len(beats)} shot(s)...")
    user_prompt = (
        f"Continuity Bible:\n{json.dumps(bible, ensure_ascii=False)}\n\n"
        f"Full dialogue line: {clip['narration']}\n"
        f"Scene idea: {clip['visual_hint']}\n"
        f"Previous shot (do not repeat it): {previous}\n\n"
        f"Beats:\n{json.dumps(beats, ensure_ascii=False)}\n\n"
        'Return {"shots": [{"beat": 1, "description": "..."}]} with one entry per beat.'
    )
    by_beat: dict[str, str] = {}
    try:
      result = call_llm(api_url, api_key, model, system_prompt, user_prompt, 0.6)
      for item in result.get("shots", []):
        if isinstance(item, dict) and item.get("description"):
          by_beat[str(item.get("beat"))] = str(item["description"]).strip()
    except LLMError as exc:
      print(f"[warn] {clip['label']} failed: {exc}")

    parts = []
    for i, beat in enumerate(beats):
      text = by_beat.get(str(beat["beat"]))
      if not text:
        failed += 1
        text = fallback_prompt(beat["shot_size"], clip["visual_hint"], bible)
      # Quotes would break the notebook's script string
      text = text.replace('"', "'").replace("\\", " ").rstrip(". ") + "."
      previous = text
      if i == 0:
        parts.append(f"[Shot 1] {style}. {text}")
      else:
        # <CUTn> becomes a real timestamp on Kaggle, once the voice length is known
        parts.append(f"[Shot {i + 1}] At <CUT{i - 1}>, the camera cuts to {text}")
    clip["video_prompt"] = " ".join(parts) + " " + HUMAN_DETAIL

  total = sum(len(c["beats"]) for c in shots)
  if failed > total // 3:
    raise LLMError(f"{failed}/{total} shots got no description")
  return {"shots": shots}


def fallback_prompt(shot_size: str, hint: str, bible: dict[str, Any]) -> str:
  """Basic description when the LLM misses a shot."""
  subjects = " ".join(str(v) for v in bible.get("subject_invariants", {}).values())
  return f"{shot_size}. {hint} {subjects} Slow camera move"


# Added to every clip: the video model sees only this text, not our rules
HUMAN_DETAIL = (
    "Throughout: sharp focus on faces, clearly defined eyes, natural skin texture, "
    "anatomically correct hands with five fingers, each character keeps the same "
    "face, tilak, costume and jewellery."
)


BEAT_SEC = float(os.getenv("BEAT_SEC", "2.5"))  # lower = more scene changes

SHOT_SIZES = (
    "Wide establishing shot",
    "Extreme close-up",
    "Low angle medium shot",
    "Medium close-up",
    "Over-the-shoulder shot",
    "Side profile close-up",
)


def split_beats(text: str, duration: float) -> list[str]:
  """Split one dialogue line into short chunks, one per shot."""
  words = text.split()
  if not words:
    return [text]
  count = max(1, min(round(duration / BEAT_SEC), len(words) // 2))
  base, extra = divmod(len(words), count)
  chunks, pos = [], 0
  for i in range(count):
    size = base + (1 if i < extra else 0)
    chunks.append(" ".join(words[pos : pos + size]))
    pos += size
  return chunks


def collect_shots(
    script_item: dict[str, Any], audio_manifest: dict[str, Any] | None
) -> list[dict[str, Any]]:
  """One clip per dialogue line, split into 2-3 second shots."""
  dur_map: dict[str, float] = {}
  if audio_manifest:
    for seg in audio_manifest.get("segments", []):
      dur_map[str(seg.get("label", ""))] = float(seg.get("duration_sec", 5.0))

  scenes = script_item.get("scenes", [])
  lines: list[tuple[str, str, str, float]] = []
  if script_item.get("hook"):
    hint = scenes[0].get("visual", "") if scenes else ""
    lines.append(("hook", script_item["hook"], hint, len(script_item["hook"].split()) / 3.05))
  for i, scene in enumerate(scenes, start=1):
    lines.append((
        f"scene_{int(scene.get('id', i))}",
        scene.get("narration", ""),
        scene.get("visual", ""),
        float(scene.get("duration_sec", 7.0)),
    ))
  if script_item.get("cta"):
    lines.append(("cta", script_item["cta"], "Calm closing image.", len(script_item["cta"].split()) / 3.05))

  clips: list[dict[str, Any]] = []
  count = 0
  for label, text, hint, estimate in lines:
    total = dur_map.get(label, estimate)
    chunks = split_beats(text, total)
    words = sum(len(c.split()) for c in chunks) or 1
    beats, cuts, done = [], [], 0
    for k, chunk in enumerate(chunks, start=1):
      if k > 1:
        cuts.append(round(done / words, 3))
      done += len(chunk.split())
      beats.append({"beat": k, "words": chunk, "shot_size": SHOT_SIZES[count % len(SHOT_SIZES)]})
      count += 1
    clips.append({
        "shot_id": label.upper(),
        "label": label,
        "duration_sec": round(total, 2),
        "narration": text,
        "visual_hint": hint,
        "beats": beats,
        "cuts": cuts,
    })
  return clips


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
    visual_style: str = "realistic",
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
  visual_style = resolve_visual_style(visual_style, tid)
  tdir = get_topic_dir(tid)
  audio_manifest = load_json(tdir / "audio" / "audio_manifest.json")
  shots = collect_shots(script_item, audio_manifest)

  print(
      f"[info] Directing topic #{tid}: "
      f"{script_item.get('title', script_item.get('topic'))} "
      f"({len(shots)} shots, {aspect_ratio})"
  )

  skill_core = read_skill_sections("SKILL.md", ["Operating stance", "Hard rules"])
  skill_video = "\n\n".join([
      read_skill_sections(
          "SKILL.md", ["Hard rules", "10. AI video prompt construction"]
      ),
      read_skill_sections(
          "assets/video-prompt-template.md", ["Template 3 — text-to-video"]
      ),
  ])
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
      api_url, api_key, model, bible, shots, visual_style, skill_video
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


ANIMATED_STYLES = {
    "realistic": (
        "Photorealistic live-action Indian mythology film, real skin and scale texture, "
        "volumetric light rays, mist, deep contrast, vertical 9:16"
    ),
    "3d": (
        "Stylized 3D Pixar-inspired mythological animation, expressive 3D sculpted characters, "
        "soft global illumination, vibrant volumetric golden light, cinematic depth of field"
    ),
    "anime": (
        "High-budget 2D anime cel-shaded mythological animation, clean crisp ink lineart, "
        "dramatic dynamic lighting, vibrant hand-painted epic backgrounds"
    ),
    "painterly": (
        "Painterly Indian mythological art come to life, rich traditional oil brushwork, "
        "warm golden-hour divine glow, textured parchment and temple stone atmosphere"
    ),
}
STYLE_ROTATION = ("3d", "anime", "painterly")


def resolve_visual_style(style_arg: str | None, topic_id: int) -> str:
  """Resolve a style preset key ('3d', 'anime', 'painterly', 'auto') or custom string."""
  key = (style_arg or "auto").strip().lower()
  if key == "auto":
    key = STYLE_ROTATION[topic_id % len(STYLE_ROTATION)]
  return ANIMATED_STYLES.get(key, style_arg or ANIMATED_STYLES["3d"])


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
      default="realistic",
      help="Visual style preset ('3d', 'anime', 'painterly', 'auto' rotation) or custom text.",
  )
  parser.add_argument(
      "--dry-run",
      action="store_true",
      help="Preview generated prompts without saving.",
  )
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  resolved_style = resolve_visual_style(args.style, args.topic_id or 0)
  sys.exit(
      run(
          topic_id=args.topic_id,
          aspect_ratio=args.aspect,
          visual_style=resolved_style,
          dry_run=args.dry_run,
      )
  )
