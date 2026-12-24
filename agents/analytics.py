"""Own-channel stats for the Manager Agent: YouTube Data API v3 + Buffer."""

from __future__ import annotations

import os
import re
from typing import Any

import requests

YT_API = "https://www.googleapis.com/youtube/v3"


def _yt_get(path: str, key: str, **params: Any) -> dict[str, Any]:
  # Credentials go in headers so they never appear in error messages or logs.
  headers = {"Authorization": key} if key.startswith("Bearer ") else {"X-goog-api-key": key}
  r = requests.get(f"{YT_API}/{path}", params=params, headers=headers, timeout=20)
  r.raise_for_status()
  return r.json()


def _oauth_bearer() -> str:
  """Access token from the upload secrets; the token must include youtube.readonly."""
  names = ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN")
  cid, secret, refresh = (os.getenv(n, "").strip() for n in names)
  if not (cid and secret and refresh):
    return ""
  r = requests.post("https://oauth2.googleapis.com/token", timeout=20, data={
      "client_id": cid, "client_secret": secret,
      "refresh_token": refresh, "grant_type": "refresh_token",
  })
  if r.status_code != 200:
    print(f"[analytics] YouTube token refresh failed: {r.json().get('error')}")
    return ""
  return f"Bearer {r.json()['access_token']}"


def youtube_videos(limit: int = 20) -> list[dict[str, Any]]:
  """Recent public videos. Uses the OAuth secrets, or YT_API_KEY + YOUTUBE."""
  channel = os.getenv("YOUTUBE", "").strip()
  try:
    key = _oauth_bearer()
    if key:
      who: dict[str, Any] = {"mine": "true"}
    else:
      key = os.getenv("YT_API_KEY", "").strip()
      if not key or not channel:
        print("[analytics] YouTube skipped: no OAuth secrets or YT_API_KEY + YOUTUBE")
        return []
      handle = re.search(r"@[^/?\s]+", channel)
      cid = re.search(r"UC[\w-]{22}", channel)
      who = {"id": cid.group()} if cid else {"forHandle": handle.group() if handle else channel}
    items = _yt_get("channels", key, part="contentDetails", **who).get("items") or []
    if not items:
      print("[analytics] YouTube channel not found")
      return []
    uploads = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
    plist = _yt_get("playlistItems", key, part="contentDetails", playlistId=uploads, maxResults=min(limit, 50))
    ids = [i["contentDetails"]["videoId"] for i in plist.get("items", [])]
    if not ids:
      return []
    data = _yt_get("videos", key, part="snippet,statistics,status", id=",".join(ids))
  except Exception as exc:
    print(f"[analytics] YouTube failed: {exc}")
    return []
  out = []
  for v in data.get("items", []):
    if v.get("status", {}).get("privacyStatus", "public") != "public":
      continue
    s = v.get("statistics", {})
    out.append({
        "title": v["snippet"]["title"],
        "published": v["snippet"]["publishedAt"][:10],
        "views": int(s.get("viewCount", 0)),
        "likes": int(s.get("likeCount", 0)),
        "comments": int(s.get("commentCount", 0)),
    })
  return out


def instagram_posts(limit: int = 20) -> list[dict[str, Any]]:
  """Sent Instagram posts with metrics from Buffer. Needs BUFFER_API_KEY."""
  key = os.getenv("BUFFER_API_KEY", "").strip()
  if not key:
    print("[analytics] Instagram skipped: set BUFFER_API_KEY")
    return []
  try:
    from instagram_agent import _gql
    wanted = os.getenv("BUFFER_CHANNEL_ID", "").strip()
    orgs = _gql(key, "query { account { organizations { id } } }")
    orgs = (orgs.get("data") or orgs)["account"]["organizations"]
    for org in orgs:
      chans = _gql(key, "query C($input: ChannelsInput!) { channels(input: $input) { id service } }",
                   {"input": {"organizationId": org["id"]}})
      chans = (chans.get("data") or chans)["channels"]
      ids = [c["id"] for c in chans
             if (c["id"] == wanted if wanted else c["service"].lower() == "instagram")]
      if not ids:
        continue
      query = (
          "query P($input: PostsInput!, $first: Int) { posts(input: $input, first: $first) "
          "{ edges { node { text dueAt metrics { type value } } } } }"
      )
      res = _gql(key, query, {"first": limit, "input": {
          "organizationId": org["id"],
          "filter": {"status": ["sent"], "channelIds": ids},
          "sort": [{"field": "dueAt", "direction": "desc"}],
      }})
      res = res.get("data") or res
      return [{
          "text": (e["node"].get("text") or "")[:90].replace("\n", " "),
          "date": (e["node"].get("dueAt") or "")[:10],
          "metrics": {m["type"]: m["value"] for m in (e["node"].get("metrics") or [])},
      } for e in res["posts"]["edges"]]
  except Exception as exc:
    print(f"[analytics] Instagram failed: {exc}")
  return []


def instagram_summary(limit: int = 15) -> str:
  posts = instagram_posts(limit)
  return "\n".join(f"- {p['date']} {p['text']} {p['metrics']}" for p in posts)
