"""Pull YouTube transcripts for anything in dump/manifest.json.

    ./.venv/bin/python transcript.py                  # every YouTube url in the manifest
    ./.venv/bin/python transcript.py <url>            # one-off, prints to stdout

Writes dump/transcripts/{message_id}.txt and adds a "transcript" key to the
manifest entry. Uses yt-dlp's subtitle download — no API key, no quota, no cost.
Manual captions are preferred over auto-generated ones when both exist.

If a video genuinely has no captions, that is recorded as such. Never guess at
the contents of a video you could not read.
"""

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

# Defined here rather than imported from attic.py: that module pulls in Telethon (his Telegram
# login), which the box never has and never needs. Same values as attic.py.
ROOT = Path(__file__).resolve().parent
DUMP = ROOT / "dump"
MANIFEST = DUMP / "manifest.json"

TRANSCRIPTS = DUMP / "transcripts"
YTDLP = ROOT / ".venv" / "bin" / "yt-dlp"

YOUTUBE = re.compile(r"(?:youtube\.com/(?:watch\?v=|shorts/|live/)|youtu\.be/)([\w-]{11})")


def video_id(url):
    m = YOUTUBE.search(url or "")
    return m.group(1) if m else None


def clean_vtt(path):
    """VTT -> plain prose.

    YouTube's auto-captions roll: each cue repeats the previous line and adds a
    new one. Keeping only genuinely new text is the whole job here.
    """
    out = []
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if (
            not line
            or "-->" in line
            or line.startswith(("WEBVTT", "Kind:", "Language:", "NOTE", "STYLE"))
            or line.isdigit()
        ):
            continue
        line = re.sub(r"<[^>]+>", "", line)          # inline word timings
        line = re.sub(r"\[[^\]]*\]", "", line)       # [Music], [Applause]
        line = re.sub(r"\s+", " ", line).strip()
        if not line:
            continue
        if out:
            if line == out[-1] or line in out[-1]:
                continue
            if out[-1] in line:                       # same cue, grown
                out[-1] = line
                continue
        out.append(line)
    return re.sub(r"\s+", " ", " ".join(out)).strip()


def fetch_video(url):
    """Returns (text, note, meta).

    text is None when there are no captions. meta always comes back if the
    video exists at all — title, channel, duration and description — because
    a captionless video still has to be judged on something.
    """
    if not YTDLP.exists():
        return None, "yt-dlp not installed (./.venv/bin/pip install yt-dlp)", {}

    with tempfile.TemporaryDirectory() as tmp:
        cmd = [
            str(YTDLP),
            "--skip-download",
            "--write-info-json",      # title/channel/duration/description
            "--write-subs",           # human-written captions, if any
            "--write-auto-subs",      # otherwise the machine ones
            "--sub-langs", "en.*",
            "--sub-format", "vtt",
            "--no-warnings",
            "-o", f"{tmp}/%(id)s.%(ext)s",
            url,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)

        meta = {}
        info = sorted(Path(tmp).glob("*.info.json"))
        if info:
            raw = json.loads(info[0].read_text(encoding="utf-8", errors="ignore"))
            secs = raw.get("duration") or 0
            meta = {
                "title": raw.get("title"),
                "channel": raw.get("uploader") or raw.get("channel"),
                "duration": f"{secs // 60}m{secs % 60:02d}s" if secs else None,
                "uploaded": raw.get("upload_date"),
                "description": (raw.get("description") or "").strip()[:4000] or None,
            }

        files = sorted(Path(tmp).glob("*.vtt"))
        if not files:
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            reason = detail[-1] if detail else "nothing returned"
            return None, f"no captions available ({reason})", meta

        # a manual track has no "auto" marker in its name; prefer it
        manual = [f for f in files if ".en.vtt" in f.name and "orig" not in f.name]
        chosen = (manual or files)[0]
        text = clean_vtt(chosen)
        if not text:
            return None, "caption file was empty", meta
        kind = "manual or default track" if manual else "auto-generated"
        return text, kind, meta


def run_manifest():
    if not MANIFEST.exists():
        raise SystemExit("No dump/manifest.json — run fetch.py first.")
    manifest = json.loads(MANIFEST.read_text())

    targets = [(i, item) for i, item in enumerate(manifest) if video_id(item.get("url"))]
    if not targets:
        print("no YouTube links in this batch.")
        return

    TRANSCRIPTS.mkdir(parents=True, exist_ok=True)
    for i, item in targets:
        print(f"  {item['id']}: {item['url']}")
        text, note, meta = fetch_video(item["url"])
        if meta:
            manifest[i]["video"] = meta
            print(f"     {meta.get('title')} — {meta.get('channel')} ({meta.get('duration')})")
        manifest[i]["transcript_note"] = note
        if text is None:
            manifest[i]["transcript"] = None
            print(f"     ! {note} — judge from title + description, and say so")
            continue
        path = TRANSCRIPTS / f"{item['id']}.txt"
        path.write_text(text, encoding="utf-8")
        manifest[i]["transcript"] = f"transcripts/{path.name}"
        print(f"     {len(text.split()):,} words -> {path.relative_to(DUMP)} ({note})")

    MANIFEST.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    print("manifest updated.")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        text, note, meta = fetch_video(sys.argv[1])
        print(f"[{note}] {meta.get('title')} — {meta.get('channel')}", file=sys.stderr)
        print(text or (meta.get("description") or ""))
    else:
        run_manifest()
