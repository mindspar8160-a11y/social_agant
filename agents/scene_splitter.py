"""Split long scenes into shorter ones, before Director / Voice / Editor see the script.

A scene whose narration will run longer than MAX_SCENE_SEC is cut into 2-3 scenes.
Each new scene gets its own narration (so its own audio) and its own video prompt,
and scene ids are renumbered 1..N, so every later agent works unchanged.

Speech rate was measured from real OmniVoice output: about 3.0 words per second.
"""

from __future__ import annotations

import json
import math
from typing import Any

MAX_SCENE_SEC = 7.0
WORDS_PER_SEC = 3.05
MAX_PARTS = 3
_PUNCT = ("।", ".", "?", "!", ";", ":", ",", "—", "–")


def estimate_sec(text: str) -> float:
  return len(text.split()) / WORDS_PER_SEC


def _split_words(text: str, parts: int) -> list[str]:
  """Cut text into `parts` pieces of similar length, preferring punctuation breaks."""
  words = text.split()
  total = len(words)
  cuts: list[int] = []
  prev = 0
  for k in range(1, parts):
    target = round(total * k / parts)
    lo = max(prev + 2, round(total * (k - 0.5) / parts) + 1)
    hi = min(total - 2 * (parts - k), round(total * (k + 0.5) / parts))
    best, best_score = target, None
    for pos in range(lo, hi + 1):
      if pos <= prev or pos >= total:
        continue
      ends_punct = words[pos - 1].rstrip().endswith(_PUNCT)
      score = abs(pos - target) - (6 if ends_punct else 0)
      if best_score is None or score < best_score:
        best, best_score = pos, score
    best = min(max(best, prev + 1), total - (parts - k))
    cuts.append(best)
    prev = best
  chunks, start = [], 0
  for c in cuts + [total]:
    chunks.append(" ".join(words[start:c]))
    start = c
  return [c for c in chunks if c.strip()]


def split_long_scenes(script: dict[str, Any]) -> dict[str, Any]:
  scenes = script.get("scenes") or []
  out: list[dict[str, Any]] = []
  split_report: list[str] = []
  for sc in scenes:
    narr = str(sc.get("narration", "")).strip()
    est = estimate_sec(narr)
    if est <= MAX_SCENE_SEC or len(narr.split()) < 4:
      out.append(dict(sc))
      continue
    parts = min(MAX_PARTS, max(2, math.ceil(est / MAX_SCENE_SEC)))
    chunks = _split_words(narr, parts)
    if len(chunks) < 2:
      out.append(dict(sc))
      continue
    n = len(chunks)
    visual = str(sc.get("visual", "")).strip()
    for k, chunk in enumerate(chunks, start=1):
      if k == 1:
        hint = f"(Part 1 of {n} of one continuous moment - the opening beat of this action.)"
      elif k < n:
        hint = (f"(Part {k} of {n} - continues directly from the previous shot: same characters, "
                "setting, costume and lighting; the next beat of the action.)")
      else:
        hint = (f"(Part {k} of {n} - the final beat of this action, continuing directly from the "
                "previous shot: same characters, setting, costume and lighting.)")
      new = dict(sc)
      new["narration"] = chunk
      new["visual"] = f"{visual} {hint}".strip()
      new["duration_sec"] = round(estimate_sec(chunk), 1)
      out.append(new)
    split_report.append(f"scene {sc.get('id')} (~{est:.1f}s) -> {n} parts")
  for i, sc in enumerate(out, start=1):
    sc["id"] = i
  script = dict(script)
  script["scenes"] = out
  if split_report:
    script["total_duration_sec"] = round(
        sum(estimate_sec(s["narration"]) for s in out)
        + estimate_sec(str(script.get("hook", "")))
        + estimate_sec(str(script.get("cta", ""))))
    script["split_note"] = "; ".join(split_report)
  return script


def split_script_file(path) -> bool:
  """Rewrite script.json in place. Returns True when anything was split."""
  data = json.loads(path.read_text(encoding="utf-8"))
  new = split_long_scenes(data)
  if new.get("split_note") and new.get("split_note") != data.get("split_note"):
    path.write_text(json.dumps(new, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[scene_splitter] {new['split_note']} -> {len(new['scenes'])} scenes total")
    return True
  print("[scene_splitter] no long scenes to split")
  return False
