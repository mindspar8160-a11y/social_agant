"""
Kaggle MiniMax H3 Batch Runner (`kaggle_h3_runner.py`).

Takes any `--topic-id`, injects its `topic_<id>_prompts.json` + `audio_manifest.json`
durations into `kaggle_notebooks/08_minimax_h3_topic3_batch.ipynb`, pushes to Kaggle
`GPU T4 x2`, waits for completion, and downloads only `h3_clips/*.mp4`.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kaggle_pipeline as kp
import kaggle_status_agent
from paths import KAGGLE_NB_DIR, PROJECT_ROOT, get_topic_dir, load_json_safe

MAX_QUEUE_SEC = 900  # 15 minutes


def build_batch_shots(topic_id: int) -> list[dict]:
  """Build BATCH_SHOTS payload from topic prompts and exact audio durations."""
  tdir = get_topic_dir(topic_id)
  prompts = load_json_safe(tdir / "prompts" / f"topic_{topic_id}_prompts.json")
  manifest = load_json_safe(tdir / "audio" / "audio_manifest.json")
  if not prompts or not manifest:
    raise FileNotFoundError(f"Missing prompts or audio_manifest.json for topic {topic_id} in {tdir}")

  dur_by_label = {s["label"]: float(s["duration_sec"]) for s in manifest.get("segments", [])}
  shots = []
  for idx, sh in enumerate(prompts.get("shots", [])):
    dur = dur_by_label.get(sh["label"], float(sh.get("duration_sec", 8.0)))
    shots.append({
        "idx": idx,
        "shot_id": sh["shot_id"],
        "label": sh["label"],
        "duration_sec": round(dur, 2),
        "prompt": f"{sh.get('video_prompt', '')} {sh.get('image_prompt', '')[:180]}".strip(),
    })
  return shots


def run(topic_id: int, account_tag: str = "main", dry_run: bool = False) -> int:
  """Push topic batch to Kaggle MiniMax H3 and download generated clips."""
  base_nb = KAGGLE_NB_DIR / "08_minimax_h3_topic3_batch.ipynb"
  if not base_nb.exists():
    raise FileNotFoundError(f"Missing base notebook: {base_nb}")

  batch_shots = build_batch_shots(topic_id)
  nb = json.loads(base_nb.read_text(encoding="utf-8"))

  cell_src = "".join(nb["cells"][5]["source"])
  new_shots_line = f"BATCH_SHOTS = {json.dumps(batch_shots, ensure_ascii=False)}"
  updated_src, count = re.subn(r"BATCH_SHOTS\s*=\s*\[.*?\]", new_shots_line, cell_src, count=1)
  if count != 1:
    raise RuntimeError("Could not locate BATCH_SHOTS in notebook Cell 5.")
  nb["cells"][5]["source"] = [updated_src]

  accounts = kp.load_kaggle_accounts()
  if not accounts:
    raise RuntimeError("No Kaggle accounts configured in .env / environment.")
  acc = next((a for a in accounts if a["tag"] == account_tag), accounts[0])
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
              "dataset_sources": [],
              "competition_sources": [],
              "kernel_sources": [],
              "model_sources": [],
          },
          indent=2,
      ),
      encoding="utf-8",
  )

  if dry_run:
    print(f"[kaggle_h3 dry-run] Prepared {stage} for {slug} ({len(batch_shots)} shots)")
    return 0

  print(f"[kaggle_h3] Pushing {slug} for Topic #{topic_id} ({len(batch_shots)} shots)...")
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
      raise RuntimeError(f"Kaggle kernel failed: {out}")
    if "QUEUED" in out:
      if queued_since is None:
        queued_since = time.time()
      elif (time.time() - queued_since) > MAX_QUEUE_SEC:
        print(f"[kaggle_h3] Stuck in QUEUED > {MAX_QUEUE_SEC}s! Clearing all stuck sessions...")
        kaggle_status_agent.clear_queued_and_running_sessions(account_tag=acc["tag"], target_slug=slug)
        raise RuntimeError(f"Kaggle kernel {slug} exceeded {MAX_QUEUE_SEC}s QUEUED limit and was cancelled.")
    else:
      queued_since = None
    time.sleep(30)

  tdir = get_topic_dir(topic_id)
  dl_dir = tdir / "videos_h3"
  dl_dir.mkdir(parents=True, exist_ok=True)

  os.environ.update(env)
  from kaggle.api.kaggle_api_extended import KaggleApi

  api = KaggleApi()
  api.authenticate()
  files, _ = api.kernels_output(
      slug,
      str(dl_dir),
      file_pattern=r"h3_clips/.*\.mp4$",
      quiet=False,
      page_size=100,
  )
  print(f"[kaggle_h3] Downloaded {len(files)} clip(s) into {dl_dir}")
  shutil.rmtree(stage, ignore_errors=True)
  return 0


def parse_args() -> argparse.Namespace:
  parser = argparse.ArgumentParser(description="Run Kaggle MiniMax H3 batch for a topic.")
  parser.add_argument("--topic-id", type=int, required=True)
  parser.add_argument("--account", default="main")
  parser.add_argument("--dry-run", action="store_true")
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  sys.exit(run(topic_id=args.topic_id, account_tag=args.account, dry_run=args.dry_run))
