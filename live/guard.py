"""Checks on a first read before anything reaches the board.

Found by the replays: a model can return a node tied to no message (invented from the context it was
shown), cover none of the bundle at all (the item silently vanishes), or shorten long message ids.
None of that may reach the board. Message ids arrive here already mapped back from the small numbers
the model sees (worker.first_read).
"""

import re
from datetime import datetime

LIST_KEYS = ("nodes", "chat", "reminders", "card_ops", "new_boards", "unclear")


def check(out, ids, boards=None):
    """-> (out, cleaned in place · [problems] · [message ids nothing covers])
    boards: the existing board keys; a node on a board that neither exists nor is being created
    goes to Loose Threads, the home for anything that doesn't fit yet."""
    ids, problems = set(ids), []
    for k in LIST_KEYS:
        out.setdefault(k, [])
    out["new_boards"] = [b for b in out["new_boards"] if re.fullmatch(r"[a-z]{2,20}", b.get("key", ""))]
    for b in out["new_boards"]:
        b["messages"] = [m for m in b.get("messages", []) if m in ids]
    known = set(boards or ()) | {b["key"] for b in out["new_boards"]}
    kept = []
    for n in out["nodes"]:
        mine = [m for m in n.get("messages", []) if m in ids]
        if not mine:
            problems.append(f"dropped a node tied to no message: {n.get('title', '')[:60]!r}")
            continue
        if boards is not None and n.get("board") not in known:
            problems.append(f"unknown board {n.get('board')!r} → loose")
            n["board"] = "loose"
        n["messages"] = mine
        kept.append(n)
    out["nodes"] = kept
    for k in ("chat", "unclear", "card_ops"):
        out[k] = [x for x in out[k] if x.get("message") in ids]
    good = []
    for r in out["reminders"][:6]:
        try:
            datetime.fromisoformat(r["when"])
        except (ValueError, TypeError, KeyError):
            problems.append(f"dropped a reminder with an unreadable time: {r.get('when')!r}")
            continue
        if r.get("message") in ids and (r.get("text") or "").strip():
            good.append(r)
    out["reminders"] = good
    covered = {m for n in kept for m in n["messages"]} | {m for b in out["new_boards"] for m in b["messages"]}
    for k in ("chat", "unclear", "card_ops", "reminders"):
        covered |= {x["message"] for x in out[k]}
    return out, problems, sorted(ids - covered)


def retry_note(missing):
    return {"type": "text", "text": (
        f"Your previous answer covered nothing for message(s) {', '.join(map(str, missing))}. "
        "Every message must be covered by a node, a chat answer, a reminder, a card instruction, a new board "
        "or an `unclear` question. Answer again, covering all of them.")}
