"""
Manager Agent (`manager_agent.py`).

Monitors social media channels ($0 via yt-dlp + public trend feeds, plus
Parallel MCP when invoked by an AI agent) to identify high-growth content
patterns, writes `manager_brief.json`, and optionally dispatches the Research
Agent (`search_agent.py`) to curate the next viral topic into `topic.json`.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from paths import PROJECT_ROOT, TOPIC_FILE, get_topic_dir, get_topic_record, load_json_safe
import analytics
import search_agent

MANAGER_BRIEF_FILE = PROJECT_ROOT / "manager_brief.json"
CHANNELS_CONFIG_FILE = PROJECT_ROOT / "social_channels.json"


def fetch_youtube_channel_stats(channel_url: str, limit: int = 20) -> list[dict[str, Any]]:
  """Fetch recent videos/Shorts metadata from a YouTube channel using yt-dlp ($0)."""
  cmd = [
      "yt-dlp",
      "--flat-playlist",
      "--dump-single-json",
      "--playlist-end",
      str(limit),
      "--no-warnings",
      channel_url,
  ]
  try:
    raw = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=45)
    data = json.loads(raw)
  except Exception as exc:
    print(f"[warn] yt-dlp channel fetch skipped for {channel_url}: {exc}")
    return []

  videos: list[dict[str, Any]] = []
  for entry in data.get("entries", []) or []:
    if not isinstance(entry, dict):
      continue
    videos.append({
        "title": str(entry.get("title") or "").strip(),
        "views": int(entry.get("view_count") or 0),
        "duration_sec": float(entry.get("duration") or 0.0),
        "url": str(entry.get("url") or entry.get("webpage_url") or ""),
    })
  videos.sort(key=lambda x: x["views"], reverse=True)
  return videos


def fetch_trending_mythology_signals(limit: int = 12) -> list[dict[str, str]]:
  """Fetch public Reddit + Wikipedia trend signals for Indian mythology."""
  signals: list[dict[str, str]] = []
  for sub in ("IndianMythology", "HinduMythology"):
    try:
      resp = requests.get(
          f"https://www.reddit.com/r/{sub}/hot.json?limit=8",
          headers=search_agent.HTTP_HEADERS,
          timeout=10,
      )
      if resp.status_code != 200:
        continue
      for child in resp.json().get("data", {}).get("children", []):
        post = child.get("data", {})
        title = str(post.get("title") or "").strip()
        if title:
          signals.append({
              "source": f"r/{sub}",
              "title": title,
              "score": str(post.get("score") or 0),
          })
    except Exception:
      continue
  return signals[:limit]


def build_manager_brief(
    channel_videos: list[dict[str, Any]],
    trend_signals: list[dict[str, str]],
    existing_topics: list[dict[str, Any]],
    focus_note: str = "",
    instagram_lines: str = "",
) -> dict[str, Any]:
  """Ask the LLM (Groq/Mistral/xAI) to act as Growth Manager and create a brief for Research Agent."""

  used_titles = [str(t.get("topic", "")).strip() for t in existing_topics if t.get("topic")]
  top_videos = sorted(channel_videos, key=lambda v: v.get("views", 0), reverse=True)
  if len(top_videos) > 10:
    top_videos = top_videos[:7] + top_videos[-3:]
  video_lines = (
      "\n".join(
          f"- {v['title']} (" + ", ".join(f"{k}={x}" for k, x in v.items() if k != "title") + ")"
          for v in top_videos
      )
      if top_videos
      else "(no channel URL provided yet — optimize for high-retention Indian Mythology Shorts)"
  )
  trend_lines = (
      "\n".join(f"- [{s['source']} | score={s['score']}] {s['title']}" for s in trend_signals)
      if trend_signals
      else "(no external trend signals fetched)"
  )
  used_lines = "\n".join(f"- {t}" for t in used_titles[-50:]) or "(none)"

  system_prompt = (
      "You are the Manager Agent for an Indian Mythology YouTube Shorts & Instagram Reels channel. "
      "You analyze channel performance and live trends to decide WHICH topic and hook angle will maximize "
      "views, watch-time, and shares, then write a crisp directive for the Research Agent. "
      "Always respond with valid JSON only."
  )
  skill_file = PROJECT_ROOT / "skills" / "manager-growth.md"
  if skill_file.exists():
    system_prompt += "\n\n" + skill_file.read_text(encoding="utf-8")

  user_prompt = f"""Analyze the channel data and trend signals below and output a growth brief for the Research Agent.

Top / Recent Channel Videos:
{video_lines}

Instagram Posts (from Buffer):
{instagram_lines or "(no data)"}

Live Mythology Trend Signals:
{trend_lines}

