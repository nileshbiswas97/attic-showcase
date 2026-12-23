"""Where a new node goes. Existing positions are never touched.

The same search that has been run by hand on every batch: a point inside the
board's ellipse, at least `clearance` px from every live card on that board,
pulled toward the nodes it relates to. Returns None when the board is full —
which is the signal for the "split into dimensions" proposal, not an error.
"""

import math

from config import BOARD_GEOMETRY


def place(board, boards, nodes, layout, anchors=(), already=None):
    region = boards.get(board)
    if not region:
        return None
    cx, cy = region["x"], region["y"]
    rx, ry, need = BOARD_GEOMETRY["rx"], BOARD_GEOMETRY["ry"], BOARD_GEOMETRY["clearance"]
    pos, parked = layout["nodes"], set(layout.get("parked", {}))
    occupied = [(pos[n["id"]]["x"], pos[n["id"]]["y"]) for n in nodes
                if n.get("board") == board and n["id"] in pos and n["id"] not in parked]
    occupied += [xy for b, xy in (already or []) if b == board]
    pulls = [(pos[a]["x"], pos[a]["y"]) for a in anchors if a in pos and a not in parked]

    best = None
    for x in range(cx - rx, cx + rx + 1, 20):
        for y in range(cy - ry, cy + ry + 1, 20):
            if ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 > 0.94 ** 2:
                continue
            clear = min((math.dist((x, y), p) for p in occupied), default=999)
            if clear < need:
                continue
            pull = sum(math.dist((x, y), p) for p in pulls) / len(pulls) if pulls \
                else math.dist((x, y), (cx, cy)) * .3
            score = pull - .4 * clear
            if best is None or score < best[0]:
                best = (score, x, y)
    return (best[1], best[2]) if best else None
