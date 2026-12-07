#!/usr/bin/env python3
"""Download Hindi SBV captions only and add one named asset to the abcd Release."""
import datetime as dt
import json
import os
import re
import subprocess
from pathlib import Path

CHANNEL_ID = os.environ["YOUTUBE_CHANNEL_ID"]
RELEASE_TAG = os.getenv("RELEASE_TAG", "abcd")
REPO = os.environ["TARGET_RELEASE_REPOSITORY"]
TARGET_VIDEO_ID = os.getenv("TARGET_VIDEO_ID", "").strip()
MAX_AGE_HOURS = 36
WORK = Path("sbv-work")
WORK.mkdir(exist_ok=True)

YTDLP = ["yt-dlp", "--js-runtimes", "node", "--remote-components", "ejs:github"]
COOKIE_FILE = os.getenv("YOUTUBE_COOKIES_FILE")
if COOKIE_FILE:
    if not Path(COOKIE_FILE).is_file():
        raise RuntimeError("Configured YouTube cookies file is missing.")
    YTDLP += ["--cookies", COOKIE_FILE]


def run(args, *, capture=False):
    print("+", " ".join(map(str, args)), flush=True)
    return subprocess.run(
        list(map(str, args)), check=True, text=True,
        capture_output=capture
    )


def choose_video():
    if TARGET_VIDEO_ID:
        print(f"Using requested YouTube video ID: {TARGET_VIDEO_ID}", flush=True)
        return TARGET_VIDEO_ID

    url = f"https://www.youtube.com/channel/{CHANNEL_ID}/streams"
    listing = run(YTDLP + ["--flat-playlist", "--playlist-end", "50",
                           "--dump-single-json", url], capture=True)
    entries = json.loads(listing.stdout).get("entries", [])
    now = dt.datetime.now(dt.timezone.utc).timestamp()

    for item in entries:
        title = item.get("title") or ""
        video_id = item.get("id")
        if not title.startswith("BhagvadGita") or not video_id:
            continue
        if item.get("live_status") not in ("is_live", "was_live"):
            continue
        timestamp = item.get("release_timestamp") or item.get("timestamp")
        if not timestamp:
            upload_date = item.get("upload_date")
            if upload_date:
                try:
                    timestamp = dt.datetime.strptime(upload_date, "%Y%m%d").replace(
                        tzinfo=dt.timezone.utc).timestamp()
                except ValueError:
                    timestamp = None
        if not timestamp:
            continue
        age = now - float(timestamp)
        if 0 <= age <= MAX_AGE_HOURS * 3600:
            print(f"Selected latest eligible stream: {title!r} ({video_id})",
                  flush=True)
            return video_id

    raise RuntimeError("No BhagvadGita livestream/replay found within the last 36 hours. "
                       "Provide target_video_id to select a specific video.")


def vtt_timestamp(value):
    value = value.strip().replace(",", ".")
    parts = value.split(":")
    if len(parts) == 2:
        hours, minutes, seconds = 0, int(parts[0]), parts[1]
    elif len(parts) == 3:
        hours, minutes, seconds = int(parts[0]), int(parts[1]), parts[2]
    else:
        raise ValueError(f"Unsupported VTT timestamp: {value}")
    whole, dot, millis = seconds.partition(".")
    return f"{hours}:{minutes:02d}:{int(whole):02d}.{(millis + '000')[:3] if dot else '000'}"


def convert_vtt_to_sbv(vtt_path, sbv_path):
    import html
    import re

    lines = vtt_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    cues = []
    i = 0
    timing = re.compile(r"^\s*(\d{1,2}:)?\d{2}:\d{2}\.\d{3}\s+-->\s+(\d{1,2}:)?\d{2}:\d{2}\.\d{3}")
    while i < len(lines):
        line = lines[i].strip()
        if "-->" not in line or not timing.match(line):
            i += 1
            continue
        left, right = [part.strip().split()[0] for part in line.split("-->", 1)]
        i += 1
        text_lines = []
        while i < len(lines) and lines[i].strip():
            text_lines.append(lines[i].strip())
            i += 1
        text_value = html.unescape(re.sub(r"<[^>]+>", "", " ".join(text_lines))).strip()
        if text_value:
            cues.append(f"{vtt_timestamp(left)},{vtt_timestamp(right)}\n{text_value}")
        i += 1
    if not cues:
        raise RuntimeError("VTT subtitles contained no readable timed captions.")
    sbv_path.write_text("\n\n".join(cues) + "\n", encoding="utf-8")


def main():
    video_id = choose_video()
    video_url = f"https://www.youtube.com/watch?v={video_id}"
    output_template = str(WORK / "captions.%(ext)s")

    print("Downloading Hindi subtitles only; video/media download is disabled.",
          flush=True)
    run(YTDLP + [
        "--no-playlist",
        "--skip-download",
        "--write-subs",
        "--write-auto-subs",
        "--sub-langs", "hi.*",
        "--sub-format", "vtt/best",
        "--convert-subs", "vtt",
        "--output", output_template,
        video_url,
    ])

    candidates = sorted(WORK.glob("captions*.vtt"))
    if not candidates:
        raise RuntimeError("YouTube did not provide Hindi subtitles that could be saved as VTT.")
    # Prefer the original Hindi track when both original and auto captions exist.
    source = next((p for p in candidates if ".hi-orig." in p.name), candidates[0])
    if source.stat().st_size < 100:
        raise RuntimeError(f"Subtitle file is implausibly small: {source.stat().st_size} bytes")

    final_path = WORK / "captions.9.sbv"
    convert_vtt_to_sbv(source, final_path)
    if final_path.stat().st_size < 100:
        raise RuntimeError(f"Converted SBV file is implausibly small: {final_path.stat().st_size} bytes")

    content = final_path.read_text(encoding="utf-8-sig", errors="replace")
    # SBV cue timing uses a comma between start and end timestamps (not VTT's -->).
    sbv_timing = re.compile(
        r"^\d{1,2}:\d{2}:\d{2}\.\d{3},\d{1,2}:\d{2}:\d{2}\.\d{3}$"
    )
    timed_cues = sum(1 for line in content.splitlines() if sbv_timing.match(line.strip()))
    if timed_cues == 0:
        raise RuntimeError("Downloaded SBV does not contain recognizable SBV comma-separated timing data.")
    print(f"Validated SBV: {final_path.stat().st_size} bytes; "
          f"{len(content.splitlines())} lines; video ID {video_id}.", flush=True)

    # Upload or replace this one filename only. Other Release assets are untouched.
    run(["gh", "release", "upload", RELEASE_TAG, str(final_path),
         "--repo", REPO, "--clobber"])
    assets = run(["gh", "release", "view", RELEASE_TAG, "--repo", REPO,
                  "--json", "assets"], capture=True)
    found = next((a for a in json.loads(assets.stdout).get("assets", [])
                  if a.get("name") == "captions.9.sbv"), None)
    if not found or int(found.get("size", -1)) != final_path.stat().st_size:
        raise RuntimeError("Uploaded captions.9.sbv could not be verified.")
    print(f"SUCCESS: {REPO} Release {RELEASE_TAG} now contains verified "
          "captions.9.sbv. No MP4 was downloaded; other assets were not changed.",
          flush=True)


if __name__ == "__main__":
    main()
