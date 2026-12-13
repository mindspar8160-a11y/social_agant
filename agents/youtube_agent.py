"""
YouTube Agent (`youtube_agent.py`).

Uploads a topic's final 9:16 Shorts MP4 to YouTube via YouTube Data API v3,
reusing OAuth credentials from `.env` or `config/youtube_token.json` (also
falling back to `d:/mindspark/config/` if present).
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from paths import PROJECT_ROOT, get_topic_dir, get_topic_record, load_json_safe

MINDSPARK_ROOT = Path("d:/mindspark")


def load_env_with_fallback() -> None:
  """Load .env from social_automation first, then fill missing vars from mindspark."""
  load_dotenv(PROJECT_ROOT / ".env", override=False)
  if (MINDSPARK_ROOT / ".env").exists():
    load_dotenv(MINDSPARK_ROOT / ".env", override=False)


def resolve_final_video(topic_id: int, video_override: str | None = None) -> Path:
  """Locate the best final MP4 for topic_id."""
  if video_override:
    p = Path(video_override)
    if not p.exists():
      raise FileNotFoundError(f"Video not found: {p}")
    return p

  tdir = get_topic_dir(topic_id)
  for cand in (
      tdir / f"topic_{topic_id}_final.mp4",
      tdir / f"topic_{topic_id}_minimax_h3_final.mp4",
      tdir / "final.mp4",
  ):
    if cand.exists():
      return cand
  raise FileNotFoundError(f"No final MP4 found in {tdir}")


def build_metadata(topic_id: int) -> dict[str, Any]:
  """Build YouTube Shorts title, description, and tags (preferring Manager seo_meta.json)."""
  rec = get_topic_record(topic_id) or {}
  tdir = get_topic_dir(topic_id)
  seo = load_json_safe(tdir / "seo_meta.json", default={}) or {}
  if seo.get("youtube_title"):
    return {
        "title": str(seo["youtube_title"])[:100],
        "description": str(seo.get("youtube_description") or "")[:5000],
        "tags": list(seo.get("youtube_tags") or ["Shorts", "IndianMythology", "SanatanDharma"]),
    }

  script = load_json_safe(tdir / "script.json", default={}) or {}

  raw_title = str(script.get("title") or rec.get("topic") or f"Indian Mythology #{topic_id}").strip()
  if "#Shorts" not in raw_title and "#shorts" not in raw_title:
    title = f"{raw_title[:88]} #Shorts".strip()
  else:
    title = raw_title[:100]

  hook = str(rec.get("hook") or "").strip()
  summary = str(rec.get("summary") or "").strip()
  cat = str(rec.get("category") or "Mythology").strip()
  description = (
      f"{hook}\n\n{summary}\n\n"
      f"#IndianMythology #SanatanDharma #{cat.replace(' ', '')} #Shorts #HindiShorts"
  ).strip()
  tags = ["Shorts", "IndianMythology", "SanatanDharma", "Hindi", cat]
  return {"title": title[:100], "description": description[:5000], "tags": tags}


def _find_config_file(filename: str) -> Path | None:
  for base in (PROJECT_ROOT / "config", MINDSPARK_ROOT / "config"):
    cand = base / filename
    if cand.exists():
      return cand
  return None


def upload_video(
    topic_id: int,
    video_path: str | None = None,
    privacy: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
  """Upload topic video to YouTube via Data API v3."""
  load_env_with_fallback()
  mp4 = resolve_final_video(topic_id, video_path)
  meta = build_metadata(topic_id)
  priv = (privacy or os.environ.get("YOUTUBE_PRIVACY") or "public").strip().lower()
  if priv not in ("public", "unlisted", "private"):
    priv = "public"

  if dry_run or os.environ.get("DRY_RUN", "").lower() in ("1", "true"):
    print(f"[youtube dry-run] Would upload {mp4} | title='{meta['title']}' | privacy={priv}")
    return {"status": "dry_run", "video_id": "dry_run_video_id", "title": meta["title"], "file": str(mp4)}

  from google.oauth2.credentials import Credentials
  from googleapiclient.discovery import build
  from googleapiclient.http import MediaFileUpload

  token_file = _find_config_file("youtube_token.json")
  secrets_file = _find_config_file("client_secrets.json")

  client_id = os.environ.get("YT_CLIENT_ID", "").strip()
  client_secret = os.environ.get("YT_CLIENT_SECRET", "").strip()
  if (not client_id or not client_secret) and secrets_file:
    sec = load_json_safe(secrets_file, default={}) or {}
    installed = sec.get("installed") or sec.get("web") or {}
    client_id = client_id or str(installed.get("client_id") or "")
    client_secret = client_secret or str(installed.get("client_secret") or "")

  refresh_token = os.environ.get("YT_REFRESH_TOKEN", "").strip()
  if not refresh_token and token_file:
    tok = load_json_safe(token_file, default={}) or {}
    refresh_token = str(tok.get("refresh_token") or "")

  if token_file and not (client_id and client_secret and refresh_token):
    creds = Credentials.from_authorized_user_file(
        str(token_file), ["https://www.googleapis.com/auth/youtube.upload"]
    )
  else:
    if not (client_id and client_secret and refresh_token):
      raise RuntimeError(
          "Missing YouTube OAuth credentials (YT_CLIENT_ID/YT_CLIENT_SECRET/YT_REFRESH_TOKEN "
          "or config/youtube_token.json + client_secrets.json)."
      )
    creds = Credentials(
        None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )

  yt = build("youtube", "v3", credentials=creds)
  body = {
      "snippet": {
          "title": meta["title"],
          "description": meta["description"],
          "tags": meta["tags"],
          "categoryId": "27",
          "defaultLanguage": "hi",
          "defaultAudioLanguage": "hi",
      },
      "status": {
          "privacyStatus": priv,
          "selfDeclaredMadeForKids": False,
      },
  }
  media = MediaFileUpload(str(mp4), mimetype="video/mp4", chunksize=4 * 1024 * 1024, resumable=True)
  req = yt.videos().insert(part="snippet,status", body=body, media_body=media)

  response = None
  while response is None:
    status, response = req.next_chunk()
    if status:
      print(f"[youtube] Upload progress: {int(status.progress() * 100)}%")

  vid = str(response.get("id") or "")
  url = f"https://youtube.com/shorts/{vid}" if vid else ""
  print(f"[youtube] Uploaded! {url}")
  return {"status": "success", "video_id": vid, "url": url, "title": meta["title"]}


def parse_args() -> argparse.Namespace:
  parser = argparse.ArgumentParser(description="Upload topic Shorts video via YouTube Data API v3.")
  parser.add_argument("--topic-id", type=int, required=True, help="Topic ID to upload.")
  parser.add_argument("--video", default=None, help="Optional custom MP4 path.")
  parser.add_argument("--privacy", choices=["public", "unlisted", "private"], default=None)
  parser.add_argument("--dry-run", action="store_true", help="Simulate upload without publishing.")
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  res = upload_video(
      topic_id=args.topic_id,
      video_path=args.video,
      privacy=args.privacy,
      dry_run=args.dry_run,
  )
  print(json.dumps(res, indent=2, ensure_ascii=False))
