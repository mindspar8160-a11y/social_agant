"""
Kaggle Combined Voice + Video Batch Runner (`kaggle_h3_runner.py`).

Runs in **ONE single Kaggle GPU session** when `include_voice=True`:
  - Phase 1: `k2-fsa/OmniVoice` Hindi voice cloning -> `/kaggle/working/audio_out/*.raw.wav` + `voice_durations.json`
  - Phase 2: `MiniMax H3 + Open-H3` video generation using exact Phase 1 durations -> `/kaggle/working/h3_clips/*.mp4`
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kaggle_pipeline as kp
import kaggle_status_agent
from paths import DEFAULT_REF_AUDIO, KAGGLE_NB_DIR, PROJECT_ROOT, REF_AUDIO_DIR, get_topic_dir, load_json_safe
import voice_agent
import json, os

MAX_QUEUE_SEC = 1800  # 30 minutes


def build_batch_shots(topic_id: int) -> list[dict]:
  """Build BATCH_SHOTS payload from topic prompts (and audio_manifest if already present)."""
  tdir = get_topic_dir(topic_id)
  prompts = load_json_safe(tdir / "prompts" / f"topic_{topic_id}_prompts.json")
  manifest = load_json_safe(tdir / "audio" / "audio_manifest.json")
  if not prompts:
    raise FileNotFoundError(f"Missing prompts for topic {topic_id} in {tdir}")

  dur_by_label = {}
  if manifest:
    dur_by_label = {s["label"]: float(s["duration_sec"]) for s in manifest.get("segments", [])}

  shots = []
  for idx, sh in enumerate(prompts.get("shots", [])):
    parent = sh.get("parent_label", sh["label"])
    frac = float(sh.get("frac", 1.0))
    dur = dur_by_label[parent] * frac if parent in dur_by_label else float(sh.get("duration_sec", 8.0))
    shots.append({
        "idx": idx,
        "shot_id": sh["shot_id"],
        "label": parent,
        "frac": frac,
        "cuts": sh.get("cuts", []),
        "duration_sec": round(dur, 2),
        "prompt": sh.get("video_prompt", "").strip(),
    })
  return shots


def _replace_batch_shots(src: str, shots: list[dict]) -> str:
  """Replace the `BATCH_SHOTS = [...]` literal in notebook source (handles nested brackets, multi-line)."""
  m = re.search(r"BATCH_SHOTS\s*=\s*\[", src)
  if not m:
    raise RuntimeError("Could not locate BATCH_SHOTS in notebook Cell 5.")
  start = m.start()
  i = m.end() - 1  # at the opening '['
  depth, in_str, quote, esc = 0, False, "", False
  end = -1
  while i < len(src):
    ch = src[i]
    if in_str:
      if esc:
        esc = False
      elif ch == "\\":
        esc = True
      elif ch == quote:
        in_str = False
    elif ch in ("'", '"'):
      in_str, quote = True, ch
    elif ch == "[":
      depth += 1
    elif ch == "]":
      depth -= 1
      if depth == 0:
        end = i + 1
        break
    i += 1
  if end == -1:
    raise RuntimeError("Unbalanced BATCH_SHOTS list in notebook Cell 5.")
  new_line = f"BATCH_SHOTS = {json.dumps(shots, ensure_ascii=False)}"
  out = src[:start] + new_line + src[end:]
  if "BATCH_SHOTS" not in out or shots[0]["shot_id"] not in out:
    raise RuntimeError("BATCH_SHOTS replacement did not apply.")
  return out


def _prepare_voice_payload(topic_id: int) -> tuple[list[dict[str, Any]], Path, str, dict[str, Any]]:
  """Prepare Devanagari segments + 8s clone reference purely via Python/Groq (no torch)."""
  tdir = get_topic_dir(topic_id)
  script_item = load_json_safe(tdir / "script.json")
  if not script_item:
    raise FileNotFoundError(f"Missing script.json for topic {topic_id} in {tdir}")
  segments = voice_agent.build_segments(script_item)
  converted = voice_agent.transliterate_to_devanagari([s["text"] for s in segments])
  for seg, dev in zip(segments, converted):
    seg["tts_text"] = dev
  clip_path, ref_text = voice_agent.prepare_clone_reference(DEFAULT_REF_AUDIO, REF_AUDIO_DIR / "_ref_cache")
  return segments, clip_path, ref_text, script_item


def _build_omnivoice_cell(segments: list[dict[str, Any]], clip_path: Path, ref_text: str, speed: float = 0.88) -> dict[str, Any]:
  """Create Kaggle notebook cell that synthesizes OmniVoice audio & saves voice_durations.json."""
  ref_b64 = base64.b64encode(clip_path.read_bytes()).decode("ascii")
  segs_payload = [{"key": s["key"], "label": s["label"], "tts_text": s["tts_text"]} for s in segments]

  code = f'''# === PHASE 1: OmniVoice Hindi Voice Cloning ===
import base64, gc, json, os, subprocess, sys, traceback
subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "--no-deps", "git+https://github.com/k2-fsa/OmniVoice.git"])
subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "soundfile", "einops", "pydub", "librosa", "webdataset", "tensorboardX"])
import soundfile as sf
import torch
from omnivoice.models.omnivoice import OmniVoice

os.makedirs("/kaggle/working/audio_out", exist_ok=True)
with open("/kaggle/working/ref.wav", "wb") as f:
    f.write(base64.b64decode({json.dumps(ref_b64)}))

VOICE_SEGMENTS = {json.dumps(segs_payload, ensure_ascii=False)}
REF_TEXT = {json.dumps(ref_text, ensure_ascii=False)}

device = "cuda" if torch.cuda.is_available() else "cpu"
dtype = torch.float16 if device == "cuda" else torch.float32
print(f"[Phase 1/2] Loading k2-fsa/OmniVoice on {{device}}...")
ov_model = OmniVoice.from_pretrained("k2-fsa/OmniVoice", device_map=device, dtype=dtype)
clone_prompt = ov_model.create_voice_clone_prompt(ref_audio="/kaggle/working/ref.wav", ref_text=REF_TEXT)

voice_durations = {{}}
for idx, seg in enumerate(VOICE_SEGMENTS, start=1):
    out_wav = f"/kaggle/working/audio_out/{{seg['key']}}.raw.wav"
    print(f"  [Voice {{idx}}/{{len(VOICE_SEGMENTS)}}] {{seg['label']}}...")
    audios = ov_model.generate(
        text=seg["tts_text"],
        language="hi",
        voice_clone_prompt=clone_prompt,
        num_step=24,
        speed={float(speed)},
        denoise=True,
    )
    import numpy as np
    _wav_arr = audios[0].detach().cpu().numpy().squeeze() if hasattr(audios[0], "detach") else np.asarray(audios[0]).squeeze()
    sf.write(out_wav, _wav_arr, getattr(ov_model, "sampling_rate", 24000))
    info = sf.info(out_wav)
    voice_durations[seg["label"]] = round(float(info.duration), 2)
    print(f"    -> {{seg['key']}}.raw.wav ({{voice_durations[seg['label']]}}s)")

with open("/kaggle/working/voice_durations.json", "w", encoding="utf-8") as f:
    json.dump(voice_durations, f, indent=2)

del ov_model, clone_prompt
gc.collect()
if torch.cuda.is_available():
    torch.cuda.empty_cache()
print("[Phase 1/2] OmniVoice complete, GPU freed for MiniMax H3!")
'''
  return {
      "cell_type": "code",
      "execution_count": None,
      "metadata": {},
      "outputs": [],
      "source": [code],
  }


def run(
    topic_id: int,
    account_tag: str = "main",
    include_voice: bool = False,
    dry_run: bool = False,
) -> int:
  """Push combined (Voice + Video) or Video-only batch to Kaggle MiniMax H3."""
  base_nb = KAGGLE_NB_DIR / "08_minimax_h3_topic3_batch.ipynb"
  if not base_nb.exists():
    raise FileNotFoundError(f"Missing base notebook: {base_nb}")

  batch_shots = build_batch_shots(topic_id)
  nb = json.loads(base_nb.read_text(encoding="utf-8"))

  cell_src = "".join(nb["cells"][5]["source"])
  updated_src = _replace_batch_shots(cell_src, batch_shots)

  # Cell 5's _dur(item) natively reads /kaggle/working/voice_durations.json and applies item["frac"].
  nb["cells"][5]["source"] = [updated_src]

  voice_segments: list[dict[str, Any]] = []
  script_item: dict[str, Any] = {}
  if include_voice:
    voice_segments, clip_path, ref_text, script_item = _prepare_voice_payload(topic_id)
    nb["cells"].insert(0, _build_omnivoice_cell(voice_segments, clip_path, ref_text))

  accounts = kp.load_kaggle_accounts()
  if not accounts:
    raise RuntimeError("No Kaggle accounts configured in .env / environment.")
  ordered_accs = [a for a in accounts if a["tag"] == account_tag] + [
      a for a in accounts if a["tag"] != account_tag
  ]

  if dry_run:
    acc = ordered_accs[0]
    slug = f"{acc['username']}/social-auto-minimax-h3"
    print(f"[kaggle_h3 dry-run] Prepared {slug} (voice={include_voice}, shots={len(batch_shots)})")
    return 0

  max_attempts = len(ordered_accs)
  final_acc = ordered_accs[0]
  final_env = kp.build_kaggle_env(final_acc)
  final_slug = f"{final_acc['username']}/social-auto-minimax-h3"
  last_fail_reason = ""

  for attempt, acc in enumerate(ordered_accs, start=1):
    slug = f"{acc['username']}/social-auto-minimax-h3"
    env = kp.build_kaggle_env(acc)

    stage = PROJECT_ROOT / "_kaggle_stage" / f"nb8_t{topic_id}"
    if stage.exists():
      shutil.rmtree(stage)
    stage.mkdir(parents=True, exist_ok=True)
    nb_name = f"08_minimax_h3_t{topic_id}.ipynb"
    (stage / nb_name).write_text(json.dumps(nb, indent=1), encoding="utf-8")
    (stage / "kernel-metadata.json").write_text(
        json.dumps(
            {
                "id": slug,
                "title": "social-auto-minimax-h3",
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

    try:
      q = subprocess.run(
          ["kaggle", "quota"], env=env, capture_output=True, text=True, timeout=20
      )
      q_txt = (q.stdout or q.stderr).strip()
      if q_txt:
        print(f"[kaggle_h3] Quota ({acc['tag']}): {q_txt}")
    except Exception as _qe:
      print(f"[kaggle_h3] Quota check skipped ({_qe})")

    print(
        f"[kaggle_h3] Attempt {attempt}/{max_attempts}: account={acc['username']} "
        f"(tag={acc['tag']}) -> Pushing {slug} for Topic #{topic_id} "
        f"(gpu=NvidiaTeslaT4, voice={include_voice}, shots={len(batch_shots)})..."
    )
    # The CLI can exit 0 even when Kaggle rejects the push, so read what it says
    push = subprocess.run(
        ["kaggle", "kernels", "push", "-p", str(stage)], env=env, capture_output=True, text=True
    )
    push_log = f"{push.stdout}\n{push.stderr}".strip()
    print(push_log)
    if push.returncode != 0 or "push error" in push_log.lower():
      last_fail_reason = f"push failed on {acc['username']} ({acc['tag']}): {push_log[:300]}"
      print(f"[kaggle_h3 warn] {last_fail_reason}")
      if attempt < max_attempts:
        time.sleep(5)
        continue
      raise RuntimeError(f"Kaggle push failed on all {max_attempts} account(s): {last_fail_reason}")
    status_errors = 0

    t0 = time.time()
    queued_since: float | None = None
    completed = False
    retry_needed = False

    while True:
      out = kaggle_status_agent.get_kernel_status(slug, env)
      mins, secs = divmod(int(time.time() - t0), 60)
      print(f"  [{mins}m {secs}s] {out}")
      status_errors = status_errors + 1 if out.startswith("TRANSIENT") else 0
      if status_errors >= 20:  # about 10 minutes in a row
        last_fail_reason = f"cannot read status of {slug}"
        if attempt < max_attempts:
          print(f"[kaggle_h3 warn] {last_fail_reason}; switching to next Kaggle account...")
          retry_needed = True
          break
        raise RuntimeError(
            f"Cannot read status of {slug}. Check the push message above and the Kaggle username/token."
        )
      if "COMPLETE" in out:
        completed = True
        break
      if "ERROR" in out or "CANCEL" in out:
        last_fail_reason = f"Kaggle kernel {slug} ended with {out}"
        print(f"[kaggle_h3 warn] {last_fail_reason}; fetching tail log...")
        err_excerpt = ""
        tail_excerpt = ""
        with kp.kaggle_env_context(env):
          from kaggle.api.kaggle_api_extended import KaggleApi
          for _wait in (45, 90, 180, 360):
            time.sleep(_wait)
            try:
              _api = KaggleApi()
              _api.authenticate()
              _tmp_l = PROJECT_ROOT / "_kaggle_stage" / "_err_log"
              shutil.rmtree(_tmp_l, ignore_errors=True)
              _api.kernels_output(slug, str(_tmp_l), file_pattern=r"\.log$", quiet=True)
              _found = False
              for _lf in _tmp_l.glob("*.log"):
                _lines = _lf.read_text(encoding="utf-8", errors="ignore").splitlines()
                _found = True
                print("=== KAGGLE LOG: error/failed lines ===")
                _keys = ("Error", "error", "Traceback", "[FAILED]", "[error]", "PASS ", "still missing", "Shots", "OutOfMemory", "Killed", "Forbidden", "AccessDenied")
                err_excerpt = "\n".join(l[:300] for l in _lines if any(k in l for k in _keys))[-6000:]
                tail_excerpt = "\n".join(l[:300] for l in _lines[-60:])
                print(err_excerpt)
                print("=== KAGGLE LOG TAIL (60) ===")
                print(tail_excerpt)
              shutil.rmtree(_tmp_l, ignore_errors=True)
              if _found:
                break
            except Exception as _le:
              print(f"[kaggle_h3 warn] log fetch failed ({_le}); retrying...")
        # Send notebook ERROR directly to Telegram (never sent for QUEUED)
        try:
          import bot_agent
          snippet = (err_excerpt or tail_excerpt or "(Kaggle log could not be fetched — check Kaggle UI)").strip()
          if len(snippet) > 2800:
            snippet = snippet[-2800:]
          tg_msg = (
              f"❌ Kaggle Notebook ERROR\n"
              f"📌 Topic: #{topic_id}\n"
              f"👤 Account tag: {acc['tag']}\n"
              f"📊 Status: {out}\n"
              f"🔗 https://www.kaggle.com/code/{slug}\n\n"
              f"🧾 Error Log:\n{snippet}"
          )
          bot_agent.send_message(tg_msg)
          print(f"[kaggle_h3] Sent ERROR alert to Telegram (tag={acc['tag']}).")
        except Exception as _tge:
          print(f"[kaggle_h3 warn] Telegram error alert failed: {_tge}")
        if attempt < max_attempts:
          print(f"[kaggle_h3] Switching to next Kaggle account after {out} on {acc['username']}...")
          retry_needed = True
          break
        raise RuntimeError(f"{last_fail_reason}. Check its Logs on Kaggle.")
      if "QUEUED" in out:
        if queued_since is None:
          queued_since = time.time()
        elif (time.time() - queued_since) > MAX_QUEUE_SEC:
          last_fail_reason = f"stuck in QUEUED > {MAX_QUEUE_SEC}s on {acc['username']}"
          print(f"[kaggle_h3] {last_fail_reason}! Deleting stuck Kaggle notebook and switching account...")
          kaggle_status_agent.clear_queued_and_running_sessions(account_tag=acc["tag"], target_slug=slug)
          retry_needed = True
          break
      else:
        queued_since = None
      time.sleep(30)

    if completed:
      final_acc, final_env, final_slug = acc, env, slug
      break
    if retry_needed and attempt < max_attempts:
      time.sleep(10)
      continue
    raise RuntimeError(f"All {max_attempts} Kaggle account(s) failed. Last reason: {last_fail_reason}")

  slug, env = final_slug, final_env
  stage = PROJECT_ROOT / "_kaggle_stage" / f"nb8_t{topic_id}"

  tdir = get_topic_dir(topic_id)
  dl_dir = tdir / "videos_h3"
  dl_dir.mkdir(parents=True, exist_ok=True)

  pattern = r"(h3_clips/.*\.mp4|audio_out/.*\.wav)$" if include_voice else r"h3_clips/.*\.mp4$"
  # 30+ clips can span several result pages, so follow the page token
  files: list[str] = []
  with kp.kaggle_env_context(env):
    from kaggle.api.kaggle_api_extended import KaggleApi

    api = KaggleApi()
    api.authenticate()
    token = None
    while True:
      page, token = api.kernels_output(
          slug, str(dl_dir), file_pattern=pattern, quiet=False, page_token=token, page_size=100
      )
      files += page
      if not token:
        break
  print(f"[kaggle_h3] Downloaded {len(files)} file(s) into {dl_dir}")

  clips_dir = dl_dir / "h3_clips"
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
    raise RuntimeError(f"Incomplete/corrupt Kaggle H3 output clips: {', '.join(missing_or_bad)}")

  if include_voice:
    audio_dir = tdir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    dl_audio = dl_dir / "audio_out"
    norm_wavs: list[Path] = []
    manifest_segments: list[dict[str, Any]] = []
    for seg in voice_segments:
      raw_wav = dl_audio / f"{seg['key']}.raw.wav"
      norm_wav = audio_dir / f"{seg['key']}.wav"
      if not raw_wav.exists():
        raise FileNotFoundError(f"Missing Kaggle OmniVoice output: {raw_wav}")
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
    (audio_dir / "audio_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[kaggle_h3] Built audio_manifest.json (total: {total_dur}s)")

  shutil.rmtree(stage, ignore_errors=True)
  return 0


def parse_args() -> argparse.Namespace:
  parser = argparse.ArgumentParser(description="Run Kaggle MiniMax H3 (+ optional OmniVoice) batch.")
  parser.add_argument("--topic-id", type=int, required=True)
  parser.add_argument("--account", default="main")
  parser.add_argument("--include-voice", action="store_true")
  parser.add_argument("--dry-run", action="store_true")
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  sys.exit(run(topic_id=args.topic_id, account_tag=args.account, include_voice=args.include_voice, dry_run=args.dry_run))
