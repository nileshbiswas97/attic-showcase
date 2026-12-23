"""Alfred's voice. Plain Bot API calls, so the worker can speak without the polling loop."""

import html
import json
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from config import ATTIC_BOT_TOKEN, TZ

import os

OWNER = int(os.getenv("ATTIC_OWNER_CHAT_ID", "0") or 0)
CHANNEL = int(os.getenv("ATTIC_CHANNEL_ID", "0") or 0)      # the retired capture channel
BOARD_URL = os.getenv("ATTIC_BOARD_URL", "https://board.example")

ICON = {"repair": "🔧", "rabbit": "🐇", "loose": "🧵"}
NAME = {"repair": "Repair Evenings", "rabbit": "Rabbit Holes", "loose": "Loose Threads"}


def _boards():
    try:
        from config import STORE
        return json.loads((STORE / "boards.json").read_text())
    except Exception:
        return {}


def icon(board):
    return ICON.get(board) or _boards().get(board, {}).get("icon") or "🗂"


def name(board):
    return NAME.get(board) or _boards().get(board, {}).get("label") or board


VERDICT = {"up": "↑ strengthens", "down": "↓ weakens", "none": "→ no impact", "warn": "⚠ worth checking"}


def call(method, **params):
    data = urllib.parse.urlencode({k: (json.dumps(v) if isinstance(v, (dict, list)) else v)
                                   for k, v in params.items()}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{ATTIC_BOT_TOKEN}/{method}", data=data)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return json.load(e)
        except Exception:
            return {"ok": False, "description": f"HTTP {e.code}"}


DM_BASE = 1_000_000_000      # items sent straight to Alfred get ids above this, so they never collide with channel ids
SEG = 100_000_000            # one Telegram message split into several items (a digest reply "1. … 2. …"):
                             # item id = DM_BASE + part * SEG + telegram message id


def where(item_id):
    """(chat, telegram message id) an item came from."""
    return (OWNER, (item_id - DM_BASE) % SEG) if item_id >= DM_BASE else (CHANNEL, item_id)


def say(text, chat=None, preview=False, reply_to=None, buttons=None):
    params = dict(chat_id=chat or OWNER, text=text, parse_mode="HTML",
                  link_preview_options={"is_disabled": not preview})
    if buttons:
        params["reply_markup"] = {"inline_keyboard": buttons}
    if reply_to:
        params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
    return call("sendMessage", **params)


def react(item_id, emoji="🫡"):   # ✅ is not in Telegram's reaction set
    """A small mark on the item itself, so you can see at a glance what has been filed."""
    chat, mid = where(item_id)
    return call("setMessageReaction", chat_id=chat, message_id=mid,
                reaction=[{"type": "emoji", "emoji": emoji}])


def msg_link(message_id):
    return f"https://t.me/c/{str(CHANNEL)[4:]}/{message_id}"


def edit(chat, message_id, text, buttons=None):
    params = dict(chat_id=chat, message_id=message_id, text=text, parse_mode="HTML",
                  link_preview_options={"is_disabled": True})
    if buttons is not None:                       # [] removes the button once it has done its job
        params["reply_markup"] = {"inline_keyboard": buttons}
    return call("editMessageText", **params)


def check_button(nid, kind):
    label = "🔎 Look it up" if kind == "lookup" else "🔎 Check it"
    return [[{"text": label, "callback_data": f"chk:{nid}"}]]


def card_buttons(nid, check=None, parked=False):
    """Under every card message: open it, park it in one tap, and the lookup when one is waiting."""
    rows = [[{"text": "📖 Open card", "url": f"{BOARD_URL}/#{nid}"}] +
            ([] if parked else [{"text": "🅿️ Park", "callback_data": f"park:{nid}"}])]
    return rows + (check_button(nid, check) if check else [])


def typing(chat=None):
    """Shows "Alfred is typing…" for ~5 s — refreshed while he works."""
    return call("sendChatAction", chat_id=chat or OWNER, action="typing")


def remember_card(sent, nid):
    """So a reply to this message continues that card instead of starting a new one."""
    if sent.get("ok"):
        import db
        cards = db.get("cards", {})
        cards[str(sent["result"]["message_id"])] = nid
        db.put("cards", dict(list(cards.items())[-500:]))


def card_text(node, nid, updated=False, check=None):
    """What he reads in Telegram about a card: the answer itself, not an invitation to go and read it."""
    e = html.escape
    lines = [f"{icon(node['board'])} <b>{e(name(node['board']))}</b>" + (" · updated" if updated else ""), "",
             e(node.get("reply") or node.get("teaser") or node["title"])]
    if node.get("nudge"):
        lines += ["", f"👉 <b>{e(node['nudge'])}</b>"]
    if node.get("_looked_up"):
        n = node["_looked_up"]
        lines += ["", f"<i>🔎 Looked it up — {n} source{'s' if n != 1 else ''} on the card.</i>"]
    elif check == "lookup":
        lines += ["", "<i>🔎 This needs the web and today's lookups are used up — tap below, or ask again tomorrow.</i>"]
    elif check == "check":
        lines += ["", "<i>⚠ A claim in this is unverified — tap below to check it.</i>"]
    return "\n".join(lines)


teaser_text = lambda node, nid, his_text="", updated=False, check=None: card_text(node, nid, updated, check)  # noqa: E731


def filed(node, nid, his_text, message_ids, ack=None, updated=False, check=None):
    """Alfred's answer about a card. Replaces his "on it" message when there is one. Reply to it and the
    card is continued; the buttons open it, park it, or run a waiting lookup."""
    import db
    text = card_text(node, nid, updated, check)
    buttons = card_buttons(nid, check)
    chat, mid = where(message_ids[0])
    sent = edit(chat, ack, text, buttons=buttons) if ack else {"ok": False}
    if not sent.get("ok"):
        sent = say(text, chat=OWNER, reply_to=mid if chat == OWNER else None, buttons=buttons)
    remember_card(sent, nid)
    if check and sent.get("ok"):
        db.check_msg(nid, sent["result"]["message_id"])
    return sent


# ---- reminders ----

def local(due_utc):
    from zoneinfo import ZoneInfo
    return datetime.fromisoformat(due_utc).astimezone(ZoneInfo(TZ))


def when_text(due_utc):
    from zoneinfo import ZoneInfo
    d, today_ = local(due_utc), datetime.now(ZoneInfo(TZ)).date()
    days = (d.date() - today_).days
    day = "today" if days == 0 else "tomorrow" if days == 1 else d.strftime("%a %-d %b")
    return f"{day}, {d:%H:%M}"


def cal_link(text, due_utc, details=""):
    """A prefilled Google Calendar event — one tap and Save. No credentials, nothing stored anywhere."""
    d = local(due_utc)
    q = urllib.parse.urlencode({"action": "TEMPLATE", "text": text, "ctz": TZ, "details": details,
                                "dates": f"{d:%Y%m%dT%H%M%S}/{d + timedelta(minutes=30):%Y%m%dT%H%M%S}"})
    return "https://calendar.google.com/calendar/render?" + q


REPEAT = {"daily": "every day", "weekly": "every week", "monthly": "every month"}


def reminder_set(r, reply_to=None, ack=None):
    """Confirms a reminder the moment it is set."""
    e = html.escape
    text = (f"⏰ <b>Reminder set</b> — {e(when_text(r['due']))}"
            + (f" · {REPEAT[r['repeat']]}" if r.get("repeat") in REPEAT else "") + f"\n{e(r['text'])}")
    buttons = [[{"text": "📅 Add to calendar", "url": cal_link(r["text"], r["due"], "Set with Alfred")},
                {"text": "✗ Cancel", "callback_data": f"rem:x:{r['id']}"}]]
    sent = edit(OWNER, ack, text, buttons=buttons) if ack else {"ok": False}
    return sent if sent.get("ok") else say(text, reply_to=reply_to, buttons=buttons)


def reminder_buttons(r):
    return [[{"text": "✓ Done", "callback_data": f"rem:d:{r['id']}"}],
            [{"text": "+1 hour", "callback_data": f"rem:h:{r['id']}"},
             {"text": "This evening", "callback_data": f"rem:e:{r['id']}"},
             {"text": "Tomorrow 9am", "callback_data": f"rem:t:{r['id']}"}]]


def reminder_fire(r, late=False, nag=False):
    """The reminder itself, at its time."""
    e = html.escape
    text = ("⏰ <b>Still open:</b> " if nag else "⏰ ") + f"<b>{e(r['text'])}</b>"
    if late:
        text += f"\n<i>This was due {e(when_text(r['due']))} — I was offline then.</i>"
    if r.get("node"):
        text += f'\n<a href="{BOARD_URL}/#{r["node"]}">its card</a>'
    return say(text, buttons=reminder_buttons(r))


def set_commands():
    """The menu Telegram shows next to the message box."""
    return call("setMyCommands", commands=[
        {"command": "reminders", "description": "What I'm going to remind you about"},
        {"command": "board", "description": "The Attic: how many cards, where"},
        {"command": "undo", "description": "Take back my last change to the board"},
        {"command": "status", "description": "How I'm doing: queue and spend"},
        {"command": "help", "description": "What you can ask me"}])


def board_made(b):
    e = html.escape
    return (f"🗂 <b>New board: {e(b['icon'])} {e(b['label'])}</b>\n\n{e(b['about'])}\n\n"
            f"It sits {e(b['where'])} on the board. Anything you send that belongs there goes straight onto it.")


def ask(question, item_id):
    """Returns the sent message — reply to it and the answer becomes that item's context."""
    e = html.escape
    chat, mid = where(item_id)
    if chat == OWNER:
        return say(f"🎩 <b>Quick question</b>\n\n{e(question)}\n\n<i>Reply to this message with the answer.</i>",
                   reply_to=mid)
    return say(f"🎩 <b>Quick question</b>\n\n{e(question)}\n\n"
               f'<a href="{msg_link(mid)}">your message</a> — <i>reply to this message and I\'ll file it.</i>')
