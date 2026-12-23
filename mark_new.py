"""Decide which nodes wear the amber `!` on the next deploy.

    ./.venv/bin/python mark_new.py        (then live/build.py, then validate.py)

A node is new if its id wasn't live after the previous deploy. That comparison
happens here, at build time — the first version worked it out in the browser from
localStorage, so a device arriving for the first time after the feature shipped
treated everything on the wall as seen, and two runs of markers silently vanished.

Reads and writes only live/store:
  deployed_ids.json  ids that were live after the last deploy (updated here)
  known_ids.json     what the page is given as PREV_IDS (baked from the line above)

Run it once per deploy. Running it twice before a deploy promotes this batch to
"already seen" and the markers are lost.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STORE = ROOT / "live" / "store"
NODES = STORE / "nodes.json"
DEPLOYED = STORE / "deployed_ids.json"
BAKED = STORE / "known_ids.json"
LEGACY = ROOT / "site" / "known_ids.json"   # where this used to live, served publicly from site/


def main():
    current = sorted({n["id"] for n in json.loads(NODES.read_text())})
    if not current:
        sys.exit("no nodes in live/store/nodes.json — refusing to write an empty baseline")

    if DEPLOYED.exists():
        prev = json.loads(DEPLOYED.read_text())
    elif LEGACY.exists():                      # one-time move from site/ into the store
        prev = json.loads(LEGACY.read_text())
    else:
        prev = current

    BAKED.write_text(json.dumps(sorted(prev)) + "\n")
    DEPLOYED.write_text(json.dumps(current, indent=1) + "\n")
    if LEGACY.exists():
        LEGACY.unlink()

    new = [i for i in current if i not in prev]
    print(f"{len(current)} nodes · {len(new)} will wear the new marker")
    for i in new:
        print(f"  ! {i}")


if __name__ == "__main__":
    main()
