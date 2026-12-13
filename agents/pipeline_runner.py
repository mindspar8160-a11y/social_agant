"""
Master End-to-End Pipeline Runner (`pipeline_runner.py`).

Runs the complete automated workflow (for GitHub Actions or local cron):
  1. Manager Agent (`manager_agent.py`): analyze channel/trends -> `manager_brief.json`
  2. Research Agent (`search_agent.py`): curate unique topic -> `topic.json`
  3. Writer Agent (`writer_agent.py`): write Hindi narration script -> `script.json`
  4. Voice Agent (`voice_agent.py`): synthesize cloned Hindi audio -> `audio/`
  5. Director Agent (`director_agent.py`): generate scene prompts -> `prompts/`
  6. Kaggle H3 Runner (`kaggle_h3_runner.py`): render 720p/portrait video clips on Kaggle GPU
  7. Editor Agent (`editor_agent.py`): VFX grading, xfade, SFX, -14 LUFS -> `topic_<id>_final.mp4`
  8. Manager SEO (`manager_agent.generate_seo_metadata`): viral YouTube + Instagram titles/tags
  9. Upload (`youtube_agent.py` + `instagram_agent.py`) & Telegram summary (`bot_agent.py`)
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bot_agent
import director_agent
import editor_agent
import instagram_agent
import kaggle_h3_runner
import manager_agent
from paths import TOPIC_FILE, load_json_safe
import search_agent
import voice_agent
import writer_agent
import youtube_agent


def run_pipeline(
    channel_url: str = "",
    skip_upload: bool = False,
    dry_run: bool = False,
) -> int:
  """Execute the full 9-step Social Automation pipeline."""
  print("=== [1/9] Manager Agent: Channel & Trend Analysis ===")
  urls = [channel_url] if channel_url.strip() else []
  if manager_agent.run(channel_urls=urls, dispatch_research=False) != 0:
    return 1

  print("\n=== [2/9] Research Agent: Topic Curation ===")
  if search_agent.run(count=1, source_mode="all", dry_run=False) != 0:
    return 1

  topics = load_json_safe(TOPIC_FILE, default=[]) or []
  if not topics:
    raise RuntimeError("topic.json is empty after Research Agent.")
  topic_id = int(topics[-1]["id"])
  print(f"[pipeline] Active Topic ID: {topic_id} ({topics[-1].get('topic')})")

  print("\n=== [3/9] Writer Agent: Story Script ===")
  if writer_agent.run(topic_id=topic_id) != 0:
    return 1

  print("\n=== [4/9] Director Agent: Shot Prompts ===")
  if director_agent.run(topic_id=topic_id) != 0:
    return 1

  has_local_torch = False
  try:
    import torch  # noqa: F401
    has_local_torch = True
  except ImportError:
    has_local_torch = False

  if has_local_torch:
    print("\n=== [5/9] Voice Agent: Local OmniVoice ===")
    if voice_agent.run(topic_id=topic_id) != 0:
      return 1
    print("\n=== [6/9] Kaggle MiniMax H3: Video Generation ===")
    if kaggle_h3_runner.run(topic_id=topic_id, include_voice=False, dry_run=dry_run) != 0:
      return 1
  else:
    print("\n=== [5-6/9] Single Kaggle GPU Run: OmniVoice -> MiniMax H3 ===")
    if kaggle_h3_runner.run(topic_id=topic_id, include_voice=True, dry_run=dry_run) != 0:
      return 1

  if dry_run:
    print("[pipeline dry-run] Stopping before Editor & Upload.")
    return 0

  print("\n=== [7/9] Editor Agent: VFX + Transitions + SFX ===")
  if editor_agent.run(topic_id=topic_id, burn_captions=False) != 0:
    return 1

  print("\n=== [8/9] Manager Agent: Viral SEO Titles & Hashtags ===")
  seo = manager_agent.generate_seo_metadata(topic_id=topic_id)
  print(f"[seo] YouTube Title: {seo.get('youtube_title')}")

  if skip_upload:
    print("[pipeline] --skip-upload set; sending final video to Telegram only...")
  else:
    print("\n=== [9/9] Publishing & Sending Video to Telegram ===")

  import os
  yt_msg = "not configured (skipped)"
  ig_msg = "not configured (skipped)"

  if not skip_upload and os.environ.get("YT_REFRESH_TOKEN") and os.environ.get("YT_CLIENT_ID"):
    try:
      yt_res = youtube_agent.upload_video(topic_id=topic_id)
      yt_msg = yt_res.get("url") or yt_res.get("video_id") or "uploaded"
    except Exception as exc:
      yt_msg = f"ERROR: {exc}"
      print(f"[warn] YouTube upload failed: {exc}")

  if not skip_upload and os.environ.get("BUFFER_API_KEY"):
    try:
      ig_res = instagram_agent.publish_reel(topic_id=topic_id)
      ig_msg = str(ig_res.get("post") or ig_res.get("status"))
    except Exception as exc:
      ig_msg = f"ERROR: {exc}"
      print(f"[warn] Instagram upload failed: {exc}")

  try:
    bot_agent.send_topic_for_approval(topic_id)
    bot_agent.send_message(
        f"🚀 *Daily Automation Complete (Topic #{topic_id})*\n"
        f"🎬 *Title:* {seo.get('youtube_title', '')}\n"
        f"📺 *YouTube:* {yt_msg}\n"
        f"📸 *Instagram:* `{ig_msg}`"
    )
  except Exception as exc:
    print(f"[warn] Telegram notify failed: {exc}")

  return 0


def parse_args() -> argparse.Namespace:
  parser = argparse.ArgumentParser(description="Run full end-to-end Shorts automation pipeline.")
  parser.add_argument("--channel", default="", help="Optional YouTube channel URL for Manager Agent.")
  parser.add_argument("--skip-upload", action="store_true", help="Skip YouTube/Instagram publishing.")
  parser.add_argument("--dry-run", action="store_true", help="Run steps 1-5 and stage Kaggle without GPU push.")
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  sys.exit(run_pipeline(channel_url=args.channel, skip_upload=args.skip_upload, dry_run=args.dry_run))
