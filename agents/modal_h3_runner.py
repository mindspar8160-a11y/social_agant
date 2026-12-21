"""Modal GPU Runner for OmniVoice + MiniMax H3 (`modal_h3_runner.py`).

Runs the exact same `08_minimax_h3_topic3_batch.ipynb` engine on Modal.com
(`T4:2` by default, zero Kaggle queue, persistent Volume for 41 GB weights)
when `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET` are configured.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kaggle_h3_runner
from paths import DEFAULT_REF_AUDIO, KAGGLE_NB_DIR, get_topic_dir
import voice_agent


def is_configured() -> bool:
  """Return True when Modal credentials are present in environment."""
  return bool(
      os.environ.get("MODAL_TOKEN_ID", "").strip()
      and os.environ.get("MODAL_TOKEN_SECRET", "").strip()
  )


def _load_notebook_scripts(
    batch_shots: list[dict[str, Any]],
    voice_code: str = "",
) -> tuple[str, str, str]:
  """Extract Step 1 and Step 2 code from 08_minimax_h3_topic3_batch.ipynb."""
  base_nb = KAGGLE_NB_DIR / "08_minimax_h3_topic3_batch.ipynb"
  if not base_nb.exists():
    raise FileNotFoundError(f"Missing base notebook: {base_nb}")

  nb = json.loads(base_nb.read_text(encoding="utf-8"))
  step1_code = "".join(nb["cells"][3]["source"])
  step2_raw = "".join(nb["cells"][5]["source"])
  new_shots_line = f"BATCH_SHOTS = {json.dumps(batch_shots, ensure_ascii=False)}"
  step2_code, count = re.subn(
      r"BATCH_SHOTS\s*=\s*\[.*?\]",
      lambda _: new_shots_line,
      step2_raw,
      count=1,
  )
  if count != 1:
    raise RuntimeError("Could not locate BATCH_SHOTS in notebook Cell 5.")
  return voice_code, step1_code, step2_code


def _run_on_modal(
    voice_code: str,
    step1_code: str,
    step2_code: str,
    gpu_spec: str,
) -> dict[str, dict[str, bytes]]:
  """Execute OmniVoice + MiniMax H3 inside a Modal GPU container."""
  import modal

  app = modal.App("social-auto-minimax-h3")
  vol = modal.Volume.from_name("minimax-h3-weights", create_if_missing=True)
  image = (
      modal.Image.debian_slim(python_version="3.11")
      .apt_install("git", "ffmpeg", "libsndfile1")
      .pip_install(
          "torch",
          "torchvision",
          "torchaudio",
          "psutil",
          "requests",
          "huggingface_hub",
          "safetensors",
          "numpy",
          "soundfile",
      )
  )

  @app.function(
      image=image,
      gpu=gpu_spec,
      timeout=7200,
      volumes={"/kaggle/tmp": vol},
  )
  def execute_batch(v_code: str, s1_code: str, s2_code: str) -> dict[str, dict[str, bytes]]:
    import os as _os
    from pathlib import Path as _Path

    _os.makedirs("/kaggle/working", exist_ok=True)
    _os.chdir("/kaggle/working")

    ns: dict[str, Any] = {"__name__": "__main__"}
    if v_code:
      print("[modal_h3] Phase 1: Running OmniVoice...")
      exec(compile(v_code, "omnivoice_cell.py", "exec"), ns)

    print("[modal_h3] Phase 2: Preparing Wan2GP & weights...")
    exec(compile(s1_code, "nb_step1.py", "exec"), ns)
    vol.commit()

    print("[modal_h3] Phase 3: Running MiniMax H3 batch...")
    exec(compile(s2_code, "nb_step2.py", "exec"), ns)

    clips: dict[str, bytes] = {}
    for p in sorted(_Path("/kaggle/working/h3_clips").glob("*.mp4")):
      clips[p.name] = p.read_bytes()

    wavs: dict[str, bytes] = {}
    audio_dir = _Path("/kaggle/working/audio_out")
    if audio_dir.exists():
      for p in sorted(audio_dir.glob("*.raw.wav")):
        wavs[p.name] = p.read_bytes()

    return {"clips": clips, "wavs": wavs}

  with modal.enable_output():
    with app.run():
      return execute_batch.remote(voice_code, step1_code, step2_code)


def run(
    topic_id: int,
    include_voice: bool = False,
    dry_run: bool = False,
) -> int:
  """Run combined (Voice + Video) or Video-only batch on Modal GPU."""
  if not is_configured() and not dry_run:
    raise RuntimeError("Missing MODAL_TOKEN_ID / MODAL_TOKEN_SECRET.")

  batch_shots = kaggle_h3_runner.build_batch_shots(topic_id)
  voice_segments: list[dict[str, Any]] = []
  script_item: dict[str, Any] = {}
  voice_code = ""
  if include_voice:
    voice_segments, clip_path, ref_text, script_item = kaggle_h3_runner._prepare_voice_payload(topic_id)
    voice_code = "".join(
        kaggle_h3_runner._build_omnivoice_cell(voice_segments, clip_path, ref_text)["source"]
    )

  v_code, s1_code, s2_code = _load_notebook_scripts(batch_shots, voice_code)
  gpu_spec = os.environ.get("MODAL_GPU", "T4:2").strip() or "T4:2"

  if dry_run:
    print(f"[modal_h3 dry-run] Prepared Modal {gpu_spec} batch for Topic #{topic_id} (voice={include_voice}, shots={len(batch_shots)})")
    return 0

  print(f"[modal_h3] Launching Modal {gpu_spec} for Topic #{topic_id} (voice={include_voice}, shots={len(batch_shots)})...")
  outputs = _run_on_modal(v_code, s1_code, s2_code, gpu_spec)

  tdir = get_topic_dir(topic_id)
  dl_dir = tdir / "videos_h3"
  clips_dir = dl_dir / "h3_clips"
  clips_dir.mkdir(parents=True, exist_ok=True)
  for name, data in (outputs.get("clips") or {}).items():
    (clips_dir / name).write_bytes(data)

  missing_or_bad: list[str] = []
  for item in batch_shots:
    sid = item["shot_id"]
    mp4_file = clips_dir / f"{sid}.mp4"
    if not mp4_file.exists() or mp4_file.stat().st_size < 10_000:
      missing_or_bad.append(f"{sid} (missing or <10KB)")
      continue
    if shutil.which("ffprobe"):
      probe = subprocess.run(
          ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(mp4_file)],
          capture_output=True, text=True,
      )
      try:
        if probe.returncode != 0 or float(probe.stdout.strip() or 0) <= 0.1:
          missing_or_bad.append(f"{sid} (invalid mp4)")
      except ValueError:
        missing_or_bad.append(f"{sid} (unreadable duration)")
  if missing_or_bad:
    raise RuntimeError(f"Incomplete/corrupt Modal H3 clips: {', '.join(missing_or_bad)}")

  if include_voice:
    audio_dir = tdir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    dl_audio = dl_dir / "audio_out"
    dl_audio.mkdir(parents=True, exist_ok=True)
    for name, data in (outputs.get("wavs") or {}).items():
      (dl_audio / name).write_bytes(data)

    norm_wavs: list[Path] = []
    manifest_segments: list[dict[str, Any]] = []
    for seg in voice_segments:
      raw_wav = dl_audio / f"{seg['key']}.raw.wav"
      norm_wav = audio_dir / f"{seg['key']}.wav"
      if not raw_wav.exists():
        raise FileNotFoundError(f"Missing Modal OmniVoice output: {raw_wav}")
      voice_agent.normalize_wav(raw_wav, norm_wav)
      dur = voice_agent.get_audio_duration(norm_wav)
      norm_wavs.append(norm_wav)
      manifest_segments.append({
          "label": seg["label"],
          "scene_id": seg.get("scene_id"),
          "original_text": seg["text"],
          "tts_text": seg["tts_text"],
          "audio_file": str(norm_wav),
          "duration_sec": dur,
      })
    shutil.rmtree(dl_audio, ignore_errors=True)
    full_wav, full_mp3 = voice_agent.concat_audio_segments(norm_wavs, audio_dir)
    total_dur = voice_agent.get_audio_duration(full_wav)
    manifest = {
        "topic_id": topic_id,
        "title": script_item.get("title", ""),
        "ref_audio": str(DEFAULT_REF_AUDIO),
        "full_wav": str(full_wav),
        "full_mp3": str(full_mp3),
        "total_duration_sec": total_dur,
        "segments": manifest_segments,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    (audio_dir / "audio_manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"[modal_h3] Built audio_manifest.json (total: {total_dur}s)")

  return 0


def parse_args() -> argparse.Namespace:
  parser = argparse.ArgumentParser(description="Run Modal MiniMax H3 (+ optional OmniVoice) batch.")
  parser.add_argument("--topic-id", type=int, required=True)
  parser.add_argument("--include-voice", action="store_true")
  parser.add_argument("--dry-run", action="store_true")
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  sys.exit(run(topic_id=args.topic_id, include_voice=args.include_voice, dry_run=args.dry_run))
