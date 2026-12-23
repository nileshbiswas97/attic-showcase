"""/undo — put the board back the way it was before Alfred's last change.

Every change to the store is preceded by a snapshot (store_ops.snapshot). Undo restores the newest
one and publishes; that snapshot then moves to data/undone/, so a second /undo goes one step further
back. Nothing is lost: an undone snapshot can be copied back by hand.

Alfred always shows what an undo would do and waits for a tap — it never runs on a bare command.
"""

import json
import shutil
from datetime import datetime
from pathlib import Path

import build
import store_ops
from config import DATA, STORE

UNDONE = DATA / "undone"


def latest():
    snaps = sorted(p for p in store_ops.SNAPS.iterdir() if p.is_dir()) if store_ops.SNAPS.exists() else []
    return snaps[-1] if snaps else None


def _load(folder):
    f = lambda name: json.loads((Path(folder) / name).read_text())   # noqa: E731
    return f("nodes.json"), f("layout.json")


def preview():
    """-> (snapshot name, list of human lines) or (None, reason)."""
    snap = latest()
    if not snap:
        return None, "There's nothing to undo."
    old_nodes, old_lay = _load(snap)
    cur_nodes, cur_lay = _load(STORE)
    old = {n["id"]: n for n in old_nodes}
    cur = {n["id"]: n for n in cur_nodes}
    lines = []
    for nid in cur.keys() - old.keys():
        lines.append(f"removes “{cur[nid]['title'][:80]}”")
    for nid in old.keys() - cur.keys():
        lines.append(f"brings back “{old[nid]['title'][:80]}”")
    for nid in old.keys() & cur.keys():
        if old[nid] != cur[nid]:
            lines.append(f"reverts “{cur[nid]['title'][:60]}” to its earlier version")
    moved = sum(1 for k in old_lay["nodes"].keys() & cur_lay["nodes"].keys() if old_lay["nodes"][k] != cur_lay["nodes"][k])
    parked = set(old_lay["parked"]) ^ set(cur_lay["parked"])
    if moved:
        lines.append(f"moves {moved} card{'s' if moved != 1 else ''} back")
    if parked:
        lines.append(f"un-does {len(parked)} park/unpark")
    when = datetime.strptime(snap.name[:15], "%Y%m%d-%H%M%S").strftime("%-d %b, %H:%M")
    return snap.name, [f"from {when}"] + (lines or ["no visible change (layout bookkeeping only)"])


def apply(name):
    """Restore snapshot `name` (must still be the newest) and publish. -> True, or raises."""
    import worker
    snap = latest()
    if not snap or snap.name != name:
        raise RuntimeError("the board changed since you asked — send /undo again")
    safety = store_ops.SNAPS.parent / "undo-safety"
    shutil.rmtree(safety, ignore_errors=True)
    shutil.copytree(STORE, safety)                      # the state we're leaving, in case publishing fails
    store_ops.restore(snap)
    try:
        worker.publish(f"Alfred: undo to {name}", lenient=True)
    except Exception:
        store_ops.restore(safety)
        build.write_site()
        raise
    UNDONE.mkdir(parents=True, exist_ok=True)
    shutil.move(str(snap), UNDONE / snap.name)
    return True
