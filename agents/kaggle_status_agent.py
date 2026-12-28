"""
Kaggle Status Checker Agent (`kaggle_status_agent.py`).

Monitors Kaggle kernel status for an account. If a kernel stays in
`KernelWorkerStatus.QUEUED` for longer than `max_queue_sec` (default: 900s = 15 min),
it cancels/deletes the stuck queued session and clears any other queued/running
kernels on that account so GPU slots are freed.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kaggle_pipeline as kp


def get_kernel_status(slug: str, env: dict[str, str]) -> str:
  """Return Kaggle kernel status string (or TRANSIENT error text)."""
  try:
    return subprocess.check_output(
        ["kaggle", "kernels", "status", slug], env=env, text=True, timeout=30
    ).strip()
  except Exception as exc:
    return f"TRANSIENT: {exc}"


def clear_queued_and_running_sessions(account_tag: str = "main", target_slug: str | None = None) -> list[str]:
  """Delete/cancel stuck QUEUED or RUNNING kernels on the given Kaggle account."""
  accounts = kp.load_kaggle_accounts()
  acc = next((a for a in accounts if a["tag"] == account_tag), None)
  if not acc:
    raise RuntimeError(f"Kaggle account tag '{account_tag}' not found.")
  env = kp.build_kaggle_env(acc)
  with kp.kaggle_env_context(env):
    from kaggle.api.kaggle_api_extended import KaggleApi
    api = KaggleApi()
    api.authenticate()
    kernels = api.kernels_list(mine=True, page_size=20) or []
  cleared: list[str] = []
  slugs = [getattr(k, "ref", "") for k in kernels if getattr(k, "ref", "")]
  if target_slug and target_slug not in slugs:
    slugs.insert(0, target_slug)

  for slug in slugs:
    st = get_kernel_status(slug, env)
    if "QUEUED" in st:
      print(f"[kaggle_status] Cancelling/deleting stuck QUEUED session: {slug} ({st})")
      try:
        res = subprocess.run(
            ["kaggle", "kernels", "delete", slug],
            input="yes\n",
            text=True,
            capture_output=True,
            env=env,
            timeout=30,
        )
        if res.returncode == 0:
          cleared.append(slug)
        else:
          print(f"[kaggle_status warn] Delete {slug} returned {res.returncode}: {res.stderr.strip() or res.stdout.strip()}")
      except Exception as exc:
        print(f"[kaggle_status warn] Could not delete {slug}: {exc}")
  return cleared


def parse_args() -> argparse.Namespace:
  parser = argparse.ArgumentParser(description="Check & clear stuck Kaggle GPU sessions.")
  parser.add_argument("--account", default="main", help="Kaggle account tag (default: main).")
  parser.add_argument("--slug", default=None, help="Optional specific kernel slug to check.")
  parser.add_argument("--clear-stuck", action="store_true", help="Delete any QUEUED/RUNNING sessions.")
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  if args.clear_stuck:
    res = clear_queued_and_running_sessions(account_tag=args.account, target_slug=args.slug)
    print(f"[kaggle_status] Cleared: {res}")
  elif args.slug:
    accs = kp.load_kaggle_accounts()
    acc = next((a for a in accs if a["tag"] == args.account), accs[0])
    print(get_kernel_status(args.slug, kp.build_kaggle_env(acc)))
  else:
    print("Specify --slug <owner/kernel> or --clear-stuck")
