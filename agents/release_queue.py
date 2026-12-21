"""
GitHub Release Queue (`release_queue.py`).

Stores rendered Shorts MP4 + SEO metadata on a rolling GitHub Release
(`scheduled-queue`) during off-peak rendering (04:30 AM IST), and lets the
exact-time publisher (`09:00 AM` & `06:00 PM` IST) fetch, publish, and delete
each slot cleanly without bloating the Git repository.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import requests

TAG = "scheduled-queue"


def _gh_cfg() -> tuple[str, dict[str, str]]:
  token = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
  repo = (os.environ.get("GITHUB_REPOSITORY") or "mindspar8160-a11y/social_agant").strip()
  if not token or "/" not in repo:
    raise RuntimeError("Missing GITHUB_TOKEN or GITHUB_REPOSITORY for scheduled-queue.")
  headers = {
      "Authorization": f"Bearer {token}",
      "Accept": "application/vnd.github+json",
  }
  return repo, headers


def _ensure_release(repo: str, headers: dict[str, str]) -> dict[str, Any]:
  r = requests.get(f"https://api.github.com/repos/{repo}/releases/tags/{TAG}", headers=headers, timeout=20)
  if r.status_code == 404:
    r = requests.post(
        f"https://api.github.com/repos/{repo}/releases",
        headers=headers,
        json={
            "tag_name": TAG,
            "name": "Scheduled Shorts Queue (Auto-Cleaned)",
            "body": "Off-peak rendered Shorts awaiting 09:00 AM / 06:00 PM IST publish.",
            "prerelease": True,
        },
        timeout=20,
    )
  r.raise_for_status()
  return r.json()


def upload_slot(
    slot: str,
    date_str: str,
    topic_id: int,
    mp4_path: Path,
    seo_meta: dict[str, Any],
) -> dict[str, str]:
  """Upload `<date>_<slot>_t<id>.mp4` and `<date>_<slot>_seo.json` to scheduled-queue."""
  repo, headers = _gh_cfg()
  rel = _ensure_release(repo, headers)
  rel_id = rel["id"]

  prefix = f"{date_str}_{slot}_"
  for old in rel.get("assets") or []:
    if str(old.get("name", "")).startswith(prefix):
      requests.delete(
          f"https://api.github.com/repos/{repo}/releases/assets/{old['id']}",
          headers=headers,
          timeout=15,
      )

  mp4_name = f"{date_str}_{slot}_t{topic_id}.mp4"
  with open(mp4_path, "rb") as f:
    up_mp4 = requests.post(
        f"https://uploads.github.com/repos/{repo}/releases/{rel_id}/assets?name={mp4_name}",
        headers={**headers, "Content-Type": "video/mp4"},
        data=f,
        timeout=300,
    )
  up_mp4.raise_for_status()

  seo_payload = {**seo_meta, "topic_id": topic_id, "slot": slot, "date": date_str}
  seo_name = f"{date_str}_{slot}_seo.json"
  up_seo = requests.post(
      f"https://uploads.github.com/repos/{repo}/releases/{rel_id}/assets?name={seo_name}",
      headers={**headers, "Content-Type": "application/json"},
      data=json.dumps(seo_payload, indent=2, ensure_ascii=False).encode("utf-8"),
      timeout=30,
  )
  up_seo.raise_for_status()

  return {
      "mp4_url": up_mp4.json()["browser_download_url"],
      "seo_url": up_seo.json()["browser_download_url"],
      "mp4_name": mp4_name,
  }


def fetch_slot(slot: str, date_str: str, dest_dir: Path) -> dict[str, Any] | None:
  """Download `<date>_<slot>_*.mp4` and `_seo.json` from scheduled-queue if present."""
  repo, headers = _gh_cfg()
  rel = _ensure_release(repo, headers)
  assets = rel.get("assets") or []

  prefix = f"{date_str}_{slot}_"
  mp4_asset = next((a for a in assets if a["name"].startswith(prefix) and a["name"].endswith(".mp4")), None)
  seo_asset = next((a for a in assets if a["name"].startswith(prefix) and a["name"].endswith("_seo.json")), None)
  if not mp4_asset:
    return None

  dest_dir.mkdir(parents=True, exist_ok=True)
  mp4_local = dest_dir / mp4_asset["name"]
  dl_headers = {**headers, "Accept": "application/octet-stream"}
  with requests.get(mp4_asset["url"], headers=dl_headers, stream=True, timeout=300) as r:
    r.raise_for_status()
    with open(mp4_local, "wb") as f:
      for chunk in r.iter_content(chunk_size=1024 * 1024):
        if chunk:
          f.write(chunk)

  seo_data: dict[str, Any] = {}
  if seo_asset:
    sr = requests.get(seo_asset["url"], headers=dl_headers, timeout=30)
    sr.raise_for_status()
    seo_data = sr.json()

  return {
      "mp4_path": mp4_local,
      "mp4_url": mp4_asset["browser_download_url"],
      "seo_meta": seo_data,
      "asset_ids": [a["id"] for a in (mp4_asset, seo_asset) if a],
  }


def delete_assets(asset_ids: list[int]) -> None:
  """Delete published assets from scheduled-queue to keep storage clean."""
  repo, headers = _gh_cfg()
  for aid in asset_ids:
    try:
      requests.delete(
          f"https://api.github.com/repos/{repo}/releases/assets/{aid}",
          headers=headers,
          timeout=15,
      )
    except Exception as exc:
      print(f"[queue warn] Failed to delete asset {aid}: {exc}")
