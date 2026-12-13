"""
Instagram Agent (`instagram_agent.py`).

Publishes a topic's final 9:16 Reel to Instagram via Buffer GraphQL API
(official Meta partner workflow reused from MindSpark), using temporary
public MP4 hosting (`litterbox.catbox.moe` / `catbox.moe`).
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from paths import PROJECT_ROOT, get_topic_dir, get_topic_record, load_json_safe
from youtube_agent import load_env_with_fallback, resolve_final_video

BUFFER_GRAPHQL_ENDPOINT = "https://api.buffer.com"
UA = {"User-Agent": "Mozilla/5.0"}


def _gql(api_key: str, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
  res = requests.post(
      BUFFER_GRAPHQL_ENDPOINT,
      json={"query": query, "variables": variables or {}},
      headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
      timeout=30,
  )
  if res.status_code != 200:
    raise RuntimeError(f"Buffer API error ({res.status_code}): {res.text}")
  data = res.json()
  if data.get("errors"):
    raise RuntimeError(f"Buffer GraphQL error: {data['errors']}")
  return data.get("data") or {}


def get_instagram_channel(api_key: str, preferred_channel_id: str | None = None) -> tuple[str, str]:
  """Discover connected Instagram channel via Buffer organizations -> channels."""
  orgs_data = _gql(api_key, "query GetOrgs { account { organizations { id name } } }")
  orgs = (orgs_data.get("account") or {}).get("organizations") or []
  if not orgs:
    raise RuntimeError("No organizations found in Buffer account.")

  channels: list[dict[str, Any]] = []
  for org in orgs:
    ch_data = _gql(
        api_key,
        "query GetChannels($input: ChannelsInput!) { channels(input: $input) { id name service } }",
        {"input": {"organizationId": org["id"]}},
    )
    channels.extend(ch_data.get("channels") or [])

  if not channels:
    raise RuntimeError("No channels found in Buffer account. Connect Instagram on buffer.com first.")

  if preferred_channel_id:
    for ch in channels:
      if ch.get("id") == preferred_channel_id:
        return ch["id"], ch.get("name", "Instagram")

  for ch in channels:
    if str(ch.get("service")).lower() == "instagram":
      return ch["id"], ch.get("name", "Instagram")

  if len(channels) == 1:
    return channels[0]["id"], channels[0].get("name", "Social Channel")

  raise RuntimeError("Could not find an Instagram channel in Buffer. Set BUFFER_CHANNEL_ID in .env.")


def _check_public_video(url: str) -> bool:
  try:
    r = requests.get(
        url,
        headers={"Range": "bytes=0-1023", **UA},
        timeout=20,
        stream=True,
        allow_redirects=True,
    )
    ctype = r.headers.get("Content-Type", "").lower()
    status = r.status_code
    r.close()
    return status in (200, 206) and ("video" in ctype or "octet-stream" in ctype)
  except Exception:
    return False


def _upload_github_release(video_path: Path) -> str:
  """Upload MP4 as a GitHub Release asset (no Cloudflare blocks)."""
  import time
  token = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
  repo = (os.environ.get("GITHUB_REPOSITORY") or "ITvALA/youtube_autometion").strip()
  if not token or "/" not in repo:
    raise RuntimeError("GITHUB_TOKEN or GITHUB_REPOSITORY not available")

  gh_headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
  tag = "temp-reel-host"
  r = requests.get(f"https://api.github.com/repos/{repo}/releases/tags/{tag}", headers=gh_headers, timeout=20)
  if r.status_code == 404:
    r = requests.post(
        f"https://api.github.com/repos/{repo}/releases",
        headers=gh_headers,
        json={"tag_name": tag, "name": "Temporary Reel Host (Auto-Cleaned)", "prerelease": True},
        timeout=20,
    )
  r.raise_for_status()
  rel = r.json()
  for old in (rel.get("assets") or [])[:-2]:
    try:
      requests.delete(f"https://api.github.com/repos/{repo}/releases/assets/{old['id']}", headers=gh_headers, timeout=15)
    except Exception:
      pass
  asset_name = f"reel_{int(time.time())}_{video_path.name}"
  upload_url = f"https://uploads.github.com/repos/{repo}/releases/{rel['id']}/assets?name={asset_name}"
  with open(video_path, "rb") as f:
    up = requests.post(upload_url, headers={**gh_headers, "Content-Type": "video/mp4"}, data=f, timeout=300)
  up.raise_for_status()
  return up.json()["browser_download_url"]


def upload_temp_video(video_path: Path) -> str:
  """Upload MP4 to temporary public host for Buffer to fetch."""
  try:
    url = _upload_github_release(video_path)
    if url.startswith("http") and _check_public_video(url):
      return url
  except Exception as exc:
    print(f"[warn] github_release upload skipped: {exc}")

  for host_name, endpoint, extra_data in (
      ("litterbox", "https://litterbox.catbox.moe/resources/internals/api.php", {"reqtype": "fileupload", "time": "24h"}),
      ("catbox", "https://catbox.moe/user/api.php", {"reqtype": "fileupload"}),
  ):
    try:
      print(f"[instagram] Uploading temp video to {host_name}...")
      with open(video_path, "rb") as f:
        r = requests.post(
            endpoint,
            data=extra_data,
            files={"fileToUpload": (video_path.name, f, "video/mp4")},
            headers=UA,
            timeout=180,
        )
      r.raise_for_status()
      url = r.text.strip()
      if url.startswith("http") and _check_public_video(url):
        return url
    except Exception as exc:
      print(f"[warn] {host_name} upload failed: {exc}")
  raise RuntimeError("All temporary video hosts failed for Buffer Reel upload.")


def build_caption(topic_id: int) -> str:
  rec = get_topic_record(topic_id) or {}
  tdir = get_topic_dir(topic_id)
  seo = load_json_safe(tdir / "seo_meta.json", default={}) or {}
  if seo.get("instagram_caption"):
    return str(seo["instagram_caption"]).strip()

  script = load_json_safe(tdir / "script.json", default={}) or {}
  title = str(script.get("title") or rec.get("topic") or f"Sanatan Katha #{topic_id}").strip()
  hook = str(rec.get("hook") or "").strip()
  cat = str(rec.get("category") or "Mythology").strip().replace(" ", "")
  return f"{title}\n\n{hook}\n\n#SanatanDharma #IndianMythology #{cat} #Reels #ViralReels".strip()


def publish_reel(
    topic_id: int,
    video_path: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
  """Publish topic Reel to Instagram immediately via Buffer."""
  load_env_with_fallback()
  mp4 = resolve_final_video(topic_id, video_path)
  caption = build_caption(topic_id)

  if dry_run or os.environ.get("DRY_RUN", "").lower() in ("1", "true"):
    print(f"[instagram dry-run] Would publish Reel via Buffer: {mp4}")
    return {"status": "dry_run", "file": str(mp4), "caption": caption}

  api_key = os.environ.get("BUFFER_API_KEY", "").strip()
  if not api_key:
    raise RuntimeError("Missing BUFFER_API_KEY in .env (get from https://publish.buffer.com/settings/api).")

  pref_ch = os.environ.get("BUFFER_CHANNEL_ID", "").strip() or None
  channel_id, channel_name = get_instagram_channel(api_key, pref_ch)
  public_url = upload_temp_video(mp4)

  mutation = """
  mutation CreateImmediateInstagramReel($input: CreatePostInput!) {
    createPost(input: $input) {
      ... on PostActionSuccess { post { id status } }
      ... on MutationError { message }
    }
  }
  """
  variables = {
      "input": {
          "channelId": channel_id,
          "text": caption,
          "schedulingType": "automatic",
          "mode": "shareNow",
          "assets": [{"video": {"url": public_url}}],
          "metadata": {"instagram": {"type": "reel", "shouldShareToFeed": True}},
      }
  }
  data = _gql(api_key, mutation, variables)
  create_data = data.get("createPost") or {}
  if "message" in create_data:
    raise RuntimeError(f"Buffer Mutation Error: {create_data['message']}")

  post = create_data.get("post") or {}
  print(f"[instagram] Published Reel to {channel_name}: {post}")
  return {"status": "success", "channel": channel_name, "post": post}


def parse_args() -> argparse.Namespace:
  parser = argparse.ArgumentParser(description="Publish topic Reel to Instagram via Buffer.")
  parser.add_argument("--topic-id", type=int, required=True, help="Topic ID to publish.")
  parser.add_argument("--video", default=None, help="Optional custom MP4 path.")
  parser.add_argument("--dry-run", action="store_true", help="Simulate upload without publishing.")
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  res = publish_reel(topic_id=args.topic_id, video_path=args.video, dry_run=args.dry_run)
  print(json.dumps(res, indent=2, ensure_ascii=False))
