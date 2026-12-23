"""Everything that happens before a model is called — free, code only.

A message looks like:
    {"id": 108, "date": "2026-09-21T12:27:04+00:00", "text": "...", "urls": [...],
     "images": ["path/108.jpg"], "media_kind": "photo" | "preview" | None}

`bundle()` groups messages sent close together — he often sends a link and then
his question about it a few seconds later. `enrich()` reads what the links point
at and says plainly when it couldn't.
"""

import base64
import html as htmllib
import io
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image

from config import ROOT, TZ

sys.path.insert(0, str(ROOT))
from transcript import fetch_video, video_id  # noqa: E402  — same code the manual runs use

BUNDLE_GAP_S = 90
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
PAGE_CHARS = 10_000          # ~2.5k tokens of article text is plenty for a first read
TRANSCRIPT_CHARS = 24_000    # ~6k tokens — a 20-minute video, roughly
IMAGE_EDGE = 1000            # long edge sent to the model; smaller = fewer tokens
PDF_PAGES, PDF_CHARS = 15, 20_000   # how much of an attached PDF is read
VIDEO_FRAMES = 6             # stills taken from an attached video (needs ffmpeg; else Telegram's one thumbnail)


def bundle(messages, gap_s=BUNDLE_GAP_S):
    msgs = sorted(messages, key=lambda m: m["date"])
    out, cur, last = [], [], None
    for m in msgs:
        t = datetime.fromisoformat(m["date"])
        if cur and (t - last).total_seconds() > gap_s:
            out.append(cur)
            cur = []
        cur.append(m)
        last = t
    if cur:
        out.append(cur)
    return out


def _meta(page, prop):
    m = re.search(rf'<meta[^>]+(?:property|name)=["\']{prop}["\'][^>]+content=["\']([^"\']*)', page, re.I) or \
        re.search(rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name)=["\']{prop}["\']', page, re.I)
    return htmllib.unescape(m.group(1)).strip() if m else ""


def fetch_page(url):
    """{'url','title','description','image','text','note'} — note says what went wrong, if anything."""
    out = {"url": url, "title": "", "description": "", "image": "", "text": "", "note": ""}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
            raw = r.read(1_500_000)
            final = r.geturl()
            ctype = r.headers.get_content_charset() or "utf-8"
    except urllib.error.HTTPError as e:
        out["note"] = ("the site blocks automated reading (HTTP %d) — a screenshot or pasted text would work"
                       % e.code) if e.code in (401, 403, 429) else f"the link returned HTTP {e.code}"
        return out
    except Exception as e:
        out["note"] = f"couldn't open the link ({type(e).__name__})"
        return out
    page = raw.decode(ctype, errors="ignore")
    out["url"] = final
    out["title"] = _meta(page, "og:title") or htmllib.unescape(
        (re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S) or [None, ""])[1]).strip()
    out["description"] = _meta(page, "og:description") or _meta(page, "description")
    out["image"] = _meta(page, "og:image")
    body = re.sub(r"(?is)<(script|style|noscript|svg|header|footer|nav)[^>]*>.*?</\1>", " ", page)
    body = htmllib.unescape(re.sub(r"(?s)<[^>]+>", " ", body))
    out["text"] = re.sub(r"\s+", " ", body).strip()[:PAGE_CHARS]
    if len(out["text"]) < 400 and not out["description"]:
        out["note"] = "the page had almost no readable text (probably built by JavaScript)"
    return out


def image_block(path):
    im = Image.open(path).convert("RGB")
    im.thumbnail((IMAGE_EDGE, IMAGE_EDGE), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=82)
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": base64.standard_b64encode(buf.getvalue()).decode()}}


def link_key(u):
    """Same page, different spelling: ?si= tracking, trailing slash, www."""
    vid = video_id(u)
    if vid:
        return "yt:" + vid
    p = urllib.parse.urlsplit(u)
    return (p.netloc.lower().removeprefix("www.") + p.path.rstrip("/")) or u


def pdf_text(path):
    """(text, pages, note) — the first PDF_PAGES pages of a PDF as text; note says what's missing."""
    try:
        from pypdf import PdfReader
        r = PdfReader(str(path))
        pages = len(r.pages)
        text = "\n".join((p.extract_text() or "") for p in r.pages[:PDF_PAGES])
        text = re.sub(r"[ \t]+", " ", text).strip()
    except Exception as e:
        return "", 0, f"couldn't open the PDF ({type(e).__name__})"
    if len(text) < 200:
        return text, pages, "the PDF has almost no selectable text (probably scanned pages) — a screenshot would work"
    note = f"only the first {PDF_PAGES} of {pages} pages were read" if pages > PDF_PAGES else ""
    if len(text) > PDF_CHARS:
        text, note = text[:PDF_CHARS], (note + "; " if note else "") + "the text was cut for length"
    return text, pages, note


