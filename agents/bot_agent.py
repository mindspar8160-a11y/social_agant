"""
Telegram Bot Agent (`bot_agent.py`).

Connects Telegram (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`) to the Social
Automation pipeline:
  - Send topic preview + inline Upload buttons (YouTube / Instagram / Both / Reject)
  - Listen for commands (`/status`, `/manager`, `/send <id>`) and button callbacks
  - Trigger `youtube_agent.py`, `instagram_agent.py`, and `manager_agent.py`
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time
from typing import Any

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from paths import PROJECT_ROOT, TOPIC_FILE, get_topic_dir, get_topic_record, load_json_safe
import instagram_agent
import manager_agent
import youtube_agent


def _tg_config() -> tuple[str, str]:
  youtube_agent.load_env_with_fallback()
  token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip().strip('"').strip("'")
  chat_id = str(os.environ.get("TELEGRAM_CHAT_ID", "")).strip().strip('"').strip("'")
  if not token or not chat_id:
    raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID in .env")
  return token, chat_id


def send_message(text: str, reply_markup: dict[str, Any] | None = None, chat_id: str | None = None) -> dict[str, Any]:
  token, default_chat = _tg_config()
  data: dict[str, Any] = {"chat_id": chat_id or default_chat, "text": text, "parse_mode": "Markdown"}
  if reply_markup:
    data["reply_markup"] = json.dumps(reply_markup)
  r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=20)
  payload = r.json()
  if not payload.get("ok"):
    # Retry as plain text if Markdown entity parsing fails on dynamic titles/errors
    data.pop("parse_mode", None)
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=20)
    payload = r.json()
  return payload.get("result", {})


def send_topic_for_approval(topic_id: int) -> dict[str, Any]:
  """Send topic summary (and video if <=48 MB) with Upload action buttons."""
  token, chat_id = _tg_config()
  rec = get_topic_record(topic_id) or {}
  title = str(rec.get("topic") or f"Topic #{topic_id}")
  mp4 = youtube_agent.resolve_final_video(topic_id)
  size_mb = mp4.stat().st_size / (1024 * 1024)

  markup = {
      "inline_keyboard": [
          [
              {"text": "📺 Upload YouTube", "callback_data": f"yt:{topic_id}"},
              {"text": "📸 Upload Instagram", "callback_data": f"ig:{topic_id}"},
          ],
          [
              {"text": "🚀 Upload Both", "callback_data": f"both:{topic_id}"},
              {"text": "❌ Reject", "callback_data": f"reject:{topic_id}"},
          ],
      ]
  }
  caption = f"🎬 *Topic #{topic_id}:* {title}\n📦 Size: `{size_mb:.1f} MB`\n\nChoose where to publish:"

  if size_mb <= 48.0:
    with open(mp4, "rb") as f:
      r = requests.post(
          f"https://api.telegram.org/bot{token}/sendVideo",
          data={
              "chat_id": chat_id,
              "caption": caption,
              "parse_mode": "Markdown",
              "reply_markup": json.dumps(markup),
          },
          files={"video": (mp4.name, f, "video/mp4")},
          timeout=120,
      )
    return r.json()

  # Compress a temporary <=48MB 720p copy so Telegram always receives the playable video
  import subprocess
  tg_mp4 = mp4.with_name(f"{mp4.stem}_tg.mp4")
  try:
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error", "-i", str(mp4),
            "-vf", "scale=720:1280:flags=lanczos",
            "-c:v", "libx264", "-crf", "26", "-preset", "fast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", str(tg_mp4),
        ],
        check=True,
    )
    with open(tg_mp4, "rb") as f:
      r = requests.post(
          f"https://api.telegram.org/bot{token}/sendVideo",
          data={
              "chat_id": chat_id,
              "caption": caption,
              "parse_mode": "Markdown",
              "reply_markup": json.dumps(markup),
          },
          files={"video": (mp4.name, f, "video/mp4")},
          timeout=180,
      )
    return r.json()
  finally:
    if tg_mp4.exists():
      tg_mp4.unlink()


def send_topic_json(
    topic_id: int,
    seo_meta: dict[str, Any] | None = None,
    download_url: str = "",
) -> dict[str, Any]:
  """Send topic_<id>_meta.json to Telegram with short_title, hashtags, instagram_song, and download_url."""
  token, chat_id = _tg_config()
  tdir = get_topic_dir(topic_id)
  seo = seo_meta if seo_meta is not None else (load_json_safe(tdir / "seo_meta.json", default={}) or {})
  rec = get_topic_record(topic_id) or {}

  hashtags = seo.get("hashtags") or []
  if not isinstance(hashtags, list):
    hashtags = [str(hashtags)]

  payload = {
      "topic_id": int(topic_id),
      "short_title": str(seo.get("short_title") or rec.get("topic") or f"Topic #{topic_id}").strip(),
      "hashtags": [str(h).strip() for h in hashtags if str(h).strip()],
      "instagram_song": str(seo.get("instagram_song") or "").strip(),
      "instagram_caption": str(seo.get("instagram_caption") or "").strip(),
      "youtube_title": str(seo.get("youtube_title") or "").strip(),
      "download_url": str(download_url or "").strip(),
  }

  filename = f"topic_{topic_id}_meta.json"
  raw = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
  caption = (
      f"📄 Topic #{topic_id} JSON\n"
      f"🏷️ Title: {payload['short_title']}\n"
      f"🎵 Song: {payload['instagram_song']}\n"
      f"#️⃣ Hashtags: {len(payload['hashtags'])}"
  )
  r = requests.post(
      f"https://api.telegram.org/bot{token}/sendDocument",
      data={"chat_id": chat_id, "caption": caption[:1000]},
      files={"document": (filename, raw, "application/json")},
      timeout=30,
  )
  return r.json()



def _handle_callback(cb: dict[str, Any]) -> None:
  token, allowed_chat = _tg_config()
  cb_id = cb["id"]
  msg = cb.get("message") or {}
  chat_id = str((msg.get("chat") or {}).get("id") or "")
  if chat_id != allowed_chat:
    return

  requests.post(f"https://api.telegram.org/bot{token}/answerCallbackQuery", data={"callback_query_id": cb_id}, timeout=10)
  data = str(cb.get("data") or "")
  if ":" not in data:
    return
  action, tid_str = data.split(":", 1)
  topic_id = int(tid_str)

  if action == "reject":
    send_message(f"❌ Topic #{topic_id} rejected.", chat_id=chat_id)
    return

  if action in ("yt", "both"):
    send_message(f"⏳ Uploading Topic #{topic_id} to YouTube...", chat_id=chat_id)
    try:
      res = youtube_agent.upload_video(topic_id)
      send_message(f"✅ *YouTube Uploaded:* {res.get('url') or res.get('video_id')}", chat_id=chat_id)
    except Exception as exc:
      send_message(f"❌ YouTube upload failed: `{exc}`", chat_id=chat_id)

  if action in ("ig", "both"):
    send_message(f"⏳ Publishing Topic #{topic_id} Reel to Instagram (Buffer)...", chat_id=chat_id)
    try:
      res = instagram_agent.publish_reel(topic_id)
      send_message(f"✅ *Instagram Published:* `{res.get('post')}`", chat_id=chat_id)
    except Exception as exc:
      send_message(f"❌ Instagram publish failed: `{exc}`", chat_id=chat_id)


def _handle_command(text: str, chat_id: str) -> None:
  parts = text.strip().split()
  cmd = parts[0].lower()

  if cmd in ("/start", "/help"):
    send_message(
        "🤖 *Social Automation Bot*\n"
        "`/status` - List topics & ready videos\n"
        "`/manager` - Run Manager Agent growth brief\n"
        "`/send <id>` - Send Topic video for upload approval",
        chat_id=chat_id,
    )
  elif cmd == "/status":
    topics = load_json_safe(TOPIC_FILE, default=[]) or []
    lines = ["📊 *Topics Status:*"]
    for t in topics[-8:]:
      tid = int(t["id"])
      tdir = get_topic_dir(tid, t.get("created_at"))
      ready = "✅" if (tdir / f"topic_{tid}_final.mp4").exists() else "⏳"
      lines.append(f"{ready} `#{tid}` {t.get('topic')}")
    send_message("\n".join(lines), chat_id=chat_id)
  elif cmd == "/manager":
    send_message("🧠 Running Manager Agent...", chat_id=chat_id)
    manager_agent.run(dispatch_research=False)
    brief = load_json_safe(manager_agent.MANAGER_BRIEF_FILE, default={}) or {}
    send_message(
        f"📈 *Manager Brief Ready*\n"
        f"*Topic:* {brief.get('recommended_topic')}\n"
        f"*Hook:* {brief.get('growth_hook')}",
        chat_id=chat_id,
    )
  elif cmd == "/send" and len(parts) >= 2 and parts[1].isdigit():
    send_topic_for_approval(int(parts[1]))


def listen_loop() -> None:
  """Long-polling Telegram bot loop."""
  token, allowed_chat = _tg_config()
  print(f"[bot] Listening for Telegram commands (chat_id={allowed_chat})...")
  offset = 0
  while True:
    try:
      r = requests.get(
          f"https://api.telegram.org/bot{token}/getUpdates",
          params={"offset": offset, "timeout": 30},
          timeout=40,
      )
      for upd in r.json().get("result", []):
        offset = max(offset, int(upd["update_id"]) + 1)
        if "callback_query" in upd:
          _handle_callback(upd["callback_query"])
        elif "message" in upd:
          msg = upd["message"]
          cid = str((msg.get("chat") or {}).get("id") or "")
          txt = str(msg.get("text") or "")
          if cid == allowed_chat and txt.startswith("/"):
            _handle_command(txt, cid)
    except KeyboardInterrupt:
      print("[bot] Stopped.")
      break
    except Exception as exc:
      print(f"[bot warn] {exc}")
      time.sleep(5)


def parse_args() -> argparse.Namespace:
  parser = argparse.ArgumentParser(description="Telegram Bot Agent for Social Automation.")
  parser.add_argument("--send", type=int, default=None, help="Send Topic ID video/card for approval.")
  parser.add_argument("--notify", default=None, help="Send a plain text notification message.")
  parser.add_argument("--listen", action="store_true", help="Start interactive Telegram polling loop.")
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  if args.notify:
    print(json.dumps(send_message(args.notify), indent=2, ensure_ascii=False))
  elif args.send is not None:
    print(json.dumps(send_topic_for_approval(args.send), indent=2, ensure_ascii=False))
  elif args.listen:
    listen_loop()
  else:
    print("Specify --send <topic_id>, --notify <text>, or --listen.")
