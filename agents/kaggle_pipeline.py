"""
Automated Kaggle 2-Notebook Runner + Timing Calculator (`kaggle_pipeline.py`).

Runs:
  1. Notebook 1 (`01_generate_images.ipynb`) on Kaggle GPU -> downloads images
  2. Notebook 2 (`02_animate_videos.ipynb`) on Kaggle GPU (linked to Notebook 1) -> downloads MP4s
  3. `editor_agent.py` locally -> merges clips + voiceover into `output/topic_<id>_final.mp4`
  4. Saves exact per-stage & total time in `output/topic_<id>_timing.json`.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import zipfile

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent))
import editor_agent
from paths import KAGGLE_NB_DIR, PROJECT_ROOT, get_topic_dir

BASE_DIR = PROJECT_ROOT
NB_DIR = KAGGLE_NB_DIR

DEFAULT_KAGGLE_USER = "valasagarmeramanbhai"


def fmt_duration(seconds: float) -> str:
  """Format seconds into Xm Ys."""
  mins, secs = divmod(int(round(seconds)), 60)
  return f"{mins}m {secs}s" if mins else f"{secs}s"


def load_kaggle_accounts() -> list[dict[str, str]]:
  """Load Kaggle accounts into paired ordered lists (usernames[i] <-> apis[i]).

  Order: primary (''), '_N', '_J', then any additional KAGGLE_USERNAME_* suffixes
  sorted alphabetically. Deduplicates identical (username, api) pairs so each
  retry attempt always uses a distinct Kaggle account.
  """
  load_dotenv(BASE_DIR / ".env")
  priority = ["", "_N", "_J"]
  extras = sorted(
      k[len("KAGGLE_USERNAME"):]
      for k in os.environ
      if k.startswith("KAGGLE_USERNAME_") and k[len("KAGGLE_USERNAME"):] not in priority
  )
  suffixes = priority + extras

  usernames: list[str] = []
  apis: list[str] = []
  tags: list[str] = []
  seen_pairs: set[tuple[str, str]] = set()

  for suf in suffixes:
    user = os.getenv(f"KAGGLE_USERNAME{suf}", "").strip()
    token = os.getenv(f"KAGGLE_API{suf}", "").strip()
    if not user:
      continue
    if suf == "" and not token:
      tok_file = Path.home() / ".kaggle" / "access_token"
      if tok_file.exists():
        token = tok_file.read_text(encoding="utf-8").strip()
    if not token:
      print(f"[kaggle warn] Skipping account suffix '{suf or 'main'}' ({user}): missing API token.")
      continue
    pair = (user, token)
    if pair in seen_pairs:
      print(f"[kaggle warn] Skipping duplicate Kaggle account '{user}' (suffix '{suf or 'main'}').")
      continue
    seen_pairs.add(pair)
    usernames.append(user)
    apis.append(token)
    tags.append(suf.lstrip("_") or "main")

  accounts = [
      {"tag": tags[i], "username": usernames[i], "token": apis[i]}
      for i in range(min(len(usernames), len(apis)))
  ]
  if accounts:
    summary = ", ".join(f"[{i + 1}] {a['username']} ({a['tag']})" for i, a in enumerate(accounts))
    print(f"[kaggle] Loaded {len(accounts)} distinct account(s): {summary}")
  return accounts


def build_kaggle_env(account: dict[str, str] | None) -> dict[str, str]:
  """Create a strictly isolated env with KAGGLE_CONFIG_DIR for one Kaggle account."""
  env = os.environ.copy()
  if not account:
    return env

  for stale_key in ("KAGGLE_API_TOKEN", "KAGGLE_KEY", "KAGGLE_USERNAME", "KAGGLE_CONFIG_DIR"):
    env.pop(stale_key, None)

  cfg_dir = BASE_DIR / "_kaggle_stage" / f"_cfg_{account['tag']}"
  cfg_dir.mkdir(parents=True, exist_ok=True)
  # Remove any stale auth file from the other credential format.
  for old_file in ("access_token", "kaggle.json"):
    old_path = cfg_dir / old_file
    if old_path.exists():
      old_path.unlink()

  token = account["token"]
  if token.startswith("KGAT_"):
    (cfg_dir / "access_token").write_text(token, encoding="utf-8")
    env["KAGGLE_API_TOKEN"] = token
  else:
    (cfg_dir / "kaggle.json").write_text(
        json.dumps({"username": account["username"], "key": token}),
        encoding="utf-8",
    )
    env["KAGGLE_KEY"] = token
  env["KAGGLE_CONFIG_DIR"] = str(cfg_dir)
  env["KAGGLE_USERNAME"] = account["username"]
  return env


class kaggle_env_context:
  """Temporarily apply an account env to os.environ without leaking across attempts."""

  def __init__(self, env: dict[str, str]) -> None:
    self._env = env
    self._keys = ("KAGGLE_API_TOKEN", "KAGGLE_KEY", "KAGGLE_USERNAME", "KAGGLE_CONFIG_DIR")
    self._backup: dict[str, str | None] = {}

  def __enter__(self) -> dict[str, str]:
    for k in self._keys:
      self._backup[k] = os.environ.get(k)
      if k in self._env:
        os.environ[k] = self._env[k]
      else:
        os.environ.pop(k, None)
    return self._env

  def __exit__(self, exc_type, exc, tb) -> None:
    for k, old_val in self._backup.items():
      if old_val is None:
        os.environ.pop(k, None)
      else:
        os.environ[k] = old_val


def prepare_notebook_push(
    src_ipynb: Path,
    stage_dir: Path,
    kernel_slug: str,
    title: str,
    prompts_path: Path,
    topic_id: int,
    kernel_sources: list[str] | None = None,
    shot_start: int = 0,
    shot_end: int | None = None,
) -> Path:
  """Copy notebook, inject prompts JSON cell, and write kernel-metadata.json."""
  if stage_dir.exists():
    shutil.rmtree(stage_dir)
  stage_dir.mkdir(parents=True, exist_ok=True)

  nb = json.loads(src_ipynb.read_text(encoding="utf-8"))
  prompts_data = json.loads(prompts_path.read_text(encoding="utf-8"))

  # Sync each shot's duration_sec with exact WAV durations from audio_manifest.json
  manifest_path = get_topic_dir(topic_id) / "audio" / "audio_manifest.json"
  if manifest_path.exists():
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    dur_map = {
        s.get("label"): float(s.get("duration_sec", 0.0))
        for s in manifest.get("segments", [])
        if s.get("duration_sec")
    }
    for shot in prompts_data.get("shots", []):
      if shot.get("label") in dur_map:
        shot["duration_sec"] = dur_map[shot["label"]]
    prompts_path.write_text(
        json.dumps(prompts_data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
  prompts_text = json.dumps(prompts_data, indent=2, ensure_ascii=False)

  inject_cell = {
      "cell_type": "code",
      "execution_count": None,
      "metadata": {},
      "outputs": [],
      "source": [
          "from pathlib import Path\n",
          f"_p = Path('/kaggle/working/topic_{topic_id}_prompts.json')\n",
          f"_p.write_text({json.dumps(prompts_text)}, encoding='utf-8')\n",
          "print('Injected prompts:', _p)\n",
      ],
  }
  # Insert right after the pip install cell (index 2)
  nb["cells"].insert(2, inject_cell)

  # Update TOPIC_ID and optional slice inside cells
  for cell in nb["cells"]:
    if cell.get("cell_type") == "code":
      cell["source"] = [
          line.replace("TOPIC_ID = 1", f"TOPIC_ID = {topic_id}")
          .replace("SHOT_START = 0", f"SHOT_START = {shot_start}")
          .replace("SHOT_END = None", f"SHOT_END = {repr(shot_end)}")
          for line in cell.get("source", [])
      ]

  dest_ipynb = stage_dir / src_ipynb.name
  dest_ipynb.write_text(
      json.dumps(nb, indent=1, ensure_ascii=False) + "\n",
      encoding="utf-8",
  )

  metadata = {
      "id": kernel_slug,
      "title": title,
      "code_file": src_ipynb.name,
      "language": "python",
      "kernel_type": "notebook",
      "is_private": True,
      "enable_gpu": True,
      "enable_tpu": False,
      "enable_internet": True,
      "machine_shape": "NvidiaTeslaT4",
      "dataset_sources": [],
      "competition_sources": [],
      "kernel_sources": kernel_sources or [],
      "model_sources": [],
  }
  (stage_dir / "kernel-metadata.json").write_text(
      json.dumps(metadata, indent=2) + "\n",
      encoding="utf-8",
  )
  return stage_dir


def push_and_wait(
    stage_dir: Path,
    kernel_slug: str,
    poll_sec: int = 20,
    env: dict[str, str] | None = None,
) -> float:
  """Push a Kaggle kernel, poll until complete, and return elapsed seconds."""
  t0 = time.perf_counter()
  print(f"[kaggle] Pushing {kernel_slug}...")
  subprocess.run(
      ["kaggle", "kernels", "push", "-p", str(stage_dir)],
      check=True,
      env=env,
  )

  # Brief initial delay so Kaggle registers the new run
  time.sleep(8)
  while True:
    res = subprocess.run(
        ["kaggle", "kernels", "status", kernel_slug],
        capture_output=True,
        text=True,
        env=env,
    )
    status_line = (res.stdout + " " + res.stderr).strip()
    elapsed = time.perf_counter() - t0
    print(f"  [{fmt_duration(elapsed)}] {status_line}")

    lower = status_line.lower()
    if "complete" in lower:
      return round(elapsed, 2)
    if "error" in lower or "cancel" in lower:
      raise RuntimeError(f"Kaggle kernel {kernel_slug} failed: {status_line}")
    time.sleep(poll_sec)


def download_and_unzip(
    kernel_slug: str,
    dest_dir: Path,
    zip_name: str,
    env: dict[str, str] | None = None,
) -> None:
  """Download kernel outputs and extract zip_name into dest_dir."""
  dest_dir.mkdir(parents=True, exist_ok=True)
  subprocess.run(
      ["kaggle", "kernels", "output", kernel_slug, "-p", str(dest_dir)],
      check=True,
      env=env,
  )
  zip_path = dest_dir / zip_name
  if zip_path.exists():
    with zipfile.ZipFile(zip_path, "r") as zf:
      zf.extractall(dest_dir)
    print(f"[kaggle] Extracted {zip_name} -> {dest_dir}")


def run_parallel_combined(topic_id: int = 1) -> int:
  """Split shots across all configured Kaggle accounts in .env and run in parallel."""
  accounts = load_kaggle_accounts()
  if not accounts:
    print("[error] No Kaggle accounts configured in .env.")
    return 1

  tdir = get_topic_dir(topic_id)
  prompts_path = tdir / "prompts" / f"topic_{topic_id}_prompts.json"
  if not prompts_path.exists():
    print(f"[error] Missing {prompts_path}. Run director_agent.py first.")
    return 1

  total_start = time.perf_counter()
  prompts_data = json.loads(prompts_path.read_text(encoding="utf-8"))
  n_shots = len(prompts_data.get("shots", []))
  n_acc = len(accounts)
  chunk = (n_shots + n_acc - 1) // n_acc

  print(
      f"[parallel] Running {n_shots} shots across {n_acc} Kaggle account(s): "
      + ", ".join(f"{a['username']} ({a['tag']})" for a in accounts)
  )

  img_dest = tdir / "images"
  vid_dest = tdir / "videos"

  def worker(idx: int, acc: dict[str, str]) -> dict[str, object]:
    start = idx * chunk
    end = min(n_shots, (idx + 1) * chunk)
    if start >= n_shots:
      return {"account": acc["username"], "skipped": True}
    slug = f"{acc['username']}/social-auto-combined-p{idx + 1}"
    stage_dir = BASE_DIR / "_kaggle_stage" / f"nb3_p{idx + 1}_{acc['tag']}"
    env = build_kaggle_env(acc)
    prepare_notebook_push(
        src_ipynb=NB_DIR / "03_combined_image_and_video.ipynb",
        stage_dir=stage_dir,
        kernel_slug=slug,
        title=f"social-auto-combined-p{idx + 1}",
        prompts_path=prompts_path,
        topic_id=topic_id,
        shot_start=start,
        shot_end=end,
    )
    sec = push_and_wait(stage_dir, slug, env=env)
    part_dir = BASE_DIR / "_kaggle_stage" / f"out_p{idx + 1}"
    download_and_unzip(slug, part_dir, f"topic_{topic_id}_videos.zip", env=env)
    img_zip = part_dir / f"topic_{topic_id}_images.zip"
    if img_zip.exists():
      img_dest.mkdir(parents=True, exist_ok=True)
      with zipfile.ZipFile(img_zip, "r") as zf:
        zf.extractall(img_dest)
    vid_dest.mkdir(parents=True, exist_ok=True)
    for mp4 in part_dir.glob("*.mp4"):
      shutil.copy2(mp4, vid_dest / mp4.name)
    return {"account": acc["username"], "shots": f"{start}:{end}", "sec": sec}

  with ThreadPoolExecutor(max_workers=n_acc) as pool:
    results = list(pool.map(lambda p: worker(p[0], p[1]), enumerate(accounts)))

  t_merge = time.perf_counter()
  rc = editor_agent.run(topic_id=topic_id)
  if rc != 0:
    return rc
  merge_sec = round(time.perf_counter() - t_merge, 2)
  total_sec = round(time.perf_counter() - total_start, 2)

  timing = {
      "topic_id": topic_id,
      "mode": "parallel_combined",
      "workers": results,
      "merge_sec": merge_sec,
      "total_sec": total_sec,
      "total_human": fmt_duration(total_sec),
      "final_video": str(tdir / f"topic_{topic_id}_final.mp4"),
      "completed_at": datetime.now(timezone.utc).isoformat(),
  }
  (tdir / f"topic_{topic_id}_timing.json").write_text(
      json.dumps(timing, indent=2) + "\n", encoding="utf-8"
  )
  print("\n=== PARALLEL TIMING REPORT ===")
  print(json.dumps(timing, indent=2))
  return 0


def run_combined(
    topic_id: int = 1,
    kaggle_user: str = DEFAULT_KAGGLE_USER,
) -> int:
  """Execute combined 1-notebook Kaggle pipeline + local video assembly."""
  tdir = get_topic_dir(topic_id)
  prompts_path = tdir / "prompts" / f"topic_{topic_id}_prompts.json"
  if not prompts_path.exists():
    print(f"[error] Missing {prompts_path}. Run director_agent.py first.")
    return 1

  total_start = time.perf_counter()
  comb_slug = f"{kaggle_user}/social-auto-combined"
  stage_dir = BASE_DIR / "_kaggle_stage" / "nb3_combined"

  prepare_notebook_push(
      src_ipynb=NB_DIR / "03_combined_image_and_video.ipynb",
      stage_dir=stage_dir,
      kernel_slug=comb_slug,
      title="social-auto-combined",
      prompts_path=prompts_path,
      topic_id=topic_id,
  )
  kaggle_sec = push_and_wait(stage_dir, comb_slug)

  img_dest = tdir / "images"
  vid_dest = tdir / "videos"
  download_and_unzip(comb_slug, vid_dest, f"topic_{topic_id}_videos.zip")
  img_zip = vid_dest / f"topic_{topic_id}_images.zip"
  if img_zip.exists():
    img_dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(img_zip, "r") as zf:
      zf.extractall(img_dest)

  t_merge = time.perf_counter()
  rc = editor_agent.run(topic_id=topic_id)
  if rc != 0:
    return rc
  merge_sec = round(time.perf_counter() - t_merge, 2)

  total_sec = round(time.perf_counter() - total_start, 2)
  timing = {
      "topic_id": topic_id,
      "mode": "combined_single_notebook",
      "kaggle_gpu_sec": kaggle_sec,
      "kaggle_gpu_human": fmt_duration(kaggle_sec),
      "merge_sec": merge_sec,
      "merge_human": fmt_duration(merge_sec),
      "total_sec": total_sec,
      "total_human": fmt_duration(total_sec),
      "final_video": str(tdir / f"topic_{topic_id}_final.mp4"),
      "completed_at": datetime.now(timezone.utc).isoformat(),
  }
  (tdir / f"topic_{topic_id}_timing.json").write_text(
      json.dumps(timing, indent=2) + "\n", encoding="utf-8"
  )
  print("\n=== TIMING REPORT ===")
  print(json.dumps(timing, indent=2))
  return 0


def run(
    topic_id: int = 1,
    kaggle_user: str = DEFAULT_KAGGLE_USER,
    skip_images: bool = False,
) -> int:
  """Execute full Kaggle 2-notebook pipeline + local video assembly."""
  tdir = get_topic_dir(topic_id)
  prompts_path = tdir / "prompts" / f"topic_{topic_id}_prompts.json"
  if not prompts_path.exists():
    print(f"[error] Missing {prompts_path}. Run director_agent.py first.")
    return 1

  total_start = time.perf_counter()
  img_slug = f"{kaggle_user}/social-auto-images"
  vid_slug = f"{kaggle_user}/social-auto-videos"
  stage_root = BASE_DIR / "_kaggle_stage"

  # --- Stage 1: Notebook 1 (Images) ---
  img_dest = tdir / "images"
  if skip_images:
    print(f"[kaggle] Downloading completed outputs from {img_slug}...")
    download_and_unzip(img_slug, img_dest, f"topic_{topic_id}_images.zip")
    log_file = img_dest / "social-auto-images.log"
    image_gen_sec = 0.0
    if log_file.exists():
      try:
        entries = json.loads(log_file.read_text(encoding="utf-8"))
        if entries:
          image_gen_sec = round(float(entries[-1].get("time", 0.0)), 2)
      except Exception:
        pass
  else:
    img_stage = prepare_notebook_push(
        src_ipynb=NB_DIR / "01_generate_images.ipynb",
        stage_dir=stage_root / "nb1_images",
        kernel_slug=img_slug,
        title="social-auto-images",
        prompts_path=prompts_path,
        topic_id=topic_id,
    )
    image_gen_sec = push_and_wait(img_stage, img_slug)
    download_and_unzip(img_slug, img_dest, f"topic_{topic_id}_images.zip")

  # --- Stage 2: Notebook 2 (Videos) ---
  vid_stage = prepare_notebook_push(
      src_ipynb=NB_DIR / "02_animate_videos.ipynb",
      stage_dir=stage_root / "nb2_videos",
      kernel_slug=vid_slug,
      title="social-auto-videos",
      prompts_path=prompts_path,
      topic_id=topic_id,
      kernel_sources=[img_slug],
  )
  video_gen_sec = push_and_wait(vid_stage, vid_slug)
  vid_dest = tdir / "videos"
  download_and_unzip(vid_slug, vid_dest, f"topic_{topic_id}_videos.zip")

  # --- Stage 3: Final Video Assembly ---
  t_merge = time.perf_counter()
  rc = editor_agent.run(topic_id=topic_id)
  if rc != 0:
    return rc
  merge_sec = round(time.perf_counter() - t_merge, 2)

  total_sec = round(image_gen_sec + video_gen_sec + merge_sec, 2)
  timing = {
      "topic_id": topic_id,
      "kaggle_user": kaggle_user,
      "image_gen_sec": image_gen_sec,
      "image_gen_human": fmt_duration(image_gen_sec),
      "video_gen_sec": video_gen_sec,
      "video_gen_human": fmt_duration(video_gen_sec),
      "merge_sec": merge_sec,
      "merge_human": fmt_duration(merge_sec),
      "total_sec": total_sec,
      "total_human": fmt_duration(total_sec),
      "final_video": str(tdir / f"topic_{topic_id}_final.mp4"),
      "completed_at": datetime.now(timezone.utc).isoformat(),
  }
  timing_path = tdir / f"topic_{topic_id}_timing.json"
  timing_path.write_text(json.dumps(timing, indent=2) + "\n", encoding="utf-8")

  print("\n=== TIMING REPORT ===")
  print(json.dumps(timing, indent=2))
  return 0


def parse_args() -> argparse.Namespace:
  """Parse command-line arguments."""
  parser = argparse.ArgumentParser(
      description="Run Kaggle Image + Video notebooks and assemble final MP4."
  )
  parser.add_argument("--topic-id", type=int, default=1)
  parser.add_argument("--user", default=DEFAULT_KAGGLE_USER)
  parser.add_argument(
      "--skip-images",
      action="store_true",
      help="Reuse already-completed Notebook 1 images and run Notebook 2 + Editor.",
  )
  parser.add_argument(
      "--combined",
      action="store_true",
      help="Use 03_combined_image_and_video.ipynb (single Kaggle GPU session).",
  )
  parser.add_argument(
      "--parallel",
      action="store_true",
      help="Split shots across all Kaggle accounts in .env (main, N, J) in parallel.",
  )
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  if args.parallel:
    sys.exit(run_parallel_combined(topic_id=args.topic_id))
  if args.combined:
    sys.exit(run_combined(topic_id=args.topic_id, kaggle_user=args.user))
  sys.exit(
      run(
          topic_id=args.topic_id,
          kaggle_user=args.user,
          skip_images=args.skip_images,
      )
  )
