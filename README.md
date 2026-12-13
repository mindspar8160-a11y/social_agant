# Social Automation — Step 1: Indian Mythology Topic Generator

A Python script that discovers Indian mythology topics from **Wikipedia** and **Reddit**, uses the **xAI Grok API** to select/generate a fresh topic, checks `topic.json` to ensure no duplicates, and saves the new topic to `topic.json`.

## Setup

1. Install dependencies (already installed if `requests` and `python-dotenv` are present):
   ```powershell
   pip install -r requirements.txt
   ```
2. Copy `.env.example` to `.env` and set your Grok API key:
   ```powershell
   Copy-Item .env.example .env
   ```
   Edit `.env` and replace `your_xai_grok_api_key_here` with your key from https://console.x.ai/.

## Usage

Run Step 1 to generate and save 1 new unique topic:
```powershell
python search_agent.py
```

Optional flags:
- `--count 3` — Generate 3 unique topics in one run
- `--source wikipedia` — Fetch leads only from Wikipedia (`all`, `wikipedia`, `reddit`, `grok`)
- `--dry-run` — Preview without saving to `topic.json`

## Step 2: Script Writer (`writer_agent.py`)

Reads the next pending topic from `topic.json`, applies the 3 skills in `skills/` (`social-media-skills.md`, `mythology-script-writer.md`, `story-architect.md`), and saves the polished script to `scripts.json`:
```powershell
python writer_agent.py
```

Optional flags:
- `--topic-id 1` — Write a script for a specific topic ID from `topic.json`
- `--all` — Generate scripts for all pending topics in `topic.json`
- `--dry-run` — Preview without saving to `scripts.json`

## Step 3: Voiceover Agent (`voice_agent.py`)

Clones `d:\mindspark\data\voices\hindi_sample_clean.wav` using VoiceStudio (`OmniVoice`), converts Hinglish narration to clean Devanagari Hindi, and saves per-scene WAVs + `full_narration.mp3` in `audio/topic_<id>/`:
```powershell
python voice_agent.py
```

Optional flags:
- `--topic-id 1` — Synthesize audio for a specific topic ID from `scripts.json`
- `--ref-audio path/to/sample.wav` — Override reference voice sample
- `--speed 0.88` — Adjust speaking speed
- `--max-segments 3` — Quick preview of first N segments
- `--dry-run` — Preview segments & Devanagari text without running TTS

## Step 4: Director Agent (`director_agent.py`)

Uses `DirectorSKILL` (`skills/cinematic-director/`) to generate a Continuity Bible plus per-shot keyframe image prompts and image-to-video motion prompts in `prompts/topic_<id>_prompts.json`:
```powershell
python director_agent.py
```

## Step 5: Kaggle GPU Notebooks (`kaggle_notebooks/`)

1. **[01_generate_images.ipynb](kaggle_notebooks/01_generate_images.ipynb)** — Upload `topic_<id>_prompts.json` to Kaggle (GPU T4/P100). Uses Hugging Face `SG161222/RealVisXL_V4.0` to generate `9:16` (`768x1344`) keyframe PNGs and saves `topic_<id>_images.zip`, then frees GPU memory.
2. **[02_animate_videos.ipynb](kaggle_notebooks/02_animate_videos.ipynb)** — Uses `topic_<id>_prompts.json` + `topic_<id>_images.zip` with Hugging Face `Wan-AI/Wan2.2-TI2V-5B-Diffusers` (`WanImageToVideoPipeline`) to animate every keyframe using its `video_prompt` and export `topic_<id>_videos.zip`.
