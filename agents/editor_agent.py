"""
Step 6: Video Editor Agent (`editor_agent.py`).

Combines:
  - `DirectorSKILL` Mode I (`skills/cinematic-director/references/editing-and-assembly.md`):
    audio-driven cuts, 9:16 vertical safe-zone framing (`1080x1920`, 24fps).
  - `ai-video-editor` (`skills/ai-video-editor/ai-video-editor/`):
    Noto Sans Devanagari typography, punchy chunked captions, and transition SFX.
  - `ffmpeg-skill` (`skills/ffmpeg-skill/`):
    Cinematic color grading, vignette, subtle push-in motion, `xfade` transitions,
    ambient bed + whoosh SFX mixing, YouTube Shorts loudness normalization
    (`-14 LUFS`, `-1.0 TP`), and automated delivery QC via `scripts/check.py --platform shorts`.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from paths import PROJECT_ROOT, SKILLS_DIR, get_topic_dir

BASE_DIR = PROJECT_ROOT
FFMPEG_SKILL_DIR = SKILLS_DIR / "ffmpeg-skill"
AI_EDITOR_FONTS_DIR = SKILLS_DIR / "ai-video-editor" / "ai-video-editor" / "assets" / "fonts" / "ttf"

XFADE_TRANSITIONS = [
    "dissolve",
    "smoothleft",
    "fadeblack",
    "radial",
    "wipeup",
    "circleopen",
]
XFADE_SEC = 0.35


def load_json(path: Path) -> Any:
  """Load a JSON file if it exists, otherwise return None."""
  if not path.exists():
    return None
  return json.loads(path.read_text(encoding="utf-8"))


def fmt_srt_time(seconds: float) -> str:
  """Format seconds into SRT timestamp HH:MM:SS,mmm."""
  ms_total = max(0, int(round(seconds * 1000)))
  hrs, rem = divmod(ms_total, 3_600_000)
  mins, rem = divmod(rem, 60_000)
  secs, ms = divmod(rem, 1000)
  return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def fmt_ass_time(seconds: float) -> str:
  """Format seconds into ASS timestamp H:MM:SS.cs."""
  cs_total = max(0, int(round(seconds * 100)))
  hrs, rem = divmod(cs_total, 360_000)
  mins, rem = divmod(rem, 6_000)
  secs, cs = divmod(rem, 100)
  return f"{hrs:d}:{mins:02d}:{secs:02d}.{cs:02d}"


def _chunk_words(text: str, max_words: int = 4) -> list[str]:
  """Split caption text into punchy 3-4 word chunks for Shorts readability."""
  words = text.split()
  if not words:
    return []
  return [" ".join(words[i : i + max_words]) for i in range(0, len(words), max_words)]


def write_srt(segments: list[dict[str, Any]], srt_path: Path) -> None:
  """Generate SRT subtitles from rendered audio segment timings."""
  lines: list[str] = []
  cursor = 0.0
  for idx, seg in enumerate(segments, start=1):
    dur = float(seg["duration_sec"])
    text = str(seg.get("original_text") or seg.get("tts_text") or "").strip()
    lines.append(str(idx))
    lines.append(f"{fmt_srt_time(cursor)} --> {fmt_srt_time(cursor + dur)}")
    lines.append(text)
    lines.append("")
    cursor += dur
  srt_path.write_text("\n".join(lines), encoding="utf-8")


def write_ass_captions(segments: list[dict[str, Any]], ass_path: Path) -> None:
  """Generate punchy chunked ASS subtitles styled with Noto Sans Devanagari."""
  header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Noto Sans Devanagari,64,&H00FFFFFF,&H0066D9FF,&H00120E0A,&H96000000,-1,0,0,0,100,100,0.5,0,1,5,3,2,60,60,260,1
Style: Hook,Noto Sans Devanagari,72,&H0077D2F7,&H00FFFFFF,&H00120E0A,&H96000000,-1,0,0,0,100,100,0.5,0,1,6,3,2,60,60,260,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
  events: list[str] = []
  cursor = 0.0
  for seg_idx, seg in enumerate(segments):
    dur = float(seg["duration_sec"])
    text = str(seg.get("original_text") or seg.get("tts_text") or "").strip()
    chunks = _chunk_words(text, max_words=4)
    if not chunks:
      cursor += dur
      continue
    total_chars = sum(len(c) for c in chunks) or 1
    style_name = "Hook" if seg_idx == 0 else "Default"
    local_t = cursor
    for c_idx, chunk in enumerate(chunks):
      c_dur = dur * (len(chunk) / total_chars)
      t0 = fmt_ass_time(local_t)
      t1 = fmt_ass_time(local_t + c_dur)
      safe_txt = chunk.replace("{", "(").replace("}", ")")
      # Subtle pop-in scale animation on each caption chunk
      anim = r"{\fscx92\fscy92\t(0,90,\fscx103\fscy103)\t(90,180,\fscx100\fscy100)}"
      events.append(f"Dialogue: 0,{t0},{t1},{style_name},,0,0,0,,{anim}{safe_txt}")
      local_t += c_dur
    cursor += dur

  ass_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")


def _probe_duration(path: Path) -> float:
  """Return media duration in seconds via ffprobe."""
  return float(
      subprocess.check_output(
          [
              "ffprobe",
              "-v",
              "error",
              "-show_entries",
              "format=duration",
              "-of",
              "default=noprint_wrappers=1:nokey=1",
              str(path),
          ],
          text=True,
      ).strip()
  )


def render_shot_segment(
    shot_id: str,
    video_path: Path | None,
    image_path: Path | None,
    audio_path: Path,
    duration_sec: float,
    out_segment: Path,
    is_hook: bool = False,
    pad_for_xfade: float = 0.0,
) -> None:
  """Render one 1080x1920 VFX-graded video segment (video-only if pad_for_xfade > 0)."""
  target_dur = duration_sec + pad_for_xfade
  frames_total = max(24, int(round(target_dur * 24)))

  # Cinematic mythological color grade + vignette + subtle push-in motion
  grade_vf = (
      "cas=0.35,unsharp=5:5:0.35:5:5:0.0,"
      "eq=contrast=1.06:saturation=1.14:brightness=0.01,"
      "colorbalance=rs=0.03:gs=0.01:bs=-0.02,"
      "vignette=PI/5"
  )
  hook_vf = ",fade=t=in:st=0:d=0.35:color=#FFD580" if is_hook else ""

  if video_path and video_path.exists():
    probe_dur = _probe_duration(video_path)
    if probe_dur + 0.05 >= target_dur:
      in_args = ["-i", str(video_path)]
    else:
      in_args = ["-stream_loop", "-1", "-i", str(video_path)]
    # Gentle 4% push-in crop motion on video so frames always feel dynamic
    vf = (
        f"scale=1124:1998:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop=1080:1920:"
        f"'(iw-1080)/2*(1-0.4*min(t/{max(target_dur,0.1):.2f},1))':"
        f"'(ih-1920)/2*(1-0.4*min(t/{max(target_dur,0.1):.2f},1))',"
        f"{grade_vf}{hook_vf},fps=24,format=yuv420p"
    )
  elif image_path and image_path.exists():
    in_args = ["-loop", "1", "-i", str(image_path)]
    vf = (
        f"scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop=1080:1920,"
        f"zoompan=z='min(zoom+0.0008,1.08)':d={frames_total}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=24,"
        f"{grade_vf}{hook_vf},format=yuv420p"
    )
  else:
    raise FileNotFoundError(f"Neither video nor image found for {shot_id}.")

  if pad_for_xfade > 0:
    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        *in_args,
        "-vf",
        vf,
        "-t",
        f"{target_dur:.3f}",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "17",
        str(out_segment),
    ]
  else:
    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        *in_args,
        "-i",
        str(audio_path),
        "-vf",
        vf,
        "-t",
        f"{duration_sec:.2f}",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "18",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-shortest",
        str(out_segment),
    ]
  subprocess.run(cmd, check=True)


def join_with_xfade(
    video_parts: list[Path],
    durations: list[float],
    out_video: Path,
    xfade_sec: float = XFADE_SEC,
) -> None:
  """Concatenate video-only clips with varied cinematic xfade transitions."""
  if len(video_parts) == 1:
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(video_parts[0]), "-c", "copy", str(out_video)],
        check=True,
    )
    return

  inputs: list[str] = []
  for p in video_parts:
    inputs.extend(["-i", str(p)])

  filters: list[str] = []
  prev_label = "[0:v]"
  offset = 0.0
  for i in range(1, len(video_parts)):
    offset += durations[i - 1]
    trans = XFADE_TRANSITIONS[(i - 1) % len(XFADE_TRANSITIONS)]
    out_label = "[vout]" if i == len(video_parts) - 1 else f"[vx{i}]"
    filters.append(
        f"{prev_label}[{i}:v]xfade=transition={trans}:duration={xfade_sec:.2f}:offset={offset:.3f}{out_label}"
    )
    prev_label = out_label

  cmd = [
      "ffmpeg",
      "-y",
      "-loglevel",
      "error",
      *inputs,
      "-filter_complex",
      ";".join(filters),
      "-map",
      "[vout]",
      "-c:v",
      "libx264",
      "-preset",
      "fast",
      "-crf",
      "17",
      "-pix_fmt",
      "yuv420p",
      str(out_video),
  ]
  subprocess.run(cmd, check=True)


def build_soundtrack_mix(
    voice_wav: Path,
    cut_times: list[float],
    total_dur: float,
    out_audio: Path,
) -> None:
  """Mix master narration with a subtle tanpura-like ambient bed and transition whooshes."""
  # Warm harmonic drone bed (110Hz + 165Hz + 220Hz) low-passed and soft (-24 dB)
  # Plus short filtered pink-noise whoosh swells at each cut point
  whoosh_filters: list[str] = []
  mix_inputs = ["[0:a]", "[bed]"]
  for idx, ct in enumerate(cut_times):
    delay_ms = max(0, int(round((ct - 0.18) * 1000)))
    lbl = f"[w{idx}]"
    whoosh_filters.append(
        f"anoisesrc=color=pink:duration=0.38:sample_rate=44100,"
        f"bandpass=f=750:width_type=h:w=550,"
        f"afade=t=in:st=0:d=0.14,afade=t=out:st=0.20:d=0.18,"
        f"volume=0.18,adelay={delay_ms}|{delay_ms}{lbl}"
    )
    mix_inputs.append(lbl)

  bed_filter = (
      f"aevalsrc='0.035*sin(2*PI*110*t)+0.022*sin(2*PI*164.81*t)+0.015*sin(2*PI*220*t)':"
      f"s=44100:d={total_dur:.2f},lowpass=f=480,afade=t=in:st=0:d=0.8,"
      f"afade=t=out:st={max(0, total_dur - 1.0):.2f}:d=1.0[bed]"
  )
  all_filters = [bed_filter, *whoosh_filters]
  all_filters.append(
      f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first:normalize=0,"
      f"loudnorm=I=-14:TP=-1.0:LRA=11[aout]"
  )

  cmd = [
      "ffmpeg",
      "-y",
      "-loglevel",
      "error",
      "-i",
      str(voice_wav),
      "-filter_complex",
      ";".join(all_filters),
      "-map",
      "[aout]",
      "-c:a",
      "aac",
      "-b:a",
      "192k",
      str(out_audio),
  ]
  subprocess.run(cmd, check=True)


def apply_captions_and_loudness(
    raw_mp4: Path,
    srt_path: Path,
    final_mp4: Path,
    burn_captions: bool = True,
    ass_path: Path | None = None,
    audio_override: Path | None = None,
) -> None:
  """Apply Devanagari ASS/SRT captions and Shorts loudness (-14 LUFS)."""
  in_args = ["-i", str(raw_mp4)]
  if audio_override and audio_override.exists():
    in_args.extend(["-i", str(audio_override)])
    map_args = ["-map", "0:v:0", "-map", "1:a:0"]
    af_args: list[str] = []
  else:
    map_args = []
    af_args = ["-af", "loudnorm=I=-14:TP=-1.0:LRA=11"]

  sub_file = ass_path if (ass_path and ass_path.exists()) else srt_path
  if burn_captions and sub_file.exists():
    escaped_sub = sub_file.resolve().as_posix().replace(":", r"\:")
    if sub_file.suffix.lower() == ".ass" and AI_EDITOR_FONTS_DIR.exists():
      fonts_dir = AI_EDITOR_FONTS_DIR.resolve().as_posix().replace(":", r"\:")
      vf = f"ass='{escaped_sub}':fontsdir='{fonts_dir}'"
    elif sub_file.suffix.lower() == ".ass":
      vf = f"ass='{escaped_sub}'"
    else:
      style = (
          "FontName=Noto Sans Devanagari,FontSize=16,PrimaryColour=&H00FFFFFF,"
          "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=1,"
          "Alignment=2,MarginV=140"
      )
      vf = f"subtitles='{escaped_sub}':force_style='{style}'"

    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        *in_args,
        *map_args,
        "-vf",
        vf,
        *af_args,
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "18",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-shortest",
        str(final_mp4),
    ]
  else:
    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        *in_args,
        *map_args,
        "-c:v",
        "copy",
        *af_args,
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-shortest",
        str(final_mp4),
    ]
  subprocess.run(cmd, check=True)


def run_ffmpeg_skill_check(final_mp4: Path) -> None:
  """Run ffmpeg-skill's Shorts delivery QC check if available."""
  check_script = FFMPEG_SKILL_DIR / "scripts" / "check.py"
  if not check_script.exists():
    return
  res = subprocess.run(
      [
          sys.executable,
          str(check_script),
          str(final_mp4),
          "--platform",
          "shorts",
          "--json-brief",
      ],
      capture_output=True,
      text=True,
  )
  print(f"[ffmpeg-skill check] {res.stdout.strip() or res.stderr.strip()}")


