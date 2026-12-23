"""The only code that changes the board's content. Every change is preceded by a snapshot,
which is what /undo restores."""

import json
import re
import shutil
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image

import build
import retrieve
from config import DATA, SITE, STORE, TZ
from place import place

SNAPS = DATA / "snapshots"
KEEP = 30
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/126 Safari/537.36"}


def load():
    return build.store_data()


def save(d):
    for name, obj in (("nodes.json", d["nodes"]), ("threads.json", d["threads"]), ("layout.json", d["layout"]),
                      ("boards.json", d["boards"])):
        (STORE / name).write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n")


# The lattice (CLAUDE.md "Geometry"): pitch 1620 × 1480, every region rx 660 / ry 620, thesis at (0,0).
# Ring 1 is full. Ring 2 fills the compass extremes first, then the outer diagonals. Due south (0,+2) and
# its neighbours are never used — the Parked field starts at y 2600.
PITCH = (1620, 1480)
RX, RY = 660, 620
SLOTS = [(0, -2), (-2, 0), (2, 0), (-2, -2), (2, -2), (-2, 2), (2, 2),
         (-1, -2), (1, -2), (-2, -1), (2, -1), (-2, 1), (2, 1), (0, -3), (-3, 0), (3, 0)]
COLORS = ["#F2994A", "#56CCF2", "#6FCF97", "#EB5757", "#F2C94C", "#BB6BD9", "#4FD1C5", "#F687B3"]
SIDE = {}      # cell -> a friendly description of where it is; the real map names private boards


def add_board(d, b, cell=None):
    """A board he asked for, on the next free lattice cell — or on `cell` when it clearly belongs beside a
    particular neighbour. -> the board as stored (with key + where)."""
    taken = {(v.get("x"), v.get("y")) for v in d["boards"].values()}
    if cell and (cell[0] * PITCH[0], cell[1] * PITCH[1]) in taken:
        raise ValueError(f"lattice cell {cell} is taken")
    cell = cell or next(c for c in SLOTS if (c[0] * PITCH[0], c[1] * PITCH[1]) not in taken)
    used = {v.get("c") for v in d["boards"].values()}
    board = {"label": b["label"].strip()[:30], "c": next((c for c in COLORS if c not in used), COLORS[0]),
             "x": cell[0] * PITCH[0], "y": cell[1] * PITCH[1], "rx": RX, "ry": RY,
             "about": b["about"].strip()[:600], "icon": (b.get("icon") or "🗂").strip()[:4],
             "made": datetime.now(ZoneInfo(TZ)).strftime("%-d %b %Y")}
    d["boards"][b["key"]] = board
    return {**board, "key": b["key"], "where": SIDE.get(cell, f"at lattice cell {cell}")}


def live_count(d):
    """Cards on the board right now: not parked, not the thesis. His cap is config.CARD_CAP."""
    return sum(1 for n in d["nodes"] if n["id"] not in d["layout"]["parked"] and n["type"] != "thesis")


def card_op(d, op, placed):
    """park / unpark / move / close one existing card. -> (line for Telegram, node id to check strictly or
    None), or None when there was nothing to do. Nothing is ever deleted."""
    n = next((x for x in d["nodes"] if x["id"] == op.get("id")), None)
    if not n or n["type"] == "thesis":
        return None
    nid, lay, parked = n["id"], d["layout"]["nodes"], d["layout"]["parked"]
    title = n["title"] if len(n["title"]) <= 70 else n["title"][:69].rsplit(" ", 1)[0] + "…"
    today_ = datetime.now(ZoneInfo(TZ))
    kind = op.get("op")
    if kind == "park":
        if nid in parked:
            return None
        parked[nid] = {"reason": (op.get("reason") or "").strip()[:120] or "parked from chat",
                       "date": today_.strftime("%Y-%m-%d"), "from": dict(lay[nid])}
        return f"🅿️ Parked “{title}”", None
    if kind == "unpark":
        if nid not in parked:
            return None
        back = parked.pop(nid).get("from")
        xy = place(n["board"], d["boards"], d["nodes"], d["layout"], [], placed)   # its old spot may be taken now
        if back and all(abs(back["x"] - lay[o["id"]]["x"]) + abs(back["y"] - lay[o["id"]]["y"]) > 235
                        for o in d["nodes"] if o["id"] != nid and o["board"] == n["board"]
                        and o["id"] not in parked and o["id"] in lay):
            lay[nid] = back
        elif xy:
            lay[nid] = {"x": xy[0], "y": xy[1]}
            placed.append((n["board"], xy))
        return f"↩️ Back on the board: “{title}”", None
    if kind == "move":
        board = (op.get("board") or "").strip()
        if board not in d["boards"] or board in ("attic", "parked") or board == n["board"]:
            return None
        xy = place(board, d["boards"], d["nodes"], d["layout"], [], placed)
        if not xy:
            return f"“{title}” stays where it is — {d['boards'][board].get('label', board)} is full", None
        placed.append((board, xy))
        n["board"] = board
        lay[nid] = {"x": xy[0], "y": xy[1]}
        if nid in parked:
            parked[nid]["from"] = dict(lay[nid])
        return f"➡️ Moved “{title}” to {d['boards'][board].get('label', board)}", (None if nid in parked else nid)
    if kind == "close":
        if n["type"] != "decision" or n.get("open") is False:
            return None
        n["open"] = False
        n["meta"] = [m for m in n.get("meta", []) if m != "open"] + ["closed " + today_.strftime("%-d %b %Y")]
        return f"✓ Closed: “{title}”", None
    return None


