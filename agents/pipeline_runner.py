"""
Master End-to-End Pipeline Runner (`pipeline_runner.py`).

Supports 3 modes:
  - `produce-batch`: Runs at 04:30 AM IST off-peak to render 2 videos (`morning` + `evening`),
    uploads them to GitHub Release `scheduled-queue`, sends Telegram previews, and cleans disk.
  - `publish-slot`: Runs at 09:00 AM IST (`morning`) and 06:00 PM IST (`evening`), fetches
    the slot video from `scheduled-queue`, uploads to YouTube + Instagram + Telegram, and deletes
    the temporary Release assets.
  - `single`: Legacy single-run produce + immediate publish/Telegram.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import shutil
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bot_agent
import director_agent
import editor_agent
import gpu_job_queue
import instagram_agent
import kaggle_h3_runner
import manager_agent
import modal_h3_runner
from paths import OUTPUT_ROOT, PROJECT_ROOT, TOPIC_FILE, get_topic_dir, load_json_safe
import release_queue
import scene_splitter
import search_agent
import voice_agent
import writer_agent
import youtube_agent

IST = timezone(timedelta(hours=5, minutes=30))


def _ist_now() -> datetime:
  return datetime.now(IST)


def _produce_one_video(channel_url: str = "", dry_run: bool = False) -> tuple[int, Path, dict]:
  """Run Manager -> Research -> Writer -> Director -> Kaggle -> Editor -> SEO."""
  print("=== [1/8] Manager Agent: Channel & Trend Analysis ===")
  urls = [channel_url] if channel_url.strip() else []
  if manager_agent.run(channel_urls=urls, dispatch_research=False) != 0:
    raise RuntimeError("Manager Agent failed")

  print("\n=== [2/8] Research Agent: Topic Curation ===")
  if search_agent.run(count=1, source_mode="all", dry_run=False) != 0:
    raise RuntimeError("Research Agent failed")

  topics = load_json_safe(TOPIC_FILE, default=[]) or []
  if not topics:
    raise RuntimeError("topic.json is empty after Research Agent.")
  topic_id = int(topics[-1]["id"])
  print(f"[pipeline] Active Topic ID: {topic_id} ({topics[-1].get('topic')})")

  print("\n=== [3/8] Writer Agent: Story Script ===")
  if writer_agent.run(topic_id=topic_id) != 0:
    raise RuntimeError("Writer Agent failed")

  # Split scenes longer than ~7s into shorter scenes (own audio + own video prompt each)
  _script_path = get_topic_dir(topic_id) / "script.json"
  if _script_path.exists():
    scene_splitter.split_script_file(_script_path)

  print("\n=== [4/8] Director Agent: Realistic Shot Prompts ===")
  if director_agent.run(topic_id=topic_id) != 0:
    raise RuntimeError("Director Agent failed")

  has_local_torch = False
  try:
    import torch
    has_local_torch = bool(torch.cuda.is_available())
  except Exception:
    has_local_torch = False

  def _run_remote_gpu(include_voice: bool) -> None:
    """Try Kaggle accounts [0..N-1] first, then fall back to Modal [N] if all fail/queue out."""
    try:
      if kaggle_h3_runner.run(topic_id=topic_id, include_voice=include_voice, dry_run=dry_run) == 0:
        return
    except Exception as exc:
      print(f"[warn] All Kaggle accounts failed/queued ({exc}); falling back to Modal GPU...")
      if modal_h3_runner.is_configured():
        if modal_h3_runner.run(topic_id=topic_id, include_voice=include_voice, dry_run=dry_run) == 0:
          return
      raise RuntimeError(f"All Kaggle accounts failed and Modal fallback failed/not configured: {exc}")

  if has_local_torch:
    print("\n=== [5/8] Voice Agent: Local OmniVoice ===")
    if voice_agent.run(topic_id=topic_id) != 0:
      raise RuntimeError("Voice Agent failed")
    print("\n=== [6/8] Remote GPU MiniMax H3 (Kaggle 3x -> Modal): Video Generation ===")
    _run_remote_gpu(include_voice=False)
  else:
    print("\n=== [5-6/8] Single Remote GPU Run (Kaggle 3x -> Modal): OmniVoice -> MiniMax H3 ===")
    _run_remote_gpu(include_voice=True)

  if dry_run:
    return topic_id, Path(), {}

  print("\n=== [7/8] Editor Agent: VFX + Transitions + SFX ===")
  if editor_agent.run(topic_id=topic_id, burn_captions=False) != 0:
    raise RuntimeError("Editor Agent failed")

  print("\n=== [8/8] Manager Agent: Viral SEO Titles & Hashtags ===")
  seo = manager_agent.generate_seo_metadata(topic_id=topic_id)
  mp4 = get_topic_dir(topic_id) / f"topic_{topic_id}_final.mp4"
  return topic_id, mp4, seo


def _publish_and_notify(topic_id: int, mp4: Path, seo: dict, skip_upload: bool = False) -> bool:
  """Upload to YouTube/Instagram (if secrets configured) and send video to Telegram.

  Returns True if all configured platform uploads succeeded (or were skipped).
  """
  tdir = get_topic_dir(topic_id)
  if seo:
    (tdir / "seo_meta.json").write_text(__import__("json").dumps(seo, indent=2, ensure_ascii=False), encoding="utf-8")

  yt_msg = "not configured (skipped)"
  ig_msg = "not configured (skipped)"
  all_uploads_ok = True

  if not skip_upload and os.environ.get("YT_REFRESH_TOKEN") and os.environ.get("YT_CLIENT_ID"):
    try:
      yt_res = youtube_agent.upload_video(topic_id=topic_id, video_path=str(mp4))
      yt_msg = yt_res.get("url") or yt_res.get("video_id") or "uploaded"
    except Exception as exc:
      all_uploads_ok = False
      yt_msg = f"ERROR: {exc}"
      print(f"[warn] YouTube upload failed: {exc}")

  if not skip_upload and os.environ.get("BUFFER_API_KEY"):
    try:
      ig_res = instagram_agent.publish_reel(topic_id=topic_id, video_path=str(mp4))
      ig_msg = str(ig_res.get("post") or ig_res.get("status"))
    except Exception as exc:
      all_uploads_ok = False
      ig_msg = f"ERROR: {exc}"
      print(f"[warn] Instagram upload failed: {exc}")

  try:
    bot_agent.send_topic_for_approval(topic_id)
    bot_agent.send_message(
        f"🚀 *Published / Ready (Topic #{topic_id})*\n"
        f"🎬 *Title:* {seo.get('youtube_title', '')}\n"
        f"📺 *YouTube:* {yt_msg}\n"
        f"📸 *Instagram:* `{ig_msg}`"
    )
  except Exception as exc:
    print(f"[warn] Telegram notify failed: {exc}")
  return all_uploads_ok


def run_produce_batch(channel_url: str = "", dry_run: bool = False, slot: str = "auto") -> int:
  """Produce one slot (or both when slot is auto) and queue it on GitHub Release."""
  date_str = _ist_now().strftime("%Y-%m-%d")
  slots = (slot,) if slot in ("morning", "evening") else ("morning", "evening")
  for slot in slots:
    print(f"\n================ PRODUCING {slot.upper()} SLOT ({date_str}) ================")
    try:
      topic_id, mp4, seo = _produce_one_video(channel_url=channel_url, dry_run=dry_run)
    except Exception as exc:
      print(f"[error] {slot} slot production failed: {exc}")
      try:
        bot_agent.send_message(f"❌ {slot.upper()} slot ({date_str}) production FAILED:\n{str(exc)[:900]}")
      except Exception as tg_exc:
        print(f"[warn] Telegram failure alert also failed: {tg_exc}")
      raise
    if dry_run:
      continue

    # Queue upload must never block the Telegram preview
    rel_info: dict = {}
    queue_err = ""
    try:
      rel_info = release_queue.upload_slot(slot=slot, date_str=date_str, topic_id=topic_id, mp4_path=mp4, seo_meta=seo)
      print(f"[queue] Uploaded {slot} slot -> {rel_info['mp4_url']}")
    except Exception as exc:
      queue_err = str(exc)
      print(f"[warn] Release queue upload failed: {exc}")

    try:
      bot_agent.send_topic_for_approval(topic_id)
    except Exception as exc:
      print(f"[warn] Telegram video send failed: {exc}")
    try:
      link = rel_info.get("mp4_url") or f"queue upload FAILED: {queue_err[:200]}"
      bot_agent.send_message(
          f"🎬 Preview Ready: {slot.upper()} Slot ({date_str})\n"
          f"📌 Topic #{topic_id}: {seo.get('youtube_title', '')}\n"
          f"🔗 Download: {link}\n"
          f"⏰ Auto-publish scheduled for {'09:00 AM' if slot == 'morning' else '06:00 PM'} IST."
      )
    except Exception as exc:
      print(f"[warn] Telegram preview failed: {exc}")

    if queue_err:
      raise RuntimeError(f"Release queue upload failed: {queue_err}")

    # Clean local output immediately after queueing so disk stays light
    shutil.rmtree(OUTPUT_ROOT, ignore_errors=True)
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
  return 0


def run_publish_slot(slot: str = "auto", skip_upload: bool = False) -> int:
  """Download queued slot video, publish to YouTube/Instagram/Telegram, and delete from Release."""
  now_ist = _ist_now()
  date_str = now_ist.strftime("%Y-%m-%d")
  target_slot = slot if slot in ("morning", "evening") else ("morning" if now_ist.hour < 14 else "evening")
  print(f"[publish] Fetching {date_str} '{target_slot}' slot from scheduled-queue...")

  tmp_dir = PROJECT_ROOT / "_queue_dl"
  shutil.rmtree(tmp_dir, ignore_errors=True)
  item = release_queue.fetch_slot(slot=target_slot, date_str=date_str, dest_dir=tmp_dir)
  if not item:
    print(f"[publish warn] No queued video found for {date_str} {target_slot}.")
    return 0

  seo = item["seo_meta"]
  topic_id = int(seo.get("topic_id") or 1)
  mp4_path = item["mp4_path"]

  # Place mp4 where bot_agent / youtube_agent can find it cleanly
  tdir = get_topic_dir(topic_id)
  final_local = tdir / f"topic_{topic_id}_final.mp4"
  shutil.copy2(mp4_path, final_local)

  upload_ok = _publish_and_notify(topic_id=topic_id, mp4=final_local, seo=seo, skip_upload=skip_upload)

  if upload_ok:
    print(f"[publish] Cleaning up {target_slot} assets from scheduled-queue Release...")
    release_queue.delete_assets(item["asset_ids"])
  else:
    print(f"[publish warn] Keeping {target_slot} assets in scheduled-queue Release because one or more uploads failed.")
  shutil.rmtree(tmp_dir, ignore_errors=True)
  shutil.rmtree(OUTPUT_ROOT, ignore_errors=True)
  return 0 if upload_ok else 1


def _prepare_topic_assets(channel_url: str = "") -> int:
  """Run CPU-only Steps 1-4 (Manager -> Research -> Writer -> Director) and return topic_id."""
  print("=== [1/4] Manager Agent: Channel & Trend Analysis ===")
  urls = [channel_url] if channel_url.strip() else []
  if manager_agent.run(channel_urls=urls, dispatch_research=False) != 0:
    raise RuntimeError("Manager Agent failed")

  print("\n=== [2/4] Research Agent: Topic Curation ===")
  if search_agent.run(count=1, source_mode="all", dry_run=False) != 0:
    raise RuntimeError("Research Agent failed")

  topics = load_json_safe(TOPIC_FILE, default=[]) or []
  if not topics:
    raise RuntimeError("topic.json is empty after Research Agent.")
  topic_id = int(topics[-1]["id"])
  print(f"[pipeline] Active Topic ID: {topic_id} ({topics[-1].get('topic')})")

  print("\n=== [3/4] Writer Agent: Story Script ===")
  if writer_agent.run(topic_id=topic_id) != 0:
    raise RuntimeError("Writer Agent failed")

  _script_path = get_topic_dir(topic_id) / "script.json"
  if _script_path.exists():
    scene_splitter.split_script_file(_script_path)

  print("\n=== [4/4] Director Agent: Realistic Shot Prompts ===")
  if director_agent.run(topic_id=topic_id) != 0:
    raise RuntimeError("Director Agent failed")
  return topic_id


def run_prepare_batch(channel_url: str = "", slot: str = "auto") -> int:
  """Prepare one slot (CPU-only Steps 1-4) and save it to `pending_jobs/` (no GPU call)."""
  date_str = _ist_now().strftime("%Y-%m-%d")
  slots = (slot,) if slot in ("morning", "evening") else ("morning", "evening")
  for s in slots:
    print(f"\n================ PREPARING {s.upper()} SLOT ({date_str}) — NO GPU ================")
    try:
      topic_id = _prepare_topic_assets(channel_url=channel_url)
      job_path = gpu_job_queue.enqueue_job(topic_id=topic_id, slot=s, date_str=date_str)
      print(f"[queue] Enqueued GPU job -> {job_path}")
    except Exception as exc:
      print(f"[error] {s} slot preparation failed: {exc}")
      try:
        bot_agent.send_message(f"❌ {s.upper()} slot ({date_str}) PREP FAILED:\n{str(exc)[:900]}")
      except Exception as tg_exc:
        print(f"[warn] Telegram failure alert also failed: {tg_exc}")
      raise
    shutil.rmtree(OUTPUT_ROOT, ignore_errors=True)
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
  return 0


def _finish_and_queue_video(topic_id: int, slot: str, date_str: str) -> None:
  """Run Editor -> SEO -> upload to scheduled-queue Release -> Telegram preview."""
  print("\n=== [7/8] Editor Agent: VFX + Transitions + SFX ===")
  if editor_agent.run(topic_id=topic_id, burn_captions=False) != 0:
    raise RuntimeError("Editor Agent failed")

  print("\n=== [8/8] Manager Agent: Viral SEO Titles & Hashtags ===")
  seo = manager_agent.generate_seo_metadata(topic_id=topic_id)
  mp4 = get_topic_dir(topic_id) / f"topic_{topic_id}_final.mp4"

  rel_info: dict = {}
  queue_err = ""
  try:
    rel_info = release_queue.upload_slot(slot=slot, date_str=date_str, topic_id=topic_id, mp4_path=mp4, seo_meta=seo)
    print(f"[queue] Uploaded {slot} slot -> {rel_info['mp4_url']}")
  except Exception as exc:
    queue_err = str(exc)
    print(f"[warn] Release queue upload failed: {exc}")

  try:
    bot_agent.send_topic_for_approval(topic_id)
  except Exception as exc:
    print(f"[warn] Telegram video send failed: {exc}")
  try:
    bot_agent.send_topic_json(topic_id, seo_meta=seo, download_url=rel_info.get("mp4_url", ""))
    print(f"[telegram] Sent topic_{topic_id}_meta.json")
  except Exception as exc:
    print(f"[warn] Telegram JSON send failed: {exc}")
  try:
    link = rel_info.get("mp4_url") or f"queue upload FAILED: {queue_err[:200]}"
    bot_agent.send_message(
        f"🎬 Preview Ready: {slot.upper()} Slot ({date_str})\n"
        f"📌 Topic #{topic_id}: {seo.get('short_title') or seo.get('youtube_title', '')}\n"
        f"🎵 IG Song: {seo.get('instagram_song', '')}\n"
        f"🔗 Download (full HD): {link}\n"
        f"⏰ Auto-publish scheduled for {'09:00 AM' if slot == 'morning' else '06:00 PM'} IST."
    )
  except Exception as exc:
    print(f"[warn] Telegram preview failed: {exc}")

  if queue_err:
    raise RuntimeError(f"Release queue upload failed: {queue_err}")


def run_render_pending(max_minutes: int = 300, retry_sleep_sec: int = 180) -> int:
  """Render pending GPU jobs from `pending_jobs/`, retrying Kaggle accounts until GPU is free.

  Never fails the workflow when all 3 Kaggle accounts are QUEUED or ERROR — it keeps
  retrying in a loop until `max_minutes` elapses, then exits 0 so the next scheduled
  cycle automatically resumes the same pending job.
  """
  deadline = time.time() + max(10, max_minutes) * 60
  jobs = gpu_job_queue.list_pending_jobs()
  if not jobs:
    print("[gpu-worker] No pending jobs in pending_jobs/. Exiting cleanly.")
    return 0

  print(f"[gpu-worker] Found {len(jobs)} pending job(s): {[p.name for p in jobs]}")
  for job_path in jobs:
    job = gpu_job_queue.load_and_stage_job(job_path)
    topic_id = int(job["topic_id"])
    slot = str(job.get("slot") or "evening")
    date_str = str(job.get("date") or _ist_now().strftime("%Y-%m-%d"))
    round_no = 0
    rendered = False

    while time.time() < deadline:
      round_no += 1
      print(f"\n[gpu-worker] === Round {round_no} for {job_path.name} (Topic #{topic_id}, {slot}) ===")
      try:
        if kaggle_h3_runner.run(topic_id=topic_id, include_voice=True, dry_run=False) == 0:
          rendered = True
          break
      except Exception as exc:
        print(f"[gpu-worker warn] Round {round_no} failed across all Kaggle accounts ({exc}).")

      # Optional Modal fallback only if explicitly enabled by env var
      if os.environ.get("ENABLE_MODAL_FALLBACK", "").strip().lower() in ("1", "true", "yes"):
        if modal_h3_runner.is_configured():
          try:
            if modal_h3_runner.run(topic_id=topic_id, include_voice=True, dry_run=False) == 0:
              rendered = True
              break
          except Exception as m_exc:
            print(f"[gpu-worker warn] Modal fallback also failed ({m_exc}).")

      remaining = int(deadline - time.time())
      if remaining <= 0:
        break
      sleep_for = min(retry_sleep_sec, remaining)
      print(f"[gpu-worker] Retrying all 3 Kaggle accounts in {sleep_for}s ({remaining // 60}m left in window)...")
      time.sleep(sleep_for)

    if not rendered:
      print(f"[gpu-worker] Time window ({max_minutes}m) reached; keeping {job_path.name} for next cycle.")
      return 0

    _finish_and_queue_video(topic_id=topic_id, slot=slot, date_str=date_str)
    gpu_job_queue.mark_job_done(job_path)
    print(f"[gpu-worker] Completed and removed {job_path.name}!")
    shutil.rmtree(OUTPUT_ROOT, ignore_errors=True)
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
  return 0


def run_pipeline(
    mode: str = "single",
    slot: str = "auto",
    channel_url: str = "",
    skip_upload: bool = False,
    dry_run: bool = False,
    max_minutes: int = 300,
    retry_sleep_sec: int = 180,
) -> int:
  if mode == "prepare-batch":
    return run_prepare_batch(channel_url=channel_url, slot=slot)
  if mode == "render-pending":
    return run_render_pending(max_minutes=max_minutes, retry_sleep_sec=retry_sleep_sec)
  if mode == "produce-batch":
    return run_produce_batch(channel_url=channel_url, dry_run=dry_run, slot=slot)
  if mode == "publish-slot":
    return run_publish_slot(slot=slot, skip_upload=skip_upload)

  topic_id, mp4, seo = _produce_one_video(channel_url=channel_url, dry_run=dry_run)
  if dry_run:
    return 0
  _publish_and_notify(topic_id=topic_id, mp4=mp4, seo=seo, skip_upload=skip_upload)
  return 0


def parse_args() -> argparse.Namespace:
  parser = argparse.ArgumentParser(description="Social Automation pipeline runner.")
  parser.add_argument(
      "--mode",
      choices=["single", "prepare-batch", "render-pending", "produce-batch", "publish-slot"],
      default="single",
  )
  parser.add_argument("--slot", choices=["auto", "morning", "evening"], default="auto")
  parser.add_argument("--channel", default="", help="Optional YouTube channel URL for Manager Agent.")
  parser.add_argument("--skip-upload", action="store_true", help="Skip YouTube/Instagram publishing.")
  parser.add_argument("--dry-run", action="store_true", help="Run steps 1-4 and stage Kaggle without GPU push.")
  parser.add_argument("--max-minutes", type=int, default=300, help="Max runtime window for render-pending loop.")
  parser.add_argument("--retry-sleep", type=int, default=180, help="Seconds to wait between Kaggle retry rounds.")
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  sys.exit(
      run_pipeline(
          mode=args.mode,
          slot=args.slot,
          channel_url=args.channel,
          skip_upload=args.skip_upload,
          dry_run=args.dry_run,
          max_minutes=args.max_minutes,
          retry_sleep_sec=args.retry_sleep,
      )
  )