def _resolve_shot_media(tdir: Path, shot_id: str) -> tuple[Path | None, Path | None]:
  """Find video clip (standard or MiniMax H3) or fallback image for a shot."""
  for cand in [
      tdir / "videos" / f"{shot_id}.mp4",
      tdir / "videos_h3" / "h3_clips" / f"{shot_id}.mp4",
  ]:
    if cand.exists():
      return cand, None
  img = tdir / "images" / f"{shot_id}.png"
  return None, (img if img.exists() else None)


def run(topic_id: int = 1, burn_captions: bool = False) -> int:
  """Assemble final 9:16 Shorts video with VFX, xfade transitions, SFX, and captions."""
  t0 = time.perf_counter()
  tdir = get_topic_dir(topic_id)
  prompts_data = load_json(tdir / "prompts" / f"topic_{topic_id}_prompts.json")
  audio_manifest = load_json(tdir / "audio" / "audio_manifest.json")

  if not prompts_data:
    print(f"[error] Missing {tdir / 'prompts' / f'topic_{topic_id}_prompts.json'}")
    return 1
  if not audio_manifest:
    print(f"[error] Missing {tdir / 'audio' / 'audio_manifest.json'}")
    return 1

  audio_by_label = {
      seg["label"]: seg for seg in audio_manifest.get("segments", [])
  }
  work_dir = tdir / "_tmp"
  work_dir.mkdir(parents=True, exist_ok=True)

  video_parts: list[Path] = []
  durations: list[float] = []
  used_audio_segments: list[dict[str, Any]] = []
  shots = prompts_data.get("shots", [])

  for idx, shot in enumerate(shots):
    label = shot["label"]
    shot_id = shot["shot_id"]
    audio_seg = audio_by_label.get(label)
    if not audio_seg:
      print(f"[skip] No audio segment for {shot_id} ({label})")
      continue

    audio_path = Path(audio_seg["audio_file"])
    dur = float(audio_seg["duration_sec"])
    vid_path, img_path = _resolve_shot_media(tdir, shot_id)
    part_path = work_dir / f"{shot_id}_vfx.mp4"
    pad = XFADE_SEC if idx < len(shots) - 1 else 0.0

    print(f"[edit] Rendering VFX shot {shot_id} ({dur}s)...")
    render_shot_segment(
        shot_id=shot_id,
        video_path=vid_path,
        image_path=img_path,
        audio_path=audio_path,
        duration_sec=dur,
        out_segment=part_path,
        is_hook=(idx == 0),
        pad_for_xfade=pad,
    )
    video_parts.append(part_path)
    durations.append(dur)
    used_audio_segments.append(audio_seg)

  if not video_parts:
    print("[error] No matching video+audio segments to assemble.")
    return 1

  raw_mp4 = work_dir / f"topic_{topic_id}_xfade.mp4"
  print(f"[edit] Joining {len(video_parts)} shots with xfade transitions...")
  join_with_xfade(video_parts, durations, raw_mp4, xfade_sec=XFADE_SEC)

  # Build master voiceover track if not already present
  full_wav = tdir / "audio" / "full_narration.wav"
  if not full_wav.exists():
    full_wav = work_dir / "full_narration.wav"
    concat_a = work_dir / "audio_concat.txt"
    concat_a.write_text(
        "\n".join(
            f"file '{Path(seg['audio_file']).resolve().as_posix()}'"
            for seg in used_audio_segments
        )
        + "\n",
        encoding="utf-8",
    )
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(concat_a), "-c", "copy", str(full_wav)],
        check=True,
    )

  # Compute cut timestamps for transition whooshes
  cut_times: list[float] = []
  acc = 0.0
  for d in durations[:-1]:
    acc += d
    cut_times.append(acc)

  mixed_audio = work_dir / f"topic_{topic_id}_mix.m4a"
  print("[edit] Mixing ambient devotional bed + transition whooshes (-14 LUFS)...")
  build_soundtrack_mix(full_wav, cut_times, sum(durations), mixed_audio)

  srt_path = tdir / f"topic_{topic_id}.srt"
  ass_path = tdir / f"topic_{topic_id}.ass"
  write_srt(used_audio_segments, srt_path)
  write_ass_captions(used_audio_segments, ass_path)

  final_mp4 = tdir / f"topic_{topic_id}_final.mp4"
  print("[edit] Burning Devanagari captions & finalizing MP4...")
  apply_captions_and_loudness(
      raw_mp4,
      srt_path,
      final_mp4,
      burn_captions=burn_captions,
      ass_path=ass_path,
      audio_override=mixed_audio,
  )
  run_ffmpeg_skill_check(final_mp4)

  elapsed = round(time.perf_counter() - t0, 2)
  print(f"\n[saved] Final video: {final_mp4} (assembled in {elapsed}s)")
  return 0


def parse_args() -> argparse.Namespace:
  """Parse command-line arguments."""
  parser = argparse.ArgumentParser(
      description="Step 6: Assemble animated clips and narration into final MP4."
  )
  parser.add_argument(
      "--topic-id",
      type=int,
      default=1,
      help="Topic ID to assemble (default: 1).",
  )
  parser.add_argument(
      "--captions",
      action="store_true",
      help="Burn Devanagari ASS subtitles onto the video (off by default).",
  )
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  sys.exit(run(topic_id=args.topic_id, burn_captions=args.captions))
