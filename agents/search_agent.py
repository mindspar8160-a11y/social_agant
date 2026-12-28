"""
Step 1: Indian Mythology Topic Generator using Wikipedia, Reddit, and Grok API.

Fetches candidate Indian mythology topics from Wikipedia and Reddit, checks
existing topics in `topic.json` to avoid duplicates, uses xAI's Grok API to
curate/generate a fresh unique topic, and saves it back to `topic.json`.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import random
import re
import sys
import time
from typing import Any
from urllib.parse import quote

from dotenv import load_dotenv
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from paths import PROJECT_ROOT, TOPIC_FILE, get_topic_dir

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

WIKIPEDIA_API_URL = "https://en.wikipedia.org/w/api.php"
WIKIPEDIA_CATEGORIES = [
    "Category:Hindu_mythology",
    "Category:Characters_in_the_Mahabharata",
    "Category:Characters_in_the_Ramayana",
    "Category:Hindu_deities",
    "Category:Puranas",
    "Category:Avatars_of_Vishnu",
]

REDDIT_SUBREDDITS = [
    "IndianMythology",
    "HinduMythology",
    "hinduism",
    "mythology",
]

HTTP_HEADERS = {
    "User-Agent": (
        "SocialAutomationTopicBot/1.0 "
        "(https://github.com/mindspar8160-a11y/social_agant; "
        "IndianMythology Step1)"
    )
}


def normalize_title(title: str) -> str:
  """Normalize a topic title for reliable duplicate detection."""
  cleaned = re.sub(r"[^a-z0-9\s]", "", title.lower())
  return re.sub(r"\s+", " ", cleaned).strip()


def load_topics(path: Path = TOPIC_FILE) -> list[dict[str, Any]]:
  """Load existing topics from topic.json, or return an empty list."""
  if not path.exists():
    return []
  raw = path.read_text(encoding="utf-8").strip()
  if not raw:
    return []
  data = json.loads(raw)
  if not isinstance(data, list):
    raise ValueError(f"{path.name} must contain a JSON array.")
  return data


def save_topics(topics: list[dict[str, Any]], path: Path = TOPIC_FILE) -> None:
  """Save the topics list to topic.json with pretty formatting."""
  path.write_text(
      json.dumps(topics, indent=2, ensure_ascii=False) + "\n",
      encoding="utf-8",
  )


def is_duplicate(
    candidate_title: str, existing_topics: list[dict[str, Any]]
) -> bool:
  """Return True if candidate_title matches any existing topic."""
  norm_candidate = normalize_title(candidate_title)
  if not norm_candidate:
    return True
  existing_normalized = {
      normalize_title(str(item.get("topic", ""))) for item in existing_topics
  }
  return norm_candidate in existing_normalized


def fetch_wikipedia_candidates(
    limit: int = 15, existing_topics: list[dict[str, Any]] | None = None
) -> list[dict[str, str]]:
  """Fetch Indian mythology page titles from Wikipedia categories."""
  categories = list(WIKIPEDIA_CATEGORIES)
  random.shuffle(categories)
  fetch_limit = max(30, limit * 2)
  candidates: list[dict[str, str]] = []
  seen_titles: set[str] = set()
  min_categories = min(2, len(categories))

  for idx, category in enumerate(categories):
    try:
      query = wiki_get(
          list="categorymembers",
          cmtitle=category,
          cmlimit=str(fetch_limit),
          cmtype="page",
      )
      members = query.get("categorymembers", [])
      for member in members:
        title = member.get("title", "").strip()
        if not title or title.startswith(("List of ", "Category:", "Template:")):
          continue
        norm = normalize_title(title)
        if not norm or norm in seen_titles:
          continue
        if existing_topics and is_duplicate(title, existing_topics):
          continue
        seen_titles.add(norm)
        wiki_page_url = wiki_url(title)
        candidates.append({
            "title": title,
            "source": "wikipedia",
            "url": wiki_page_url,
        })
    except requests.RequestException as exc:
      print(f"[warn] Wikipedia fetch failed for {category}: {exc}")

    if idx + 1 >= min_categories and len(candidates) >= limit:
      break

  random.shuffle(candidates)
  return candidates[:limit]


def fetch_reddit_candidates(limit: int = 10) -> list[dict[str, str]]:
  """Fetch recent post titles from Indian mythology related subreddits."""
  subreddits = random.sample(
      REDDIT_SUBREDDITS, k=min(2, len(REDDIT_SUBREDDITS))
  )
  candidates: list[dict[str, str]] = []

  for sub in subreddits:
    url = f"https://www.reddit.com/r/{sub}/hot.json?limit=15"
    try:
      resp = requests.get(url, headers=HTTP_HEADERS, timeout=10)
      resp.raise_for_status()
      posts = resp.json().get("data", {}).get("children", [])
      for post in posts:
        data = post.get("data", {})
        if data.get("stickied"):
          continue
        title = (data.get("title") or "").strip()
        permalink = data.get("permalink", "")
        if not title:
          continue
        candidates.append({
            "title": title,
            "source": "reddit",
            "url": f"https://www.reddit.com{permalink}" if permalink else "",
        })
    except requests.RequestException as exc:
      print(f"[warn] Reddit fetch failed for r/{sub}: {exc}")

  random.shuffle(candidates)
  return candidates[:limit]


def gather_fresh_candidates(
    source_mode: str, existing_topics: list[dict[str, Any]]
) -> list[dict[str, str]]:
  """Collect candidate topics from selected sources, excluding existing ones."""
  raw_candidates: list[dict[str, str]] = []
  if source_mode in ("all", "wikipedia"):
    raw_candidates.extend(fetch_wikipedia_candidates(existing_topics=existing_topics))
  if source_mode in ("all", "reddit"):
    raw_candidates.extend(fetch_reddit_candidates())

  fresh: list[dict[str, str]] = []
  seen: set[str] = set()
  for item in raw_candidates:
    norm = normalize_title(item["title"])
    if not norm or norm in seen:
      continue
    if is_duplicate(item["title"], existing_topics):
      continue
    seen.add(norm)
    fresh.append(item)

  return fresh


def extract_json_object(text: str) -> dict[str, Any]:
  """Parse a JSON object from Grok output, handling optional markdown fences."""
  cleaned = text.strip()
  if cleaned.startswith("```"):
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
  return json.loads(cleaned)


ARTICLE_CACHE: dict[tuple[str, ...], list[dict[str, str]]] = {}


def wiki_get(**params: Any) -> dict[str, Any]:
  """One Wikipedia API call. Waits and retries when Wikipedia says 429."""
  last: Exception | None = None
  for attempt in range(1, 5):
    try:
      resp = requests.get(
          WIKIPEDIA_API_URL, params={"action": "query", "format": "json", **params},
          headers=HTTP_HEADERS, timeout=20)
      if resp.status_code == 429:
        time.sleep(min(30, float(resp.headers.get("Retry-After") or 0) or 5 * attempt))
        continue
      resp.raise_for_status()
      return resp.json()["query"]
    except (requests.RequestException, KeyError, ValueError) as exc:
      last = exc
      time.sleep(2 * attempt)
  raise requests.RequestException(f"Wikipedia failed: {last}")


def wiki_url(title: str) -> str:
  return "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_"), safe="_()")


def _wanted_search_queries(wanted: str) -> list[str]:
  """Build fallback Wikipedia search queries from a decorative manager topic title."""
  cleaned = re.sub(r"\s+", " ", wanted).strip()
  if not cleaned:
    return []
  queries: list[str] = [cleaned]
  prefix = re.split(r"\s*[–—:]\s*|\s+-\s+", cleaned, maxsplit=1)[0].strip()
  if prefix and prefix not in queries:
    queries.append(prefix)
  words = prefix.split()
  if len(words) > 3:
    short = " ".join(words[:3])
    if short not in queries:
      queries.append(short)
  return queries


def load_articles(candidates: list[dict[str, str]], wanted: str = "") -> list[dict[str, str]]:
  """Get the intro text of up to 5 articles using ONE Wikipedia request.

  `wanted` is the manager's recommended topic; its article goes first."""
  titles = [c["title"] for c in candidates if c["source"] == "wikipedia"][:19]
  key = (wanted, *titles)
  if key in ARTICLE_CACHE:
    return ARTICLE_CACHE[key]
  urls = {c["title"]: c["url"] for c in candidates if c["source"] == "wikipedia"}
  try:
    for q in _wanted_search_queries(wanted):
      hits = wiki_get(list="search", srsearch=q, srlimit=1)["search"]
      if hits:
        hit_title = hits[0]["title"]
        if hit_title not in titles:
          titles.insert(0, hit_title)
          urls[hit_title] = wiki_url(hit_title)
        else:
          titles.insert(0, titles.pop(titles.index(hit_title)))
        break
    if not titles:
      return []
    pages = wiki_get(prop="extracts", exintro=1, explaintext=1, exlimit="max",
                     titles="|".join(titles))["pages"]
  except requests.RequestException as exc:
    print(f"[warn] Article fetch failed: {exc}")
    return []
  by_title = {pg.get("title"): pg.get("extract", "") for pg in pages.values()}
  articles = [
      {"title": t, "url": urls[t], "source": "wikipedia", "text": by_title[t][:1200]}
      for t in titles if len(by_title.get(t, "")) >= 400
  ][:5]
  if articles:
    ARTICLE_CACHE[key] = articles
  return articles


