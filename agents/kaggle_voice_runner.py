"""
Kaggle OmniVoice Runner (`kaggle_voice_runner.py`).

Runs `k2-fsa/OmniVoice` Hindi voice cloning on Kaggle GPU when `torch` or
local VoiceStudio is unavailable (e.g. inside GitHub Actions `ubuntu-latest`).
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kaggle_pipeline as kp
import kaggle_status_agent
from paths import PROJECT_ROOT

MAX_QUEUE_SEC = 1500  # 25 minutes


def synthesize_segments_on_kaggle(
    topic_id: int,
    segments: list[dict[str, Any]],
    clip_path: Path,
    ref_text: str,
    speed: float,
    out_dir: Path,
    account_tag: str = "main",
) -> list[Path]:
  """Run OmniVoice voice cloning on Kaggle GPU and download raw segment WAVs."""
  ref_b64 = base64.b64encode(clip_path.read_bytes()).decode("ascii")
  segs_payload = [{"key": s["key"], "tts_text": s["tts_text"]} for s in segments]

  cell_code = f'''import base64, json, os, subprocess, sys
subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "--no-deps", "git+https://github.com/k2-fsa/OmniVoice.git"])
subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "soundfile", "einops", "pydub", "librosa", "webdataset", "tensorboardX"])
import soundfile as sf
import torch
from omnivoice.models.omnivoice import OmniVoice

os.makedirs("/kaggle/working/audio_out", exist_ok=True)
with open("/kaggle/working/ref.wav", "wb") as f:
    f.write(base64.b64decode({json.dumps(ref_b64)}))

SEGMENTS = {json.dumps(segs_payload, ensure_ascii=False)}
REF_TEXT = {json.dumps(ref_text, ensure_ascii=False)}
SPEED = {float(speed)}

device = "cuda" if torch.cuda.is_available() else "cpu"
dtype = torch.float16 if device == "cuda" else torch.float32
print(f"[OmniVoice Kaggle] Loading k2-fsa/OmniVoice on {{device}}...")
model = OmniVoice.from_pretrained("k2-fsa/OmniVoice", device_map=device, dtype=dtype)
clone_prompt = model.create_voice_clone_prompt(ref_audio="/kaggle/working/ref.wav", ref_text=REF_TEXT)

for idx, seg in enumerate(SEGMENTS, start=1):
    out_wav = f"/kaggle/working/audio_out/{{seg['key']}}.raw.wav"
    print(f"[{{idx}}/{{len(SEGMENTS)}}] Generating {{seg['key']}}...")
    audios = model.generate(
        text=seg["tts_text"],
        language="hi",
        voice_clone_prompt=clone_prompt,
        num_step=24,
        speed=SPEED,
        denoise=True,
    )
    import numpy as np
    _wav_arr = audios[0].detach().cpu().numpy().squeeze() if hasattr(audios[0], "detach") else np.asarray(audios[0]).squeeze()
    sf.write(out_wav, _wav_arr, getattr(model, "sampling_rate", 24000))
    print("Saved:", out_wav)
print("=== OMNIVOICE KAGGLE DONE ===")
'''

  nb = {
      "cells": [
          {
              "cell_type": "code",
              "execution_count": None,
              "metadata": {},
              "outputs": [],
              "source": [cell_code],
          }
      ],
      "metadata": {
          "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
          "language_info": {"name": "python", "version": "3.11"},
      },
      "nbformat": 4,
      "nbformat_minor": 5,
  }

  accounts = kp.load_kaggle_accounts()
  if not accounts:
    raise RuntimeError("No Kaggle accounts configured in .env / GitHub Secrets.")
  acc = next((a for a in accounts if a["tag"] == account_tag), accounts[0])
  slug = f"{acc['username']}/social-auto-omnivoice"
  env = kp.build_kaggle_env(acc)

  stage = PROJECT_ROOT / "_kaggle_stage" / f"omnivoice_t{topic_id}"
  if stage.exists():
    shutil.rmtree(stage)
  stage.mkdir(parents=True, exist_ok=True)
  nb_name = f"omnivoice_t{topic_id}.ipynb"
  (stage / nb_name).write_text(json.dumps(nb, indent=1), encoding="utf-8")
  (stage / "kernel-metadata.json").write_text(
      json.dumps(
          {
              "id": slug,
              "title": "social-auto-omnivoice",
              "code_file": nb_name,
              "language": "python",
              "kernel_type": "notebook",
              "is_private": True,
              "enable_gpu": True,
              "enable_tpu": False,
              "enable_internet": True,
              "machine_shape": "NvidiaTeslaT4",
              "dataset_sources": [],
              "competition_sources": [],
              "kernel_sources": [],
              "model_sources": [],
          },
          indent=2,
      ),
      encoding="utf-8",
  )

  print(f"[kaggle_voice] Pushing {slug} for Topic #{topic_id} ({len(segments)} segments)...")
  subprocess.run(["kaggle", "kernels", "push", "-p", str(stage)], env=env, check=True)

  t0 = time.time()
  queued_since: float | None = None
  while True:
    out = kaggle_status_agent.get_kernel_status(slug, env)
    mins, secs = divmod(int(time.time() - t0), 60)
    print(f"  [{mins}m {secs}s] {out}")
    if "COMPLETE" in out:
      break
    if "ERROR" in out or "CANCEL" in out:
      raise RuntimeError(f"Kaggle OmniVoice kernel failed: {out}")
    if "QUEUED" in out:
      if queued_since is None:
        queued_since = time.time()
      elif (time.time() - queued_since) > MAX_QUEUE_SEC:
        kaggle_status_agent.clear_queued_and_running_sessions(account_tag=acc["tag"], target_slug=slug)
        raise RuntimeError(f"Kaggle OmniVoice {slug} exceeded {MAX_QUEUE_SEC}s QUEUED limit and was cancelled.")
    else:
      queued_since = None
    time.sleep(20)

  os.environ.update(env)
  from kaggle.api.kaggle_api_extended import KaggleApi

  api = KaggleApi()
  api.authenticate()
  api.kernels_output(
      slug,
      str(out_dir),
      file_pattern=r"audio_out/.*\.wav$",
      quiet=False,
      page_size=100,
  )
  shutil.rmtree(stage, ignore_errors=True)

  dl_root = out_dir / "audio_out"
  downloaded: list[Path] = []
  for seg in segments:
    src = dl_root / f"{seg['key']}.raw.wav"
    dst = out_dir / f"{seg['key']}.raw.wav"
    if not src.exists():
      raise FileNotFoundError(f"Missing synthesized Kaggle audio: {src}")
    shutil.move(str(src), str(dst))
    downloaded.append(dst)
  shutil.rmtree(dl_root, ignore_errors=True)
  return downloaded
