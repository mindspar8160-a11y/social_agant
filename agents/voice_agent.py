"""
Step 3: Voiceover Agent (`voice_agent.py`) using VoiceStudio (OmniVoice).

Reads a script from `scripts.json`, optionally transliterates Hinglish to
natural Devanagari Hindi via Groq API for accurate pronunciation, clones the
reference voice (`d:/mindspark/data/voices/hindi_sample_clean.wav`) using
VoiceStudio (`OmniVoice`), normalizes & merges all segments with ffmpeg, and
saves `audio/topic_<id>/full_narration.mp3` + `audio_manifest.json`.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any

from dotenv import load_dotenv
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from paths import (
    DEFAULT_REF_AUDIO,
    PROJECT_ROOT,
    REF_AUDIO_DIR,
    get_topic_dir,
    load_all_scripts,
)

BASE_DIR = PROJECT_ROOT

DEFAULT_VOICESTUDIO_DIR = Path(r"d:\mindspark\temp_voicestudio")
GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"


def load_json_array(path: Path) -> list[dict[str, Any]]:
  """Load a JSON array from disk, returning [] if missing or empty."""
  if not path.exists():
    return []
  raw = path.read_text(encoding="utf-8").strip()
  if not raw:
    return []
  data = json.loads(raw)
  if not isinstance(data, list):
    raise ValueError(f"{path.name} must contain a JSON array.")
  return data


def _needs_hindi(line: str) -> bool:
  """True when a line is still mostly Roman letters (Hinglish)."""
  latin = len(re.findall(r"[A-Za-z]", line))
  hindi = len(re.findall(r"[\u0900-\u097F]", line))
  return latin > hindi * 0.2


def transliterate_to_devanagari(lines: list[str]) -> list[str]:
  """Convert Hinglish lines to Devanagari; stop the run rather than voice Hinglish."""
  todo = [i for i, line in enumerate(lines) if _needs_hindi(line)]
  if not todo:
    return lines
  load_dotenv(BASE_DIR / ".env")
  api_key = os.getenv("GROQ_API_KEY", "").strip()
  if not api_key:
    raise RuntimeError("GROQ_API_KEY is needed to convert the script to Hindi.")
  model = (
      os.getenv("GROQ_MODEL")
      or os.getenv("DEFAULT_MODEL")
      or DEFAULT_GROQ_MODEL
  ).strip()

  result = list(lines)
  for start in range(0, len(todo), 4):  # small batches stay under token limits
    idx = todo[start:start + 4]
    prompt = (
        "Convert each Hinglish line into natural Devanagari Hindi for a Hindi "
        "narrator. Write English words in Devanagari too. Keep meaning, tone and "
        "punctuation. Return ONLY a JSON object {\"lines\": [\"...\"]} with "
        f"exactly {len(idx)} lines.\n\n"
        f"{json.dumps([lines[i] for i in idx], ensure_ascii=False)}"
    )
    error = ""
    for attempt in range(5):
      try:
        resp = requests.post(
            GROQ_API_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
            },
            timeout=90,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        found = re.search(r"\{.*\}", content, re.DOTALL)
        converted = json.loads(found.group(0))["lines"]
        if len(converted) != len(idx) or any(_needs_hindi(str(x)) for x in converted):
          raise ValueError("reply was not complete Devanagari Hindi")
        for i, text in zip(idx, converted):
          result[i] = str(text).strip()
        break
      except Exception as exc:
        error = str(exc)
        print(f"[warn] Hindi conversion attempt {attempt + 1}/5 failed: {error}")
        time.sleep(20 * (attempt + 1))  # wait out the per-minute rate limit
    else:
      raise RuntimeError(f"Could not convert script to Hindi: {error}")
  return result


def get_audio_duration(path: Path) -> float:
  """Measure exact audio duration in seconds using ffprobe."""
  cmd = [
      "ffprobe",
      "-v",
      "error",
      "-show_entries",
      "format=duration",
      "-of",
      "default=noprint_wrappers=1:nokey=1",
      str(path),
  ]
  out = subprocess.check_output(cmd, text=True).strip()
  return round(float(out), 2)


def normalize_wav(src_wav: Path, dst_wav: Path) -> None:
  """Trim leading/trailing artifacts, fade-in, and loudness-normalize WAV."""
  af = (
      "silenceremove=start_periods=1:start_duration=0.04:start_threshold=-45dB,"
      "afade=t=in:st=0:d=0.03,"
      "loudnorm=I=-16:TP=-1.5:LRA=10,asetpts=PTS-STARTPTS"
  )
  subprocess.run(
      [
          "ffmpeg",
          "-y",
          "-loglevel",
          "error",
          "-i",
          str(src_wav),
          "-af",
          af,
          "-ar",
          "44100",
          "-ac",
          "2",
          str(dst_wav),
      ],
      check=True,
  )


def concat_audio_segments(segment_wavs: list[Path], out_dir: Path) -> tuple[Path, Path]:
  """Concatenate normalized segment WAVs into full_narration.wav and .mp3."""
  concat_list = out_dir / "concat.txt"
  concat_lines = [
      f"file '{p.resolve().as_posix()}'" for p in segment_wavs
  ]
  concat_list.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")

  full_wav = out_dir / "full_narration.wav"
  full_mp3 = out_dir / "full_narration.mp3"

  subprocess.run(
      [
          "ffmpeg",
          "-y",
          "-loglevel",
          "error",
          "-f",
          "concat",
          "-safe",
          "0",
          "-i",
          str(concat_list),
          "-c:a",
          "pcm_s16le",
          str(full_wav),
      ],
      check=True,
  )
  subprocess.run(
      [
          "ffmpeg",
          "-y",
          "-loglevel",
          "error",
          "-i",
          str(full_wav),
          "-c:a",
          "libmp3lame",
          "-b:a",
          "192k",
          str(full_mp3),
      ],
      check=True,
  )
  concat_list.unlink(missing_ok=True)
  return full_wav, full_mp3


def prepare_clone_reference(
    ref_audio: Path, cache_dir: Path
) -> tuple[Path, str]:
  """Cut a clean sentence-aligned 4-9s clip from ref_audio and return (clip, text)."""
  cache_dir.mkdir(parents=True, exist_ok=True)
  clip_path = cache_dir / f"{ref_audio.stem}_clean_clip.wav"
  transcript_cache = cache_dir / f"{ref_audio.stem}_clean_clip.txt"

  if clip_path.exists() and transcript_cache.exists():
    cached_text = transcript_cache.read_text(encoding="utf-8").strip()
    if cached_text:
      return clip_path, cached_text

  load_dotenv(BASE_DIR / ".env")
  api_key = os.getenv("GROQ_API_KEY", "").strip()
  if not api_key:
    raise RuntimeError(
        "GROQ_API_KEY is required to auto-transcribe the reference voice clip."
    )

  with ref_audio.open("rb") as audio_file:
    resp = requests.post(
        GROQ_STT_URL,
        headers={"Authorization": f"Bearer {api_key}"},
        files={"file": (ref_audio.name, audio_file, "audio/wav")},
        data={
            "model": "whisper-large-v3",
            "language": "hi",
            "response_format": "verbose_json",
        },
        timeout=45,
    )
  resp.raise_for_status()
  payload = resp.json()
  segments = payload.get("segments", [])

  if segments:
    start_t = float(segments[0]["start"])
    end_t = float(segments[0]["end"])
    picked_texts = [segments[0]["text"].strip()]
    for seg in segments[1:]:
      if float(seg["end"]) - start_t <= 9.5:
        end_t = float(seg["end"])
        picked_texts.append(seg["text"].strip())
      else:
        break
    raw_ref_text = " ".join(picked_texts).strip()
  else:
    start_t = 0.0
    end_t = min(8.0, get_audio_duration(ref_audio))
    raw_ref_text = payload.get("text", "").strip()

  if not raw_ref_text:
    raise RuntimeError("Groq Whisper returned an empty reference transcript.")

  # Ensure pure Devanagari in ref_text (no English acronyms like IPO)
  ref_text = transliterate_to_devanagari([raw_ref_text])[0]

  subprocess.run(
      [
          "ffmpeg",
          "-y",
          "-loglevel",
          "error",
          "-i",
          str(ref_audio),
          "-ss",
          f"{start_t:.2f}",
          "-to",
          f"{end_t:.2f}",
          "-ar",
          "24000",
          "-ac",
          "1",
          str(clip_path),
      ],
      check=True,
  )
  transcript_cache.write_text(ref_text, encoding="utf-8")
  return clip_path, ref_text


def load_omnivoice_model(voicestudio_dir: Path) -> Any:
  """Import and load OmniVoice (VoiceStudio) model."""
  if voicestudio_dir.exists() and str(voicestudio_dir) not in sys.path:
    sys.path.insert(0, str(voicestudio_dir))

  import torch
  from omnivoice.models.omnivoice import OmniVoice

  device = "cuda" if torch.cuda.is_available() else "cpu"
  dtype = torch.float16 if device == "cuda" else torch.float32
  print(f"[VoiceStudio] Loading OmniVoice model on {device}...")
  model = OmniVoice.from_pretrained(
      "k2-fsa/OmniVoice",
      device_map=device,
      dtype=dtype,
      allow_tokenizer_fallback=True,
  )
  print("[VoiceStudio] OmniVoice ready.")
  return model


def build_segments(script_item: dict[str, Any]) -> list[dict[str, Any]]:
  """Build ordered narration segments (hook -> scenes -> cta)."""
  segments: list[dict[str, Any]] = []
  hook = str(script_item.get("hook", "")).strip()
  if hook:
    segments.append({"key": "00_hook", "label": "hook", "text": hook})

  for scene in script_item.get("scenes", []):
    sid = int(scene.get("id", len(segments) + 1))
    narration = str(scene.get("narration", "")).strip()
    if narration:
      segments.append({
          "key": f"{sid:02d}_scene",
          "label": f"scene_{sid}",
          "scene_id": sid,
          "text": narration,
      })

  cta = str(script_item.get("cta", "")).strip()
  if cta:
    segments.append({"key": "99_cta", "label": "cta", "text": cta})
  return segments


def select_target_script(
    scripts: list[dict[str, Any]], topic_id: int | None
) -> dict[str, Any]:
  """Select script by topic_id, or the first script without audio_manifest."""
  if topic_id is not None:
    for item in scripts:
      if item.get("topic_id") == topic_id:
        return item
    raise ValueError(f"Script for topic_id={topic_id} not found in scripts.json.")

  for item in scripts:
    tid = item.get("topic_id")
    manifest = get_topic_dir(int(tid)) / "audio" / "audio_manifest.json"
    if not manifest.exists():
      return item
  return scripts[-1]


def run(
    topic_id: int | None = None,
    ref_audio: Path = DEFAULT_REF_AUDIO,
    voicestudio_dir: Path = DEFAULT_VOICESTUDIO_DIR,
    speed: float = 0.88,
    transliterate: bool = True,
    max_segments: int | None = None,
    dry_run: bool = False,
) -> int:
  """Main execution flow for Step 3 (voice_agent.py)."""
  scripts = load_all_scripts()
  if not scripts:
    print(
        "[info] No script.json found in output/. Run `python agents/writer_agent.py` "
        "first."
    )
    return 1

  if not ref_audio.exists():
    print(f"[error] Reference voice sample not found: {ref_audio}")
    return 1

  script_item = select_target_script(scripts, topic_id)
  tid = script_item.get("topic_id", 1)
  print(
      f"[info] Preparing voiceover for topic #{tid}: "
      f"{script_item.get('title', script_item.get('topic'))}"
  )
  print(f"[info] Reference voice sample: {ref_audio}")

  segments = build_segments(script_item)
  if max_segments is not None and max_segments > 0:
    segments = segments[:max_segments]
  if not segments:
    print("[error] No narration segments found in script.")
    return 1

  if transliterate:
    print("[info] Converting Hinglish lines to Devanagari for natural Hindi TTS...")
    converted = transliterate_to_devanagari([s["text"] for s in segments])
    for seg, dev_text in zip(segments, converted):
      seg["tts_text"] = dev_text
  else:
    for seg in segments:
      seg["tts_text"] = seg["text"]

  if dry_run:
    print("\n[dry-run] Segments prepared:")
    print(json.dumps(segments, indent=2, ensure_ascii=False))
    return 0

  clip_path, ref_text = prepare_clone_reference(
      ref_audio, REF_AUDIO_DIR / "_ref_cache"
  )
  print(f"[info] Using 8s clone reference ({clip_path.name}): {ref_text}")

  out_dir = get_topic_dir(int(tid)) / "audio"
  out_dir.mkdir(parents=True, exist_ok=True)

  norm_wavs: list[Path] = []
  manifest_segments: list[dict[str, Any]] = []

  try:
    model = load_omnivoice_model(voicestudio_dir)
    from omnivoice.utils.audio import save_audio

    clone_prompt = model.create_voice_clone_prompt(
        ref_audio=str(clip_path),
        ref_text=ref_text,
    )
    for idx, seg in enumerate(segments, start=1):
      raw_wav = out_dir / f"{seg['key']}.raw.wav"
      norm_wav = out_dir / f"{seg['key']}.wav"
      print(f"[{idx}/{len(segments)}] Synthesizing {seg['label']}...")

      audios = model.generate(
          text=seg["tts_text"],
          language="hi",
          voice_clone_prompt=clone_prompt,
          num_step=24,
          speed=speed,
          denoise=True,
      )
      save_audio(str(raw_wav), audios[0], model.sampling_rate)
      normalize_wav(raw_wav, norm_wav)
      raw_wav.unlink(missing_ok=True)

      dur = get_audio_duration(norm_wav)
      norm_wavs.append(norm_wav)
      manifest_segments.append({
          "label": seg["label"],
          "scene_id": seg.get("scene_id"),
          "original_text": seg["text"],
          "tts_text": seg["tts_text"],
          "audio_file": str(norm_wav),
          "duration_sec": dur,
      })
      print(f"    -> {norm_wav.name} ({dur}s)")
  except (ImportError, ModuleNotFoundError) as exc:
    print(f"[VoiceStudio] Local OmniVoice unavailable ({exc}); running OmniVoice on Kaggle GPU...")
    import kaggle_voice_runner

    raw_wavs = kaggle_voice_runner.synthesize_segments_on_kaggle(
        topic_id=int(tid),
        segments=segments,
        clip_path=clip_path,
        ref_text=ref_text,
        speed=speed,
        out_dir=out_dir,
    )
    for seg, raw_wav in zip(segments, raw_wavs):
      norm_wav = out_dir / f"{seg['key']}.wav"
      normalize_wav(raw_wav, norm_wav)
      raw_wav.unlink(missing_ok=True)
      dur = get_audio_duration(norm_wav)
      norm_wavs.append(norm_wav)
      manifest_segments.append({
          "label": seg["label"],
          "scene_id": seg.get("scene_id"),
          "original_text": seg["text"],
          "tts_text": seg["tts_text"],
          "audio_file": str(norm_wav),
          "duration_sec": dur,
      })
      print(f"    -> {norm_wav.name} ({dur}s)")

  full_wav, full_mp3 = concat_audio_segments(norm_wavs, out_dir)
  total_duration = get_audio_duration(full_wav)

  manifest = {
      "topic_id": tid,
      "title": script_item.get("title", ""),
      "ref_audio": str(ref_audio),
      "full_wav": str(full_wav),
      "full_mp3": str(full_mp3),
      "total_duration_sec": total_duration,
      "segments": manifest_segments,
      "created_at": datetime.now(timezone.utc).isoformat(),
  }
  manifest_path = out_dir / "audio_manifest.json"
  manifest_path.write_text(
      json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
      encoding="utf-8",
  )

  print(f"\n[saved] Full narration: {full_mp3} (total: {total_duration}s)")
  print(f"[saved] Audio manifest: {manifest_path}")
  return 0


def parse_args() -> argparse.Namespace:
  """Parse command-line arguments."""
  parser = argparse.ArgumentParser(
      description=(
          "Step 3: Clone Hindi voice via VoiceStudio (OmniVoice) and generate "
          "narration audio for scripts.json."
      )
  )
  parser.add_argument(
      "--topic-id",
      type=int,
      default=None,
      help="Specific topic ID from scripts.json to synthesize.",
  )
  parser.add_argument(
      "--ref-audio",
      type=Path,
      default=Path(os.getenv("VOICE_REF_AUDIO", str(DEFAULT_REF_AUDIO))),
      help="Path to reference voice WAV sample.",
  )
  parser.add_argument(
      "--speed",
      type=float,
      default=0.88,
      help="Speaking speed multiplier (default: 0.88 for calm storytelling).",
  )
  parser.add_argument(
      "--no-transliterate",
      action="store_true",
      help="Pass raw script text without Hinglish->Devanagari conversion.",
  )
  parser.add_argument(
      "--max-segments",
      type=int,
      default=None,
      help="Limit number of segments to synthesize (e.g. 3 for quick test).",
  )
  parser.add_argument(
      "--dry-run",
      action="store_true",
      help="Preview segments & Devanagari text without running TTS.",
  )
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  sys.exit(
      run(
          topic_id=args.topic_id,
          ref_audio=args.ref_audio,
          speed=args.speed,
          transliterate=not args.no_transliterate,
          max_segments=args.max_segments,
          dry_run=args.dry_run,
      )
  )