Already Covered Topics (DO NOT repeat these):
{used_lines}

Extra User Focus: {focus_note or 'Maximize Shorts retention, curiosity gap, and visual drama.'}

Return ONLY a JSON object with these exact keys:
{{
  "winning_patterns": ["2-4 short bullets on what hooks/themes drive growth"],
  "recommended_category": "Deities | Mahabharata | Ramayana | Puranas | Legends | Vedic",
  "recommended_topic": "Specific, high-curiosity Indian mythology topic not in Already Covered Topics",
  "growth_hook": "1 punchy Hindi/English hook angle for the first 3 seconds",
  "target_duration_sec": 60,
  "research_directive": "Clear 2-sentence instruction telling the Research Agent what angle and facts to prioritize"
}}"""

  import llm_client
  content = llm_client.chat_completion(
      messages=[
          {"role": "system", "content": system_prompt},
          {"role": "user", "content": user_prompt},
      ],
      temperature=0.7,
      timeout=30,
  )
  brief = search_agent.extract_json_object(content)
  brief["generated_at"] = datetime.now(timezone.utc).isoformat()
  brief["analyzed_videos_count"] = len(channel_videos)
  brief["analyzed_trends_count"] = len(trend_signals)
  return brief


def run(
    channel_urls: list[str] | None = None,
    focus_note: str = "",
    dispatch_research: bool = False,
) -> int:
  """Analyze social channels/trends, save manager_brief.json, and optionally run search_agent."""
  urls = list(channel_urls or [])
  if not urls and CHANNELS_CONFIG_FILE.exists():
    cfg = load_json_safe(CHANNELS_CONFIG_FILE, default={}) or {}
    urls = [u for u in cfg.get("youtube_channels", []) if isinstance(u, str) and u.strip()]

  env_yt = os.environ.get("YOUTUBE", "").strip()
  if env_yt and env_yt not in urls:
    urls.append(env_yt)
  env_ig = os.environ.get("INSTAGRAM", "").strip()

  channel_videos: list[dict[str, Any]] = analytics.youtube_videos()
  # yt-dlp is only the fallback when the YouTube API gave nothing
  for u in ([] if channel_videos else urls):
    print(f"[manager] Fetching channel metrics via yt-dlp: {u}")
    channel_videos.extend(fetch_youtube_channel_stats(u))

  ig_note = f"Instagram handle/URL: {env_ig}" if env_ig else ""
  combined_focus = f"{focus_note} {ig_note}".strip()

  print("[manager] Fetching live Indian mythology trend signals...")
  trends = fetch_trending_mythology_signals()
  existing_topics = search_agent.load_topics(TOPIC_FILE)

  print("[manager] Generating growth brief for Research Agent...")
  brief = build_manager_brief(
      channel_videos=channel_videos,
      trend_signals=trends,
      existing_topics=existing_topics,
      focus_note=combined_focus,
      instagram_lines=analytics.instagram_summary(),
  )
  MANAGER_BRIEF_FILE.write_text(
      json.dumps(brief, indent=2, ensure_ascii=False) + "\n",
      encoding="utf-8",
  )
  print(f"[saved] Manager brief -> {MANAGER_BRIEF_FILE}")
  print(json.dumps(brief, indent=2, ensure_ascii=False))

  if dispatch_research:
    print("\n[manager] Dispatching Research Agent (search_agent.py)...")
    return search_agent.run(count=1, source_mode="all", dry_run=False)
  return 0


def generate_seo_metadata(topic_id: int) -> dict[str, Any]:
  """Generate viral YouTube Shorts & Instagram Reels title, description, and hashtags."""
  tdir = get_topic_dir(topic_id)
  rec = get_topic_record(topic_id) or {}
  script = load_json_safe(tdir / "script.json", default={}) or {}
  brief = load_json_safe(MANAGER_BRIEF_FILE, default={}) or {}

  topic_title = str(script.get("title") or rec.get("topic") or f"Topic #{topic_id}").strip()
  hook = str(rec.get("hook") or brief.get("growth_hook") or "").strip()
  summary = str(rec.get("summary") or "").strip()
  cat = str(rec.get("category") or "Mythology").strip()

  seo: dict[str, Any] = {}
  prompt = f"""Create viral, high-CTR YouTube Shorts and Instagram Reels metadata for this Indian Mythology video.
Topic: {topic_title}
Category: {cat}
Hook: {hook}
Summary: {summary}
Channel Winning Patterns: {brief.get('winning_patterns', [])}