def video_frames(path, stem, n=VIDEO_FRAMES):
    """Stills from a video, evenly spaced -> [jpg paths]. [] when ffmpeg isn't installed or it fails."""
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        return []
    try:
        dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                    str(path)], capture_output=True, text=True, timeout=30).stdout.strip())
        out = []
        for i in range(n):
            dest = Path(f"{stem}_f{i}.jpg")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{dur * (i + .5) / n:.2f}", "-i", str(path),
                            "-frames:v", "1", "-vf", "scale='min(900,iw)':-2", str(dest)],
                           capture_output=True, timeout=60)
            if dest.exists():
                out.append(str(dest))
        return out
    except Exception:
        return []


def now_block():
    """The clock and a small calendar, so 'this weekend' and 'next Tuesday' are looked up, not computed."""
    now = datetime.now(ZoneInfo(TZ))
    days = [now + timedelta(days=i) for i in range(1, 22)]
    return (f"NOW: {now:%A %-d %B %Y, %H:%M} (local time). Today is {now:%Y-%m-%d}.\n"
            "THE NEXT THREE WEEKS: " + " · ".join(f"{d:%a %-d %b}={d:%Y-%m-%d}" for d in days))


def enrich(bundle_msgs):
    """Read everything the bundle points at. Returns a dict the prompt is built from."""
    items, seen = [], set()
    for m in bundle_msgs:
        entry = {"id": m["id"], "date": m["date"], "text": m.get("text") or "",
                 "media_kind": m.get("media_kind"), "images": list(m.get("images") or []),
                 "links": [], "files": []}
        for f in m.get("files") or []:
            f = dict(f)
            if f.get("kind") == "pdf" and f.get("path"):
                f["text"], f["pages"], f["note"] = pdf_text(f["path"])
            entry["files"].append(f)
        for u in m.get("urls") or []:
            if link_key(u) in seen:
                continue
            seen.add(link_key(u))
            if video_id(u):
                text, note, meta = fetch_video(u)
                entry["links"].append({
                    "url": u, "kind": "youtube", "title": meta.get("title") or "",
                    "channel": meta.get("channel") or "", "duration": meta.get("duration") or "",
                    "description": (meta.get("description") or "")[:1500],
                    "transcript": (text or "")[:TRANSCRIPT_CHARS],
                    "note": "" if text else f"no transcript — {note}"})
            else:
                page = fetch_page(u)
                page["kind"] = "page"
                entry["links"].append(page)
        items.append(entry)
    return {"messages": items}


def prompt_blocks(enriched, alias=None):
    """The user-turn content: one text block describing the bundle, then its images.
    alias: {real message id: the small number the model sees} — long ids get abbreviated by small models."""
    parts, images = [now_block(), ""], []
    for m in enriched["messages"]:
        parts.append(f"--- message {(alias or {}).get(m['id'], m['id'])} ---")
        parts.append(f"HIS TEXT: {m['text'] or '(no text)'}")
        if m["media_kind"] == "preview":
            parts.append("(the image below is the link's preview thumbnail, not something he photographed)")
        elif m["media_kind"] == "photo":
            parts.append("(he attached the image below — read what is actually in it)")
        for f in m.get("files") or []:
            if f.get("kind") == "pdf":
                parts.append(f"ATTACHED PDF: {f.get('name') or 'file.pdf'}" + (f" ({f['pages']} pages)" if f.get("pages") else ""))
                if f.get("text"):
                    parts.append(f"  PDF TEXT: {f['text']}")
                if f.get("note"):
                    parts.append(f"  ({f['note']})")
            elif f.get("kind") == "video":
                seen_frames = f.get("frames", 0)
                parts.append(f"ATTACHED VIDEO: {f.get('name') or 'video'} — " + (
                    f"the {seen_frames} image(s) below are still frames from it, in order; there is no audio or "
                    "transcript, so read what is on screen and say that is all you saw" if seen_frames else
                    "it could not be opened here (too large, or no frames could be taken); say so plainly and "
                    "ask for a screenshot of the part that matters"))
            else:
                parts.append(f"ATTACHED FILE: {f.get('name') or 'a file'} — a type that can't be read here "
                             f"({f.get('note') or 'unsupported'}); say so plainly")
        for L in m["links"]:
            if L["kind"] == "youtube":
                parts.append(f"YOUTUBE: {L['url']}\n  title: {L['title']}\n  channel: {L['channel']}"
                             f"\n  duration: {L['duration']}\n  description: {L['description']}")
                parts.append(f"  TRANSCRIPT: {L['transcript']}" if L["transcript"] else f"  ({L['note']})")
            else:
                parts.append(f"LINK: {L['url']}\n  title: {L['title']}\n  description: {L['description']}")
                parts.append(f"  PAGE TEXT: {L['text']}" if L["text"] else "")
                if L["note"]:
                    parts.append(f"  (could not fully read it: {L['note']})")
        for path in m["images"]:
            images.append(image_block(path))
    return [{"type": "text", "text": "\n".join(p for p in parts if p)}] + images