def generate_topic_with_grok(
    api_url: str,
    api_key: str,
    model: str,
    existing_topics: list[dict[str, Any]],
    candidates: list[dict[str, str]],
) -> dict[str, Any]:
  """Call Grok API to select/create 1 unique Indian mythology topic."""
  existing_titles = [
      str(t.get("topic", "")).strip() for t in existing_topics if t.get("topic")
  ]
  recent_existing = existing_titles[-100:]

  existing_lines = (
      "\n".join(f"- {t}" for t in recent_existing)
      if recent_existing
      else "(none yet)"
  )

  brief_path = BASE_DIR / "manager_brief.json"
  manager_section = ""
  wanted = ""
  if brief_path.exists():
    try:
      brief = json.loads(brief_path.read_text(encoding="utf-8"))
      wanted = str(brief.get("recommended_topic", "")).strip()
      manager_section = (
          f"\nManager Agent Growth Directive (PRIORITIZE THIS):\n"
          f"- Recommended Category: {brief.get('recommended_category', '')}\n"
          f"- Recommended Topic: {brief.get('recommended_topic', '')}\n"
          f"- Growth Hook Angle: {brief.get('growth_hook', '')}\n"
          f"- Directive: {brief.get('research_directive', '')}\n"
      )
    except Exception:
      manager_section = ""

  articles = load_articles(candidates, wanted)
  if not articles:
    raise ValueError("No Wikipedia article with enough story text. Run again.")
  candidate_lines = "\n\n".join(
      f"ARTICLE {i}: {c['title']}\n{c['text']}"
      for i, c in enumerate(articles, start=1)
  )

  system_prompt = (
      "You are an expert researcher in Indian mythology (Hindu epics like "
      "Mahabharata & Ramayana, Puranas, Vedas, Upanishads, deities, avatars, "
      "and lesser-known legends). You curate compelling, accurate, and unique "
      "topics for social media storytelling. Always respond with valid JSON only."
  )

  user_prompt = f"""Pick or create ONE fresh, fascinating Indian mythology topic that is NOT in the already-used list.
{manager_section}
Already-used topics (DO NOT repeat or closely rephrase any of these):
{existing_lines}

Articles:
{candidate_lines}

Choose ONE article that contains a story. Take the topic, summary and hook only
from that article's text.

Accuracy rules: use only well-known stories found in the epics or Puranas. Never
invent events, "hidden verses" or secret versions. The title and hook must match
the real story.

Return ONLY a JSON object with these exact keys:
{{
  "topic": "Clear, engaging topic title",
  "category": "e.g. Mahabharata | Ramayana | Puranas | Vedic | Deities | Legends",
  "summary": "2-3 sentence accurate summary of the mythological story or concept.",
  "hook": "1-sentence intriguing hook for social media content.",
  "article_no": 1
}}"""

  import llm_client
  content = llm_client.chat_completion(
      messages=[
          {"role": "system", "content": system_prompt},
          {"role": "user", "content": user_prompt},
      ],
      temperature=0.4,
      timeout=30,
  )
  result = extract_json_object(content)

  if not result.get("topic"):
    raise ValueError("Grok response did not include a 'topic' field.")

  try:
    number = int(result.get("article_no") or 0)
  except (TypeError, ValueError):
    number = 0
  if not 1 <= number <= len(articles):
    raise ValueError("Model did not choose a listed article.")

  return {
      "id": len(existing_topics) + 1,
      "topic": str(result["topic"]).strip(),
      "category": str(result.get("category", "Indian Mythology")).strip(),
      "summary": str(result.get("summary", "")).strip(),
      "hook": str(result.get("hook", "")).strip(),
      "source": "wikipedia",
      "source_url": articles[number - 1]["url"],
      "created_at": datetime.now(timezone.utc).isoformat(),
  }