def snapshot(label):
    SNAPS.mkdir(parents=True, exist_ok=True)
    dest = SNAPS / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{re.sub(r'[^a-z0-9]+', '-', label.lower())[:40]}"
    shutil.copytree(STORE, dest)
    for old in sorted(SNAPS.iterdir())[:-KEEP]:
        shutil.rmtree(old, ignore_errors=True)
    return dest


def restore(snap):
    for f in Path(snap).glob("*.json"):
        shutil.copy2(f, STORE / f.name)


def new_id(title, taken):
    words = [w for w in re.findall(r"[a-z0-9]+", (title or "").lower()) if w not in retrieve.STOP][:3] or ["item"]
    base = "n-" + "-".join(words)
    nid, i = base, 2
    while nid in taken:
        nid, i = f"{base}-{i}", i + 1
    return nid


def save_image(src, name):
    """A local path or a URL -> site/media/<name>.jpg, 800px wide, like every card image."""
    out = SITE / "media" / f"{name}.jpg"
    try:
        if str(src).startswith("http"):
            with urllib.request.urlopen(urllib.request.Request(src, headers=UA), timeout=15) as r:
                tmp = DATA / f"_img_{name}"
                tmp.write_bytes(r.read(8_000_000))
                src = tmp
        im = Image.open(src).convert("RGB")
        if im.width > 800:
            im = im.resize((800, round(im.height * 800 / im.width)), Image.LANCZOS)
        im.save(out, quality=86, optimize=True)
        return f"media/{name}.jpg"
    except Exception:
        return None


def add(d, node, enriched, placed):
    """Add one first-read node. Returns (node id, board actually used)."""
    taken = {n["id"] for n in d["nodes"]}
    nid = new_id(node["title"], taken)
    mine = [m for m in enriched["messages"] if m["id"] in node["messages"]]
    links = [L for m in mine for L in m["links"]]
    anchors = [t["id"] for t in node["related"] if t["id"] in taken]

    board = node["board"]
    xy = place(board, d["boards"], d["nodes"], d["layout"], anchors, placed)
    if not xy:                        # board full: file it, say so — this is the cue to split the board
        board = "loose"
        xy = place(board, d["boards"], d["nodes"], d["layout"], anchors, placed)
    if not xy:
        raise RuntimeError(f"no room on {node['board']} or Loose Threads")
    placed.append((board, xy))

    today = datetime.now(ZoneInfo(TZ)).strftime("%-d %b %Y")
    n = {"id": nid, "board": board, "type": node["type"], "title": node["title"],
         "body": node["body"], "detail": node["detail"], "meta": [today, "first read"],
         "tg": node["messages"]}
    if node["type"] not in ("fact", "decision"):
        n["verdict"] = node["verdict"]
    if node["type"] == "decision":
        n["open"] = node["open"]
    if node["headline"]:
        n["headline"] = node["headline"]
    if node["note"]:
        n["note"] = node["note"]
    if links:
        n["url"] = links[0]["url"]
        if links[0].get("kind") == "youtube":
            n["source"] = "youtube"
        elif links[0].get("url"):
            n["source"] = urllib.parse.urlsplit(links[0]["url"]).netloc.removeprefix("www.")
        extra = [{"label": L.get("title") or L["url"], "url": L["url"]} for L in links[1:] if L.get("url")]
        if extra:
            n["sources"] = extra

    img = next((p for m in mine for p in m["images"]), None)
    if not img and links:
        L = links[0]
        img = (f"https://img.youtube.com/vi/{_yt(L['url'])}/hqdefault.jpg" if L.get("kind") == "youtube"
               else L.get("image") or None)
    if img:
        rel = save_image(img, str(node["messages"][0]))
        if rel:
            n["img"] = rel
            n["cap"] = node["body"]

    d["nodes"].append(n)
    d["layout"]["nodes"][nid] = {"x": xy[0], "y": xy[1]}
    d["threads"] += [{"a": nid, "b": t["id"], "label": t["label"].strip()}
                     for t in node["related"] if t["id"] in taken and t["label"].strip()]
    return nid, board


def _yt(url):
    from capture import video_id
    return video_id(url)

