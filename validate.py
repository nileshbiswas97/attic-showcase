"""Check the canvas is internally consistent before deploying.

    ./.venv/bin/python validate.py

Reads the board's data by running the built page (live/pagedata.py), so it works
for any formatting and a syntax error fails loudly instead of slipping through a
regex. Catches: invalid JS, duplicate ids, a node with no position, threads to
missing nodes or with no label, nodes outside their own board, overlapping
regions or cards, missing images, unsafe links, layout.json drifting from the
page, and a site/index.html that isn't a fresh build of live/store.

Exits non-zero if anything is wrong, so it can gate a deploy.
"""

import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SITE = ROOT / "site"
sys.path.insert(0, str(ROOT / "live"))
import build  # noqa: E402
from pagedata import PageDataError, read  # noqa: E402

LENIENT = "--lenient-layout" in sys.argv   # his own drags: placement is his call, not an error
# ...except for cards being placed by code in this very publish: those must land inside their board, clear of
# others. (12 Oct 2026: one card he'd dragged past an edge failed EVERY strict publish for a day.)
STRICT = {i for a in sys.argv if a.startswith("--strict=") for i in a[9:].split(",") if i}
CARD_W = 200          # widest a normal card gets
CLOSED_W = 150        # closed decisions are narrower
SAFE_URL = re.compile(r"^https?://", re.I)


def main():
    html = (SITE / "index.html").read_text()
    try:
        d = read(html)
    except PageDataError as e:
        print(f"\n1 problem(s):\n  ✗ {e}")
        sys.exit(1)

    nodes, lay, park = d["NODES"], d["EMBEDDED_LAYOUT"], d["EMBEDDED_PARKED"]
    boards = {n["id"]: n.get("board") for n in nodes}
    threads = [(t.get("a"), t.get("b"), t.get("label") or "") for t in d["THREADS"]]
    regions = {k: dict(x=v["x"], y=v["y"], rx=v["rx"], ry=v["ry"])
               for k, v in d["BOARDS"].items() if all(f in v for f in ("x", "y", "rx", "ry"))}
    # the parked field is computed at runtime, not declared with the others
    pb = re.search(r"const PARK_BASE = \{ x: (-?\d+), y: (-?\d+), rx: (\d+), ry: (\d+) \}", html)
    if pb:
        regions["parked"] = dict(x=int(pb[1]), y=int(pb[2]), rx=int(pb[3]), ry=int(pb[4]))

    closed = {n["id"] for n in nodes if n.get("type") == "decision" and n.get("open") is False}
    ids = set(boards)
    problems, warnings = [], []

    if len(ids) != len(nodes):
        seen, dup = set(), set()
        for n in nodes:
            (dup if n["id"] in seen else seen).add(n["id"])
        problems.append(f"duplicate node ids: {', '.join(sorted(dup))}")
    for n in sorted(ids - set(lay)):
        problems.append(f"node has no position: {n}")
    for n in sorted(set(lay) - ids):
        problems.append(f"position for a node that doesn't exist: {n}")
    for a, b, label in threads:
        for end in (a, b):
            if end not in ids:
                problems.append(f"thread points at a missing node: {a} -> {b} ({end})")
        if not label.strip():
            problems.append(f"thread has no label: {a} -> {b}")

    for n, b in sorted(boards.items()):
        if n in park or b not in regions or n not in lay:
            continue
        r = regions[b]
        if ((lay[n]["x"] - r["x"]) / r["rx"]) ** 2 + ((lay[n]["y"] - r["y"]) / r["ry"]) ** 2 > 1:
            (warnings if LENIENT and n not in STRICT else problems).append(f"node sits outside its board: {n} ({b})")

    names = [k for k in regions if k != "attic"]
    for i, a in enumerate(names):
        for c in names[i + 1:]:
            A, B = regions[a], regions[c]
            if abs(A["x"] - B["x"]) < A["rx"] + B["rx"] and abs(A["y"] - B["y"]) < A["ry"] + B["ry"]:
                problems.append(f"regions overlap: {a} <-> {c}")

    live = [n for n in ids if n not in park and n in lay]
    for i, a in enumerate(live):
        for c in live[i + 1:]:
            if boards[a] != boards[c]:
                continue
            need = (CLOSED_W if a in closed else CARD_W) / 2 + (CLOSED_W if c in closed else CARD_W) / 2
            dist = math.dist((lay[a]["x"], lay[a]["y"]), (lay[c]["x"], lay[c]["y"]))
            if dist < need:
                (warnings if LENIENT and not {a, c} & STRICT else problems).append(
                    f"cards overlap: {a} <-> {c} ({round(dist)}px, need {round(need)})")

    for n in nodes:
        img = n.get("img") or ""
        if img.startswith("media/") and not (SITE / img).exists():
            problems.append(f"missing image: {img}")
        # links come from the open web now — only http(s) may reach an href
        for u in [n.get("url")] + [s.get("url") for s in n.get("sources", [])]:
            if u and not SAFE_URL.match(u):
                problems.append(f"unsafe link on {n['id']}: {u[:60]}")

    saved = json.loads((SITE / "layout.json").read_text())
    if saved.get("nodes") != lay:
        problems.append("layout.json nodes differ from the page — rebuild with live/build.py")
    if saved.get("parked") != park:
        problems.append("layout.json parked differs from the page — rebuild with live/build.py")

    # the store is the source of truth; the page is only its output
    if build.render() != html:
        problems.append("site/index.html is not a fresh build of live/store — run ./.venv/bin/python live/build.py")

    print(f"{len(ids)} nodes · {len(threads)} threads · {len(park)} parked · {len(regions)} regions")
    for w in warnings:
        print(f"  · {w} (his placement — allowed)")
    if problems:
        print(f"\n{len(problems)} problem(s):")
        for p in problems:
            print(f"  ✗ {p}")
        sys.exit(1)
    print("all checks passed")


if __name__ == "__main__":
    main()