Rules:
- `short_title`: Short punchy title under 60 chars (great for Instagram cover/first line).
- `hashtags`: Array of 12-18 high-reach hashtags starting with `#` (e.g. "#SanatanDharma", "#IndianMythology", "#HinduMythology", "#BhaktiReels", "#ViralReels", "#TrendingReels", "#HindiStory", "#MythologyFacts", "#{cat.replace(' ', '')}", plus deity/character tags).
- `instagram_song`: Best matching popular/trending devotional or cinematic Hindi song/audio to search in Instagram "Add Audio" (e.g. "Shiv Tandav Stotram", "Achyutam Keshavam", "Har Har Shambhu", "Shri Ram Chandra Kripalu", "Namo Namo", or epic flute/tabla BGM matching this story's deity and mood).
- `youtube_title`: High-curiosity Hindi+English title under 90 chars (e.g. a bold question or shocking secret + 1 emoji + `#Shorts`).
- `youtube_description`: 2 punchy curiosity lines + 1 comment CTA ("Comment Har Har Mahadev / Jai Shri Ram / Radhe Radhe" matching the deity) + 6 high-reach hashtags.
- `youtube_tags`: 10-12 searchable tags mixing Hindi/English mythology terms (e.g. Shorts, IndianMythology, SanatanDharma, HinduMythology, Puranas, HindiStories, {cat}, plus the deity/character name).
- `instagram_caption`: Scroll-stopping hook line + 2 short story tease lines + 1 save/share CTA + the hashtags.

Return ONLY valid JSON with these exact keys:
{{
  "short_title": "",
  "hashtags": [],
  "instagram_song": "",
  "youtube_title": "",
  "youtube_description": "",
  "youtube_tags": [],
  "instagram_caption": ""
}}"""
  try:
    import llm_client
    content = llm_client.chat_completion(
        messages=[
            {"role": "system", "content": "You are a YouTube Shorts & Instagram Reels growth SEO expert. Return JSON only."},
            {"role": "user", "content": prompt},
        ],
        temperature=0.75,
        timeout=30,
    )
    seo = search_agent.extract_json_object(content)
  except Exception as exc:
    print(f"[warn] Manager SEO LLM fallback: {exc}")

  cat_tag = cat.replace(" ", "")
  default_hashtags = [
      "#SanatanDharma", "#IndianMythology", "#HinduMythology", f"#{cat_tag}",
      "#BhaktiReels", "#MythologyFacts", "#HindiStory", "#ViralReels",
      "#TrendingReels", "#ReelsIndia", "#AncientIndia", "#DevotionalReels",
  ]
  if not seo.get("short_title"):
    seo["short_title"] = topic_title[:58]
  if not seo.get("hashtags") or not isinstance(seo.get("hashtags"), list):
    seo["hashtags"] = default_hashtags
  if not seo.get("instagram_song"):
    seo["instagram_song"] = "Epic Indian Flute / Shiv Tandav / Devotional Instrumental (Trending)"
  if not seo.get("youtube_title"):
    seo["youtube_title"] = f"{topic_title[:80]} 🔥 #Shorts"
  if not seo.get("youtube_description"):
    seo["youtube_description"] = (
        f"{hook}\n\n{summary}\n\n"
        f"#SanatanDharma #IndianMythology #HinduMythology #{cat_tag} #HindiStories #Shorts"
    )
  if not seo.get("youtube_tags"):
    seo["youtube_tags"] = [
        "Shorts", "IndianMythology", "SanatanDharma", "HinduMythology",
        "Puranas", "HindiStories", "MythologyFacts", cat,
    ]
  if not seo.get("instagram_caption"):
    tags_str = " ".join(str(t) for t in seo["hashtags"])
    seo["instagram_caption"] = (
        f"{seo['short_title']} 🔥\n\n{hook}\n\n"
        f"Save & share with someone who loves Sanatan stories! 🙏\n\n"
        f"{tags_str}"
    )

  (tdir / "seo_meta.json").write_text(json.dumps(seo, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
  return seo


def parse_args() -> argparse.Namespace:
  """Parse command-line arguments."""
  parser = argparse.ArgumentParser(
      description="Manager Agent: monitor social media & brief Research Agent."
  )
  parser.add_argument(
      "--channel",
      action="append",
      default=[],
      help="YouTube channel/Shorts URL to analyze (can be passed multiple times).",
  )
  parser.add_argument(
      "--focus",
      default="",
      help="Optional growth focus note (e.g. 'Shiva mysteries' or 'high retention').",
  )
  parser.add_argument(
      "--dispatch",
      action="store_true",
      help="Immediately run Research Agent (search_agent.py) using the generated brief.",
  )
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  sys.exit(
      run(
          channel_urls=args.channel,
          focus_note=args.focus,
          dispatch_research=args.dispatch,
      )
  )
