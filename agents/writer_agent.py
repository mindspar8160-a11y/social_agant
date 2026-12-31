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
import time
from typing import Any
from urllib.parse import unquote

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
  """Send a chat completion request via resilient Groq -> Mistral client."""
  import llm_client
  for attempt in range(1, 4):
    content = llm_client.chat_completion(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        temperature=temperature,
        timeout=90,
        max_tokens=3000,
    )
    try:
      return extract_json_object(content)
    except json.JSONDecodeError as exc:
      print(f"[warn] Incomplete JSON (attempt {attempt}/3): {exc}")
  raise ValueError("Model returned incomplete JSON 3 times.")


MAX_WORDS_PER_LINE = 15
RESEARCH_CHARS = 6000
WIKI_HEADERS = {
    "User-Agent": (
        "SocialAutomationWriterBot/1.0 "
        "(https://github.com/mindspar8160-a11y/social_agant; "
        "IndianMythology)"
    )
}
_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "into", "about",
    "how", "why", "what", "who", "when", "where", "was", "were", "are",
    "his", "her", "their", "its", "not", "but", "all", "can", "will",
    "did", "does", "story", "myth", "legend", "defeated", "secret",
}


def _relevant_excerpt(body: str, topic_text: str, limit: int) -> str:
  """Return the most relevant excerpt of a long article for the given topic."""
  if len(body) <= limit:
    return body
  keywords = {
      w for w in re.findall(r"[a-z]{4,}", topic_text.lower())
      if w not in _STOPWORDS
  }
  if not keywords:
    return body[:limit]

  head = body[:limit]
  head_lower = head.lower()
  if sum(1 for kw in keywords if kw in head_lower) >= max(1, len(keywords) // 2):
    return head

  paragraphs = [p.strip() for p in re.split(r"\n+", body) if p.strip()]
  scored: list[tuple[int, int, str]] = []
  for idx, para in enumerate(paragraphs):
    p_low = para.lower()
    score = sum(1 for kw in keywords if kw in p_low)
    if score > 0:
      scored.append((score, idx, para))

  if not scored:
    return head

  # Keep a short intro plus the highest-scoring paragraphs in article order
  intro = paragraphs[0][: max(400, limit // 4)]
  chosen_indices: set[int] = set()
  used = len(intro) + 2
  for _, idx, para in sorted(scored, key=lambda x: (-x[0], x[1])):
    if idx == 0:
      continue
    chunk_len = len(para) + 2
    if used + chunk_len > limit and chosen_indices:
      continue
    chosen_indices.add(idx)
    used += chunk_len
    if used >= limit:
      break

  selected = [intro] + [paragraphs[i] for i in sorted(chosen_indices)]
  return "\n\n".join(selected)[:limit]


def search_query(topic_item: dict[str, Any]) -> str:
  """Turn a catchy title into a short encyclopedia search term."""
  result = call_grok(
      "", "", "", "Respond with valid JSON only.",
      f"""Topic: {topic_item.get("topic", "")}
Give the 1 to 3 word Wikipedia search term for the main story or character.
Return: {{"query": ""}}""",
      temperature=0.0,
  )
  return str(result.get("query", "")).strip()


def fetch_research(topic_item: dict[str, Any]) -> str:
  """Collect real source text about the topic from Wikipedia."""
  api = "https://en.wikipedia.org/w/api.php"

  def get(**params: Any) -> dict[str, Any]:
    for attempt in range(1, 5):
      resp = requests.get(api, params={"action": "query", "format": "json", **params},
                          headers=WIKI_HEADERS, timeout=20)
      if resp.status_code == 429:
        time.sleep(min(30, 5 * attempt))
        continue
      resp.raise_for_status()
      return resp.json()["query"]
    raise requests.RequestException("Wikipedia busy (429)")

  topic_text = f"{topic_item.get('topic', '')} {topic_item.get('summary', '')}"
  titles: list[str] = []
  url = str(topic_item.get("source_url", ""))
  source_title = (
      unquote(url.split("/wiki/")[1]).replace("_", " ")
      if "wikipedia.org/wiki/" in url
      else ""
  )
  texts: list[str] = []
  try:
    query = search_query(topic_item)
    if query:
      titles += [h["title"] for h in get(list="search", srsearch=query, srlimit=3)["search"]]
    if source_title:
      titles.append(source_title)
    for title in dict.fromkeys(titles):
      pages = get(prop="extracts", explaintext=1, redirects=1, titles=title)["pages"]
      body = next(iter(pages.values())).get("extract", "")
      if body:
        print(f"[research] {title} ({len(body)} chars)")
        limit = RESEARCH_CHARS * 2 // 3 if not texts else RESEARCH_CHARS // 3
        excerpt = _relevant_excerpt(body, topic_text, limit)
        texts.append(f"## {title}\n{excerpt}")
      if len(texts) >= 2:
        break
  except (requests.RequestException, KeyError, ValueError) as exc:
    print(f"[warn] Research fetch failed: {exc}")
  if not texts:
    raise ValueError("Research found no source text for this topic.")
  return "\n\n".join(texts)


def understand_story(topic_item: dict[str, Any], research: str) -> dict[str, Any]:
  """Make the model lay out the story before any script is written."""
  story = call_grok(
      "", "", "",
      "You are an Indian mythology researcher. Use the research text. "
      "Never invent events. Respond with valid JSON only.",
      f"""Topic: {topic_item.get("topic", "")}
Research:
{research}

Return: {{"understood": true, "characters": [], "conflict": "",
"events": ["5 to 8 events in order"], "ending": "", "meaning": "", "missing": ""}}
The topic title may exaggerate or contain made-up claims. Drop those and lay out
the real story about the same subject from the research.
Set "understood" to false only if the research has no story about this subject,
and say why in "missing".""",
      temperature=0.2,
  )
  if not story.get("understood") or not story.get("events"):
    raise ValueError(f"Story not clear, no script written: {story.get('missing', '')}")
  return story


def split_line(line: str) -> list[str]:
  """Split one narration into short finished lines without dropping words."""
  line = line.replace("...", "\u0964").replace("\u2026", "\u0964")
  parts: list[str] = []
  for sentence in re.split(r"(?<=[\u0964.?!])\s+", line.strip()):
    words = sentence.split()
    while len(words) > MAX_WORDS_PER_LINE:
      joiners = ("\u0914\u0930", "\u0915\u094d\u092f\u094b\u0902\u0915\u093f", "\u0932\u0947\u0915\u093f\u0928", "\u092a\u0930\u0902\u0924\u0941", "\u0907\u0938\u0932\u093f\u090f")
      cuts = [i for i in range(3, min(MAX_WORDS_PER_LINE, len(words) - 3) + 1)
              if words[i - 1].endswith(",") or words[i] in joiners]
      if not cuts:
        break  # keep the line whole rather than cut it mid-phrase
      parts.append(" ".join(words[:cuts[-1]]))
      words = words[cuts[-1]:]
    if words:
      parts.append(" ".join(words))
  # join neighbouring short parts, so there are no tiny scenes
  lines: list[str] = []
  for part in parts:
    if lines and len((lines[-1] + " " + part).split()) <= MAX_WORDS_PER_LINE:
      lines[-1] += " " + part
    else:
      lines.append(part)
  if lines and not lines[-1].rstrip("\"'\u201d\u2019").endswith(("\u0964", ".", "?", "!")):
    lines[-1] = lines[-1].rstrip(",;:- ") + "\u0964"
  return lines


def fix_lines(script: dict[str, Any]) -> dict[str, Any]:
  """Turn long narrations into several scenes. Needs no extra LLM call."""
  scenes: list[dict[str, Any]] = []
  for sc in script.get("scenes", []):
    lines = split_line(str(sc.get("narration", "")))
    total = sum(len(x.split()) for x in lines)
    seconds = float(sc.get("duration_sec", 8) or 8)
    for line in lines:
      share = max(2, round(seconds * len(line.split()) / total))
      scenes.append({**sc, "id": len(scenes) + 1, "narration": line,
                     "duration_sec": share})
  return {**script, "scenes": scenes}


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
    research: str,
    story: dict[str, Any],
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

  user_prompt = f"""Write a 50-70 second Hindi YouTube Shorts / Instagram Reels script in a warm, high-retention storytelling voice (direct dilemma/question hook, real scripture/temple facts, mid-story curiosity reset, emotional payoff, and bhakti/share CTA):

Topic: {topic_item.get("topic", "")}
Category: {topic_item.get("category", "")}
Summary: {topic_item.get("summary", "")}
Hook Idea: {topic_item.get("hook", "")}
Reference URL: {topic_item.get("source_url", "")}

Story (cover every event, in order):
{json.dumps(story, ensure_ascii=False)}

Research (this is the authority; ignore any topic, summary or hook claim it does not support):
{research}

Every narration must be a complete sentence of at most {MAX_WORDS_PER_LINE} words.

STRICT LANGUAGE & OMNIVOICE TTS RULES (very important):
- Write `hook`, every `scenes[].narration`, and `cta` DIRECTLY in pure, natural, spoken **Devanagari Hindi** (हिंदी). Do NOT use Roman/Hinglish or English letters inside narration, hook, or cta.
- Write any numbers in Hindi words (e.g., "दो", "तीन", "सात", not "2", "3", "7").
- Use clear, simple Hindi spellings with proper punctuation (`।`, `?`, `!`, `,`) so the voice model (OmniVoice) pronounces every word accurately without garbling.
- Keep `visual` in English (for video generation).
- Where it fits the climax or conflict naturally, you may include 1-2 short, dramatic character dialogues in Devanagari Hindi (in quotes) so the story feels alive, still keeping each line under {MAX_WORDS_PER_LINE} words.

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

Keep `hook`, every `scenes[].narration`, and `cta` in pure, natural, TTS-friendly **Devanagari Hindi** (zero Roman/English letters, numbers as Hindi words, proper `।`, `?`, `!` punctuation, max {MAX_WORDS_PER_LINE} words per sentence). Keep `visual` in English. Keep any dramatic short character dialogues in Devanagari Hindi intact.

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
  import llm_client

  if not llm_client.has_any_provider():
    print(
        "[error] Neither GROQ_API_KEY, MISTRAL_API_KEY, nor XAI_API_KEY is set in .env."
    )
    return 1
  api_url, api_key, model = resolve_llm_config()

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
  mythology_skill = load_skill("mythology-script-writer.md") + "\n\n" + load_skill("script-retention.md") + "\n\n" + load_skill("fact-check.md")
  architect_skill = load_skill("story-architect.md")

  written = 0
  for topic_item in targets:
    print(
        f"\n[info] Drafting script for topic #{topic_item.get('id')}: "
        f"{topic_item.get('topic')}"
    )
    research = fetch_research(topic_item)
    story = understand_story(topic_item, research)
    draft = draft_script(
        api_url=api_url,
        api_key=api_key,
        model=model,
        topic_item=topic_item,
        social_skill=social_skill,
        mythology_skill=mythology_skill,
        research=research,
        story=story,
    )
    print("[info] Running Story Architect self-check & polish...")
    time.sleep(60)  # let the free per-minute token limit reset
    try:
      polished = review_script_with_architect(
          api_url=api_url,
          api_key=api_key,
          model=model,
          topic_item=topic_item,
          draft=draft,
          mythology_skill=mythology_skill,
          architect_skill=architect_skill,
      )
    except (RuntimeError, ValueError) as exc:
      print(f"[warn] Review skipped, keeping the draft: {exc}")
      polished = draft
    validated = validate_script_schema(fix_lines(polished if polished.get("scenes") else draft))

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
