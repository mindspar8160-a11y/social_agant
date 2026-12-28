# Social Automation — AI Indian Mythology Shorts & Reels Pipeline

An end-to-end automated pipeline that researches trending Indian mythology topics, writes Hindi narration scripts, synthesizes cloned Hindi voiceovers, renders 9:16 AI video clips on Kaggle GPU (`MiniMax H3`), applies cinematic VFX/transitions/SFX, and publishes directly to **YouTube Shorts**, **Instagram Reels (via Buffer)**, and **Telegram** — running **twice daily on GitHub Actions**.

---

## Architecture

```mermaid
flowchart LR
    M["Manager Agent<br/>(Trends + Channel Analytics)"] --> R["Research Agent<br/>(search_agent.py)"]
    R --> W["Writer Agent<br/>(writer_agent.py)"]
    W --> V["Voice Agent<br/>(voice_agent.py)"]
    V --> D["Director Agent<br/>(director_agent.py)"]
    D --> K["Kaggle MiniMax H3<br/>(kaggle_h3_runner.py)"]
    K --> E["Editor Agent<br/>(VFX + xfade + SFX)"]
    E --> SEO["Manager Viral SEO<br/>(Titles + Tags)"]
    SEO --> YT["YouTube Agent<br/>(Data API v3)"]
    SEO --> IG["Instagram Agent<br/>(Buffer GraphQL)"]
    YT --> TG["Telegram Bot<br/>(bot_agent.py)"]
    IG --> TG
```

---

## Project Structure

| Component | Path | Purpose |
|---|---|---|
| **Master Runner** | `agents/pipeline_runner.py` | Runs the full 9-step pipeline end-to-end |
| **Manager Agent** | `agents/manager_agent.py` | Analyzes channel/trends (`yt-dlp` + web), writes `manager_brief.json` & viral SEO metadata |
| **Research Agent** | `agents/search_agent.py` | Curates unique Indian mythology topics into `topic.json` |
| **Writer Agent** | `agents/writer_agent.py` | Writes Hook-Motive-Escalation-Payoff Hindi narration scripts |
| **Voice Agent** | `agents/voice_agent.py` | Generates cloned Hindi narration + per-shot timings (`audio_manifest.json`) |
| **Director Agent** | `agents/director_agent.py` | Generates scene-by-scene visual & motion prompts |
| **Kaggle H3 Runner** | `agents/kaggle_h3_runner.py` | Injects topic prompts into `08_minimax_h3_topic3_batch.ipynb`, runs on Kaggle `T4 x2`, downloads `h3_clips/*.mp4` |
| **Kaggle Queue Guard** | `agents/kaggle_status_agent.py` | Cancels/clears stuck Kaggle sessions if `QUEUED` exceeds 15 minutes (`900s`) |
| **Editor Agent** | `agents/editor_agent.py` | Applies cinematic color grade, vignette, push-in motion, `xfade` transitions, ambient bed + whoosh SFX (`-14 LUFS`) |
| **YouTube Agent** | `agents/youtube_agent.py` | Uploads Shorts via YouTube Data API v3 |
| **Instagram Agent** | `agents/instagram_agent.py` | Uploads Reel via GitHub Release temp hosting + Buffer GraphQL API |
| **Telegram Bot** | `agents/bot_agent.py` | Sends upload notifications, previews, and interactive approval buttons |
| **Kaggle Notebook** | `kaggle_notebooks/08_minimax_h3_topic3_batch.ipynb` | Headless MiniMax H3 + Open-H3 batch video generator |
| **Video Factory** | `.github/workflows/produce_videos.yml` | Runs **2x daily** (`04:30 AM IST` & `12:30 PM IST`), `360m` timeout, renders video & queues to GitHub Release |
| **Publisher** | `.github/workflows/publish_videos.yml` | Publishes queued slots to YouTube Shorts, Instagram Reels, and Telegram, then cleans up |
| **Peak Loop** | `.github/workflows/hourly-loop.yml` | Manual Peak Viral Hours trigger loop (`LOOP_OFF` kill-switch) |

---

## GitHub Actions Setup

Add the following secrets under **Settings → Secrets and variables → Actions**:

| Secret | Description |
|---|---|
| `GROQ_API_KEY` | Primary Groq API key for Manager, Research, Writer, and Director agents |
| `MISTRAL_API_KEY` | *(Optional)* Fallback Mistral API key |
| `KAGGLE_USERNAME` / `KAGGLE_API` | Kaggle account #1 (`main`) |
| `KAGGLE_USERNAME_N` / `KAGGLE_API_N` | *(Optional)* Kaggle account #2 (`N`) |
| `KAGGLE_USERNAME_J` / `KAGGLE_API_J` | *(Optional)* Kaggle account #3 (`J`) |
| `MODAL_TOKEN_ID` / `MODAL_TOKEN_SECRET` | *(Optional)* Modal GPU fallback when all Kaggle accounts fail/queue out |
| `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN` | YouTube Data API v3 OAuth credentials |
| `BUFFER_API_KEY` | Buffer API key for Instagram Reels publishing |
| `BUFFER_CHANNEL_ID` | *(Optional)* Specific Buffer Instagram channel ID |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Telegram bot notifications & approval controls |

> **Note:** `produce_videos.yml` automatically cleans up `output/` and `_kaggle_stage/` after queueing so the repository stays lightweight (`<100 MB` safe), while committing updated `topic.json` and `manager_brief.json` to prevent duplicate topics.

---

## Local Quick Start

```powershell
# 1. Install dependencies
pip install -r requirements.txt

# 2. Configure .env from template
copy .env.example .env

# 3. Run full pipeline locally (dry-run without Kaggle GPU push)
python agents/pipeline_runner.py --dry-run

# 4. Run Manager Agent with your YouTube channel
python agents/manager_agent.py --channel "https://www.youtube.com/@YourChannel/shorts" --dispatch

# 5. Start interactive Telegram Bot listener
python agents/bot_agent.py --listen
```
