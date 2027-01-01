#!/usr/bin/env python3
"""
Safe Termux Phone Helper (`termux/fetch_and_post.py`).

Downloads the latest rendered video + `topic_<id>_meta.json` from your
Telegram bot straight into your Android Downloads folder (even >50 MB via
the full-HD `download_url` inside the JSON), copies the caption + hashtags
to your clipboard, prints the suggested Instagram song, and opens the video
in your real Instagram app so you post from your own phone & IP with zero
ban/shadowban risk.

Termux setup (one time):
  pkg install python termux-api
  pip install requests
  termux-setup-storage
  export TELEGRAM_BOT_TOKEN="your_bot_token"
  export TELEGRAM_CHAT_ID="your_chat_id"
  python termux/fetch_and_post.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import requests

OUT_DIR = Path.home() / "storage" / "downloads" / "reels"
STATE_FILE = Path.home() / ".social_agant_last_update_id"


def _download_tg_file(token: str, file_id: str, dst: Path) -> None:
  info = requests.get(
      f"https://api.telegram.org/bot{token}/getFile",
      params={"file_id": file_id},
      timeout=20,
  )
  info.raise_for_status()
  file_path = info.json()["result"]["file_path"]
  url = f"https://api.telegram.org/file/bot{token}/{file_path}"
  with requests.get(url, stream=True, timeout=300) as r:
    r.raise_for_status()
    with open(dst, "wb") as f:
      for chunk in r.iter_content(chunk_size=1024 * 1024):
        if chunk:
          f.write(chunk)


def _download_url(url: str, dst: Path) -> None:
  with requests.get(url, stream=True, timeout=300) as r:
    r.raise_for_status()
    with open(dst, "wb") as f:
      for chunk in r.iter_content(chunk_size=1024 * 1024):
        if chunk:
          f.write(chunk)


def _copy_clipboard(text: str) -> None:
  if shutil.which("termux-clipboard-set"):
    subprocess.run(["termux-clipboard-set"], input=text, text=True, check=False)
    print("[ok] Caption + hashtags copied to clipboard!")
  else:
    print("[info] Install termux-api to enable auto-clipboard copy.")


def _fetch_from_release(repo: str, token: str = "") -> tuple[dict, str]:
  """Fetch the newest *_seo.json and matching *.mp4 URL from scheduled-queue release."""
  headers = {"Accept": "application/vnd.github+json"}
  if token:
    headers["Authorization"] = f"Bearer {token}"
  r = requests.get(
      f"https://api.github.com/repos/{repo}/releases/tags/scheduled-queue",
      headers=headers,
      timeout=20,
  )
  r.raise_for_status()
  assets = r.json().get("assets") or []
  seo_assets = sorted(
      [a for a in assets if str(a.get("name", "")).endswith("_seo.json")],
      key=lambda a: a.get("created_at", ""),
      reverse=True,
  )
  if not seo_assets:
    raise RuntimeError("No queued Reels found on scheduled-queue release.")
  seo_asset = seo_assets[0]
  prefix = seo_asset["name"].replace("_seo.json", "_")
  mp4_asset = next(
      (a for a in assets if a["name"].startswith(prefix) and a["name"].endswith(".mp4")),
      None,
  )
  if not mp4_asset:
    raise RuntimeError(f"Found {seo_asset['name']} but matching MP4 is missing.")
  dl_headers = {**headers, "Accept": "application/octet-stream"}
  sr = requests.get(seo_asset["url"], headers=dl_headers, timeout=30)
  sr.raise_for_status()
  return sr.json(), mp4_asset["browser_download_url"]


def main() -> int:
  OUT_DIR.mkdir(parents=True, exist_ok=True)
  repo = os.environ.get("GITHUB_REPOSITORY", "mindspar8160-a11y/social_agant").strip()
  gh_token = os.environ.get("GITHUB_TOKEN", "").strip()

  if len(sys.argv) > 1 and Path(sys.argv[1]).exists():
    meta_path = Path(sys.argv[1])
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    dl_url = str(meta.get("download_url") or "").strip()
  else:
    print(f"[fetch] Checking latest queued Reel from {repo} (scheduled-queue)...")
    meta, dl_url = _fetch_from_release(repo, gh_token)

  topic_id = meta.get("topic_id", "latest")
  mp4_path = OUT_DIR / f"topic_{topic_id}_reel.mp4"
  meta_out = OUT_DIR / f"topic_{topic_id}_meta.json"
  meta_out.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

  if not dl_url.startswith("http"):
    print("[error] No valid MP4 download URL found.")
    return 1

  print(f"[download] Fetching full-HD MP4 -> {mp4_path} ...")
  _download_url(dl_url, mp4_path)

  short_title = meta.get("short_title") or meta.get("youtube_title", "")
  song = meta.get("instagram_song", "")
  hashtags = meta.get("hashtags") or []
  if isinstance(hashtags, list):
    tags_str = " ".join(str(h) for h in hashtags)
  else:
    tags_str = str(hashtags)
  caption = meta.get("instagram_caption") or f"{short_title}\n\n{tags_str}"

  slot = str(meta.get("slot") or "").strip().lower()
  date_str = str(meta.get("date") or "").strip()
  if slot == "morning":
    sched_time = "09:00 AM IST"
  elif slot == "evening":
    sched_time = "06:00 PM IST"
  else:
    sched_time = "09:00 AM or 06:00 PM IST"
  sched_label = f"{date_str} | {sched_time} ({slot})" if date_str and slot else sched_time

  print("\n" + "=" * 50)
  print(f"VIDEO SAVED : {mp4_path}")
  print(f"META SAVED  : {meta_out}")
  print(f"SHORT TITLE : {short_title}")
  print(f"IG SONG     : {song}")
  print(f"SCHEDULE    : {sched_label}")
  print(f"HASHTAGS    : {tags_str}")
  print("=" * 50)
  print("STEPS IN INSTAGRAM:")
  print("  1. Add Audio -> search & pick IG SONG (Original 100%, Song 5-15%)")
  print("  2. Next -> Paste caption (already copied to clipboard)")
  print(f"  3. More options -> Schedule this reel -> {sched_label}")
  print("=" * 50 + "\n")

  _copy_clipboard(caption)

  _open_in_instagram(mp4_path)
  return 0


def _open_in_instagram(mp4_path: Path) -> None:
  """Try opening Main Instagram directly; fall back to Android Share Sheet."""
  if shutil.which("am"):
    try:
      res = subprocess.run(
          [
              "am", "start",
              "-a", "android.intent.action.SEND",
              "-t", "video/mp4",
              "--eu", "android.intent.extra.STREAM", f"file://{mp4_path}",
              "-p", "com.instagram.android",
          ],
          capture_output=True,
          text=True,
          check=False,
      )
      out = f"{res.stdout} {res.stderr}".lower()
      if res.returncode == 0 and "error" not in out and "exception" not in out:
        print("[open] Opened directly in Instagram app (com.instagram.android)!")
        return
    except Exception:
      pass

  if shutil.which("termux-open"):
    print("[open] Opening Share Sheet (pick Instagram Reels -> Add Audio -> Schedule)...")
    subprocess.run(["termux-open", "--send", "--content-type", "video/mp4", str(mp4_path)], check=False)
  else:
    print(f"[info] Install termux-api to auto-open. Video ready at: {mp4_path}")


if __name__ == "__main__":
  sys.exit(main())