def run(count: int = 1, source_mode: str = "all", dry_run: bool = False) -> int:
  """Main execution flow for Step 1."""
  import llm_client

  if not llm_client.has_any_provider():
    print(
        "[error] Neither GROQ_API_KEY, MISTRAL_API_KEY, nor XAI_API_KEY is set in .env."
    )
    return 1
  api_url, api_key, model = resolve_llm_config()

  existing_topics = load_topics(TOPIC_FILE)
  print(
      f"[info] Loaded {len(existing_topics)} existing topic(s) from"
      f" {TOPIC_FILE.name}."
  )

  candidates = gather_fresh_candidates(source_mode, existing_topics)
  print(f"[info] Found {len(candidates)} fresh candidate(s) from sources.")

  added = 0
  max_attempts = 5
  for _ in range(count):
    new_topic = None
    attempt_candidates = list(candidates)
    for attempt in range(1, max_attempts + 1):
      try:
        candidate_entry = generate_topic_with_grok(
            api_url=api_url,
            api_key=api_key,
            model=model,
            existing_topics=existing_topics,
            candidates=attempt_candidates,
        )
      except ValueError as exc:
        print(f"[warn] Attempt {attempt}: {exc} Retrying...")
        if "No Wikipedia article" in str(exc) or not attempt_candidates:
          attempt_candidates = fetch_wikipedia_candidates(
              existing_topics=existing_topics
          )
        else:
          random.shuffle(attempt_candidates)
        continue
      if not is_duplicate(candidate_entry["topic"], existing_topics):
        new_topic = candidate_entry
        break
      dup_norm = normalize_title(candidate_entry["topic"])
      attempt_candidates = [
          c for c in attempt_candidates
          if normalize_title(c.get("title", "")) not in dup_norm
      ]
      random.shuffle(attempt_candidates)
      print(
          f"[warn] Attempt {attempt}: Grok returned duplicate topic "
          f"'{candidate_entry['topic']}'. Retrying with fresh candidates..."
      )

    if new_topic is None:
      print(
          f"[error] Could not generate a unique topic after {max_attempts} attempts."
      )
      return 1

    existing_topics.append(new_topic)
    added += 1
    if not dry_run:
      tdir = get_topic_dir(new_topic["id"], new_topic["created_at"])
      (tdir / "topic.json").write_text(
          json.dumps(new_topic, indent=2, ensure_ascii=False) + "\n",
          encoding="utf-8",
      )
    print("\n[new topic]")
    print(json.dumps(new_topic, indent=2, ensure_ascii=False))

  if dry_run:
    print("\n[dry-run] Skipped saving to topic.json.")
  else:
    save_topics(existing_topics, TOPIC_FILE)
    print(
        f"\n[saved] Added {added} new topic(s) to {TOPIC_FILE.name} "
        f"(total: {len(existing_topics)})."
    )
  return 0


def parse_args() -> argparse.Namespace:
  """Parse command-line arguments."""
  parser = argparse.ArgumentParser(
      description=(
          "Step 1: Fetch/generate a unique Indian mythology topic and save to"
          " topic.json."
      )
  )
  parser.add_argument(
      "--count",
      type=int,
      default=1,
      help="Number of new unique topics to generate (default: 1).",
  )
  parser.add_argument(
      "--source",
      choices=["all", "wikipedia", "reddit", "grok"],
      default="all",
      help="Source to pull candidate leads from (default: all).",
  )
  parser.add_argument(
      "--dry-run",
      action="store_true",
      help="Preview generated topic without modifying topic.json.",
  )
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  sys.exit(
      run(count=max(1, args.count), source_mode=args.source, dry_run=args.dry_run)
  )
