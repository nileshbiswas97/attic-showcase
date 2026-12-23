"""Alfred — the always-on part. One chat: the owner's DM.

    ./.venv/bin/python live/bot.py      (on the box: the `attic` service)

- Anything he sends — text, links, photos, PDFs, videos — gets a 👀 at once and an "on it" reply; Alfred
  shows "typing…" while he reads; the "on it" message is then edited into the answer. The answer is in
  the chat itself: a reply to a question, a card's gist, a reminder set, a card parked or moved.
- Reminders are real: REMIND_EVERY_S he sends what is due, with Done / snooze buttons, nudges once or
  twice if it is ignored, and delivers late (saying so) if the box was offline at the time.
- Messages sent close together are one thought: reading starts BUNDLE_QUIET_S after
  the last one, and never more than BUNDLE_MAX_S after the first.
- A reply to one of Alfred's cards (or to his own earlier message) continues THAT card.
  A reply to one of Alfred's questions is the answer to it.
- His questions are looked up on the web straight away (AUTO_LOOKUPS_PER_DAY a day); past that, and for
  claims to verify, the card carries a button, and one waiting check runs each week.
- Back online after 20+ hours, he says so: Telegram keeps a bot's messages for only a day.
- The old Attic channel is retired (2 Oct 2026) — it is the archive of the first 114 items.

Long polling, no webhook, nothing exposed. Only one copy may poll the token at a time.
"""

import asyncio
import html
import json
import logging
import os
import sys
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, MessageEntity, ReactionTypeEmoji, Update
from telegram.error import NetworkError
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, filters)

import capture
import db
import notify
import undo
import worker
import store_ops
from config import (ATTIC_BOT_TOKEN, AUTO_LOOKUPS_PER_DAY, BUNDLE_MAX_S, BUNDLE_QUIET_S, CARD_CAP, DATA,
                    MONTHLY_CAP_USD, RESEARCH_PER_MONTH, TZ)
from notify import DM_BASE, OWNER, SEG

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
log = logging.getLogger("alfred")
for noisy in ("httpx", "apscheduler"):
    logging.getLogger(noisy).setLevel(logging.ERROR)   # "tick skipped" while a publish runs is expected

busy = asyncio.Lock()                     # one writer on the board at a time
RESTART_FLAG = DATA / "restart.flag"      # sync_to_box.sh drops this; Alfred exits 3 and systemd restarts him
MAX_FILE = 19_500_000                     # the Bot API won't hand a bot anything over 20 MB
REMIND_EVERY_S = 20
NAG_AFTER = timedelta(hours=3)            # an untouched reminder gets nudged — twice at most, daytime only
OFFLINE_NOTICE = timedelta(hours=20)      # Telegram keeps a bot's unread messages for ~24 h
_last_online_check = 0.0


def urls_of(m):
    found = []
    for ent, text in m.parse_entities([MessageEntity.URL, MessageEntity.TEXT_LINK]).items():
        found.append(ent.url if ent.type == MessageEntity.TEXT_LINK else text)
    for ent, text in m.parse_caption_entities([MessageEntity.URL, MessageEntity.TEXT_LINK]).items():
        found.append(ent.url if ent.type == MessageEntity.TEXT_LINK else text)
    return list(dict.fromkeys(u.strip() for u in found if u.strip()))


def owner_only(fn):
    async def wrapped(update: Update, ctx):
        if not update.effective_chat or update.effective_chat.id != OWNER:
            return
        return await fn(update, ctx)
    return wrapped


async def fetch_media(m, item_id):
    """Download what he attached. -> (image paths, media kind, files). Never raises: what can't be had is
    recorded as such, so the read says so plainly instead of the message vanishing."""
    media = DATA / "media"
    media.mkdir(parents=True, exist_ok=True)
    images, kind, files = [], None, []

    async def grab(obj, dest):
        if (getattr(obj, "file_size", 0) or 0) > MAX_FILE:
            return False
        try:
            f = await obj.get_file()
            await f.download_to_drive(str(dest))
            return True
        except Exception as e:
            log.warning("couldn't download an attachment: %s", str(e).splitlines()[0][:150])
            return False

    doc, vid = m.document, (m.video or m.animation or m.video_note)
    mime = (doc.mime_type or "") if doc else ""
    name = (getattr(doc, "file_name", None) or getattr(vid, "file_name", None) or "").strip()
    if m.photo:
        if await grab(m.photo[-1], media / f"{item_id}.jpg"):
            images, kind = [str(media / f"{item_id}.jpg")], "photo"
    elif doc and mime.startswith("image/"):
        dest = media / f"{item_id}{Path(name).suffix or '.jpg'}"
        if await grab(doc, dest):
            images, kind = [str(dest)], "photo"
    elif doc and (mime == "application/pdf" or name.lower().endswith(".pdf")):
        dest = media / f"{item_id}.pdf"
        files.append({"kind": "pdf", "name": name or "file.pdf", "path": str(dest)} if await grab(doc, dest) else
                     {"kind": "other", "name": name or "a PDF", "note": "over 20 MB, too large for me to download"})
    elif vid or mime.startswith("video/"):
        v, dest, frames = vid or doc, media / f"{item_id}.mp4", []
        if await grab(v, dest):
            frames = await asyncio.to_thread(capture.video_frames, dest, media / str(item_id))
            dest.unlink(missing_ok=True)                  # the stills are what's read; the video isn't kept
        if not frames and getattr(v, "thumbnail", None) and await grab(v.thumbnail, media / f"{item_id}_thumb.jpg"):
            frames = [str(media / f"{item_id}_thumb.jpg")]
        images, kind = frames, ("video" if frames else None)
        files.append({"kind": "video", "name": name or "a video", "frames": len(frames)})
    elif doc:
        files.append({"kind": "other", "name": name or "a file", "note": mime or "unknown type"})
    return images, kind, files


async def store_item(m, follow=None, placeholder=None, text=None, part=0):
    """One Telegram message -> one queued item (attachments downloaded), with Alfred's 'on it' reply.
    part: a message split into several items (digest reply "1. … 2. …") — each part gets its own id."""
    item_id = DM_BASE + part * SEG + m.message_id
    images, kind, files = (await fetch_media(m, item_id)) if part == 0 else ([], None, [])
    try:
        await m.set_reaction([ReactionTypeEmoji("👀")])
    except Exception:
        pass
    ack = None
    if placeholder:
        try:
            ack = (await m.reply_text(placeholder)).message_id
        except Exception:
            log.exception("couldn't send the 'on it' message")
    db.add_message({"id": item_id, "date": m.date.astimezone(timezone.utc).isoformat(),
                    "text": (m.text or m.caption or "") if text is None else text, "urls": urls_of(m), "images": images,
                    "media_kind": kind, "chat": OWNER, "mid": m.message_id, "ack": ack, "follow": follow,
                    "files": files})
    log.info("queued #%s%s%s", item_id, f" → follow-up on {follow}" if follow else "",
             f" · {files[0]['kind']} attached" if files else "")


def open_bundle():
    """A new message that isn't a follow-up still waiting to be read?"""
    return any(m["status"] == "new" and not m.get("follow") for m in db.pending())


@owner_only
async def direct(update: Update, ctx):
    m = update.message
    reply_to = m.reply_to_message.message_id if m.reply_to_message else None

    # 0. audio: he can't listen, and says so rather than staying silent
    if (m.voice or m.audio) and not (m.caption or "").strip():
        await m.reply_text("🎩 I can't listen to audio yet. Type it, or tap the mic on your keyboard and send "
                           "me the words — that works well.")
        return

    # 1. answering one of Alfred's questions
    asked = db.get("questions", {})
    if reply_to and str(reply_to) in asked:
        item = asked.pop(str(reply_to))
        db.put("questions", asked)
        ack = (await m.reply_text("🎩 Thank you — reading it again with that…")).message_id
        with db.conn() as c:
            # an item that was filed AND asked about already has a card: the answer updates that card
            row = c.execute("SELECT nodes FROM messages WHERE id=?", (item,)).fetchone()
            card = (json.loads(row["nodes"] or "[]") or [None])[0] if row else None
            c.execute("UPDATE messages SET text = COALESCE(text,'') || ?, status='new', date=?, ack=?, follow=? "
                      "WHERE id=?",
                      (f"\n[his answer to Alfred's question: {m.text or m.caption or ''}]",
                       datetime.now(timezone.utc).isoformat(), ack, card, item))
        return

    # 2. continuing a card: a reply to Alfred's card message, or to his own earlier item
    card = None
    if reply_to:
        card = db.get("cards", {}).get(str(reply_to)) or db.card_for_message(reply_to)
    if card:
        await store_item(m, follow=card, placeholder="🎩 Adding that to the card…")
        return

    # 3. a new item; the first of a burst gets the "on it" message, the rest join it quietly
    await store_item(m, placeholder=None if open_bundle() else
                     "🎩 On it — reading in a moment. Send anything else that goes with it.")


async def keep_typing(stop: asyncio.Event):
    while not stop.is_set():
        await asyncio.to_thread(notify.typing)
        try:
            await asyncio.wait_for(stop.wait(), 4.5)
        except asyncio.TimeoutError:
            pass


async def work(fn, *args):
    """Run a worker job in a thread, with "typing…" showing until it's done."""
    stop = asyncio.Event()
    t = asyncio.create_task(keep_typing(stop))
    try:
        r = await asyncio.to_thread(fn, *args)
        log.info("done %s", r)
        return r
    except Exception:
        log.exception("failed: %s %s", getattr(fn, "__name__", fn), args[:1])
    finally:
        stop.set()
        await t


async def tick(ctx: ContextTypes.DEFAULT_TYPE):
    if RESTART_FLAG.exists() and not busy.locked():
        RESTART_FLAG.unlink()
        log.info("new code arrived — restarting")
        os._exit(3)                               # systemd's Restart=on-failure brings him straight back
    if busy.locked():
        return
    now = datetime.now(timezone.utc)
    db.retry_failed()                             # a failed item gets another go after a few minutes
    todo = [m for m in db.pending() if m["status"] == "new"]
    async with busy:
        for m in [m for m in todo if m.get("follow")]:        # each reply updates its own card
            if (now - datetime.fromisoformat(m["date"])).total_seconds() >= BUNDLE_QUIET_S:
                await work(worker.followup, [m])
        fresh = [m for m in todo if not m.get("follow")]
        if fresh:
            dates = [datetime.fromisoformat(m["date"]) for m in fresh]
            if (now - max(dates)).total_seconds() >= BUNDLE_QUIET_S or \
               (now - min(dates)).total_seconds() >= BUNDLE_MAX_S:
                for b in capture.bundle(fresh):
                    await work(worker.run, b)


async def on_error(update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Wi-Fi blips make polling raise NetworkError and recover on their own — one warning line,
    not a "No error handlers are registered" traceback."""
    if isinstance(ctx.error, NetworkError):
        log.warning("telegram network blip (auto-recovers): %s", ctx.error)
        return
    log.error("unhandled error", exc_info=ctx.error)


def next_due(r):
    """The next occurrence of a repeating reminder, after now."""
    t, now = datetime.fromisoformat(r["due"]), datetime.now(timezone.utc)
    while t <= now:
        if r["repeat"] == "daily":
            t += timedelta(days=1)
        elif r["repeat"] == "weekly":
            t += timedelta(days=7)
        else:                                           # monthly: same day next month, clamped to its length
            y, mth = (t.year + 1, 1) if t.month == 12 else (t.year, t.month + 1)
            for day in (t.day, 30, 29, 28):
                try:
                    t = t.replace(year=y, month=mth, day=day)
                    break
                except ValueError:
                    continue
    return t.isoformat(timespec="seconds")


async def remind_tick(ctx: ContextTypes.DEFAULT_TYPE):
    """Send what is due. If Telegram can't be reached the reminder stays pending and goes out late."""
    now = datetime.now(timezone.utc)
    for r in db.reminders(("pending",), until=now.isoformat(timespec="seconds")):
        late = now - datetime.fromisoformat(r["due"]) > timedelta(minutes=20)
        sent = await asyncio.to_thread(notify.reminder_fire, r, late)
        if not sent.get("ok"):
            break
        db.set_reminder(r["id"], state="sent", sent_at=db.now(), msg=sent["result"]["message_id"])
        if r["repeat"] != "none":
            db.add_reminder(next_due(r), r["text"], r["node"], r["repeat"])
        log.info("reminder #%s sent%s", r["id"], " (late)" if late else "")
    if 8 <= datetime.now(ZoneInfo(TZ)).hour < 22:
        for r in db.reminders(("sent",)):
            if r["nags"] < 2 and now - datetime.fromisoformat(r["sent_at"]) > NAG_AFTER:
                sent = await asyncio.to_thread(notify.reminder_fire, r, False, True)
                if sent.get("ok"):
                    db.set_reminder(r["id"], nags=r["nags"] + 1, sent_at=db.now(), msg=sent["result"]["message_id"])
    await online_check(ctx, now)


async def online_check(ctx, now):
    """Once a minute: can Telegram be reached? Back after a long gap, tell him what that means."""
    global _last_online_check
    if now.timestamp() - _last_online_check < 60:
        return
    _last_online_check = now.timestamp()
    try:
        await ctx.bot.get_me()
    except Exception:
        return
    last = db.get("last_online")
    db.put("last_online", now.isoformat(timespec="seconds"))
    if last and now - datetime.fromisoformat(last) > OFFLINE_NOTICE:
        tz = ZoneInfo(TZ)
        since = datetime.fromisoformat(last).astimezone(tz)
        lost_before = (now - timedelta(hours=24)).astimezone(tz)
        await ctx.bot.send_message(
            OWNER, f"🎩 I'm back. I was offline from {since:%a %-d %b, %H:%M} until now. Telegram only holds "
                   f"your messages for me for a day, so anything you sent before {lost_before:%a %-d %b, %H:%M} "
                   "never reached me — send it again and I'll pick it up. Reminders that came due meanwhile "
                   "are arriving now.")
        log.info("back online after %s", now - datetime.fromisoformat(last))


def snooze_to(act):
    now = datetime.now(ZoneInfo(TZ))
    if act == "h":
        t = now + timedelta(hours=1)
    elif act == "e":
        t = now.replace(hour=19, minute=0, second=0, microsecond=0)
        t += timedelta(days=0 if now < t - timedelta(minutes=15) else 1)
    else:
        t = (now + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
    return t.astimezone(timezone.utc).isoformat(timespec="seconds")


def reminders_view():
    e = html.escape
    rows = db.reminders(("pending", "sent"))
    if not rows:
        return ("⏰ Nothing set. Just say it: “remind me to call the bank on Friday at 6”, "
                "“every Monday morning remind me to review the week”.", None)
    lines, keys = ["⏰ <b>Reminders</b>", ""], []
    for i, r in enumerate(rows[:10], 1):
        rep = f" · {notify.REPEAT[r['repeat']]}" if r["repeat"] in notify.REPEAT else ""
        when = "open — waiting for you" if r["state"] == "sent" else notify.when_text(r["due"])
        lines.append(f"{i}. <b>{e(r['text'])}</b>\n    {e(when)}{rep}")
        keys.append(InlineKeyboardButton(f"✗ {i}", callback_data=f"rem:c:{r['id']}"))
    lines += ["", "<i>Tap ✗ and a number to cancel one.</i>"]
    return "\n".join(lines), InlineKeyboardMarkup([keys[i:i + 5] for i in range(0, len(keys), 5)])


async def reminder_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """rem:<d done | x cancel | c cancel from the list | h +1 hour | e this evening | t tomorrow 9>:<id>"""
    q = update.callback_query
    if not q or q.from_user.id != OWNER:
        return
    try:
        _, act, rid = (q.data or "").split(":")
        r = db.reminder(int(rid))
    except ValueError:
        r = None
    if not r:
        return await q.answer("That reminder is gone.")
    e = html.escape
    if act == "c":
        db.set_reminder(r["id"], state="cancelled")
        await q.answer("✗ Cancelled")
        text, markup = reminders_view()
        return await q.edit_message_text(text, parse_mode="HTML", reply_markup=markup)
    if act == "d":
        db.set_reminder(r["id"], state="done")
        await q.answer("✓ Done")
        return await q.edit_message_text(f"✓ <s>{e(r['text'])}</s>", parse_mode="HTML")
    if act == "x":
        db.set_reminder(r["id"], state="cancelled")
        await q.answer("✗ Cancelled")
        return await q.edit_message_text(f"✗ Cancelled: <s>{e(r['text'])}</s>", parse_mode="HTML")
    due = snooze_to(act)
    db.set_reminder(r["id"], due=due, state="pending", nags=0)
    await q.answer("💤 Snoozed")
    await q.edit_message_text(f"💤 <b>{e(r['text'])}</b>\n<i>I'll remind you {e(notify.when_text(due))}.</i>",
                              parse_mode="HTML")


async def park_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """park:<card> / unpark:<card> — under every card message."""
    q = update.callback_query
    if not q or q.from_user.id != OWNER:
        return
    op, nid = (q.data or "").split(":", 1)
    await q.answer("🅿️ Parking it…" if op == "park" else "↩️ Bringing it back…")
    async with busy:
        done = await work(worker.card_ops_now, [{"id": nid, "op": op, "reason": "parked from chat"}],
                          f"Alfred: {op} from chat")
    if done is None:
        return await ctx.bot.send_message(OWNER, "🎩 That didn't go through — the board is unchanged.")
    other = InlineKeyboardButton("↩️ Unpark", callback_data=f"unpark:{nid}") if op == "park" else \
        InlineKeyboardButton("🅿️ Park", callback_data=f"park:{nid}")
    try:
        await q.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("📖 Open card", url=f"{notify.BOARD_URL}/#{nid}"), other]]))
    except Exception:
        pass


@owner_only
async def reminders_cmd(update: Update, ctx):
    text, markup = reminders_view()
    await update.message.reply_html(text, reply_markup=markup)


@owner_only
async def board_cmd(update: Update, ctx):
    d = await asyncio.to_thread(store_ops.load)
    parked = d["layout"]["parked"]
    per = {}
    for n in d["nodes"]:
        if n["id"] not in parked and n["type"] != "thesis":
            per[n["board"]] = per.get(n["board"], 0) + 1
    total = sum(per.values())
    lines = [f"🗂 <b>{total} cards on the board</b> · your cap is {CARD_CAP}" + (" ✓" if total <= CARD_CAP else
             f" — {total - CARD_CAP} over"), ""]
    lines += [f"{notify.icon(b)} {html.escape(notify.name(b))} · {n}" for b, n in sorted(per.items(), key=lambda x: -x[1])]
    lines += ["", f"🅿️ {len(parked)} parked (a shelf, not a bin)",
              "<i>To tidy: tap 🅿️ Park under any of my card messages, or tell me “park the … card”.</i>"]
    await update.message.reply_html("\n".join(lines), reply_markup=InlineKeyboardMarkup(
        [[InlineKeyboardButton("📖 Open the Attic", url=notify.BOARD_URL)]]))


HELP = """🎩 <b>Alfred, at your service.</b> Just talk to me — no commands needed.

<b>Ask me anything</b>
“is this kettle cheaper on the maker's own site?” — I look it up on the web and answer here.

<b>Remind me</b>
“remind me to book the flights on Saturday morning” · “every Sunday evening remind me to plan the week”. I message you at that time, with Done and snooze buttons and a one-tap add-to-calendar.

<b>Save things</b>
Links, screenshots, PDFs, videos, half-thoughts. I read them, tell you what matters, and keep a card on the board.

<b>Keep the board tidy</b>
Tap 🅿️ Park under a card, or say “park this”, “move it to Rabbit Holes”, “that's decided”. Reply to any of my messages to add to that card.

<b>Make a space</b>
“make a board for …”.

/reminders · /board · /undo · /status"""


@owner_only
async def help_cmd(update: Update, ctx):
    await update.message.reply_html(HELP)


async def tapped(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """The "Look it up now" button."""
    q = update.callback_query
    if not q or q.from_user.id != OWNER:
        return
    nid = (q.data or "").split(":", 1)[-1]
    await q.answer("🔎 On it — about half a minute.")
    try:
        await q.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass
    async with busy:
        r = await work(worker.check_now, nid, "tapped")
    if not r or r.get("status") not in ("done", "cap"):
        await ctx.bot.send_message(OWNER, "🎩 That lookup didn't come through — it's still queued.")


@owner_only
async def undo_cmd(update: Update, ctx):
    name, lines = await asyncio.to_thread(undo.preview)
    if not name:
        return await update.message.reply_text(f"🎩 {lines}")
    db.put("undo_pending", name)
    text = "↩️ <b>Undo Alfred's last change?</b>\n\n" + "\n".join(f"• {html.escape(l)}" for l in lines)
    await update.message.reply_html(text, reply_markup=InlineKeyboardMarkup([[
        InlineKeyboardButton("↩️ Undo it", callback_data="undo:yes"),
        InlineKeyboardButton("Leave it", callback_data="undo:no")]]))


async def undo_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not q or q.from_user.id != OWNER:
        return
    name = db.get("undo_pending")
    db.put("undo_pending", None)
    if q.data != "undo:yes" or not name:
        await q.answer("Left as it is.")
        return await q.edit_message_reply_markup(reply_markup=None)
    await q.answer("↩️ Undoing…")
    async with busy:
        ok = await work(undo.apply, name)
    await q.edit_message_text(
        q.message.text_html + ("\n\n✓ <b>Undone</b> — the board is back. /undo again goes one step further."
                               if ok else "\n\n✗ That didn't go through; the board is unchanged."),
        parse_mode="HTML")


async def weekly(ctx: ContextTypes.DEFAULT_TYPE):
    """One queued web pass a week, his own questions first — only if something is waiting."""
    last = db.get("last_weekly")
    if last and datetime.now(timezone.utc) - datetime.fromisoformat(last) < timedelta(days=6, hours=20):
        return
    if db.weekly_checks_this_month() >= RESEARCH_PER_MONTH:
        return
    waiting = db.open_checks()
    if not waiting:
        return
    async with busy:
        r = await work(worker.check_now, waiting[0]["node"], "weekly")
    if r and r.get("status") == "done":
        db.put("last_weekly", datetime.now(timezone.utc).isoformat())


@owner_only
async def start(update: Update, ctx):
    await update.message.reply_html(HELP)


@owner_only
async def status(update: Update, ctx):
    with db.conn() as c:
        q = {s: n for s, n in c.execute("SELECT status, COUNT(*) FROM messages GROUP BY status")}
        loops = c.execute("SELECT COUNT(*) FROM loops WHERE state='open'").fetchone()[0]
    checks = db.open_checks()
    spent = worker.spent_this_month()
    await update.message.reply_text(
        f"🎩 Filed {q.get('filed', 0)} · waiting {q.get('new', 0) + q.get('waiting', 0)} · "
        f"asked {q.get('asked', 0)} · failed {q.get('failed', 0)}\n"
        f"🔎 {len(checks)} card(s) waiting for the web ({db.weekly_checks_this_month()}/{RESEARCH_PER_MONTH} "
        f"weekly checks used this month) · {loops} open loop(s)\n"
        f"💸 ${spent:.2f} of ${MONTHLY_CAP_USD:.2f} this month · {worker.lookups_left()} of "
        f"{AUTO_LOOKUPS_PER_DAY} web lookups left today\n"
        f"⏰ {len(db.reminders(('pending',)))} reminder(s) set")


def main():
    if not ATTIC_BOT_TOKEN or not OWNER:
        sys.exit("ATTIC_BOT_TOKEN and ATTIC_OWNER_CHAT_ID must be set in .env")
    async def setup(_app):
        r = await asyncio.to_thread(notify.set_commands)
        if not r.get("ok"):
            log.warning("couldn't set the command menu: %s", r.get("description"))

    app = Application.builder().token(ATTIC_BOT_TOKEN).post_init(setup).build()
    app.add_handler(CommandHandler("start", start, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("status", status, filters=filters.ChatType.PRIVATE))
    app.add_handler(CallbackQueryHandler(tapped, pattern=r"^chk:"))
    app.add_handler(CommandHandler("undo", undo_cmd, filters=filters.ChatType.PRIVATE))
    app.add_handler(CallbackQueryHandler(undo_button, pattern=r"^undo:"))
    for name, fn in (("reminders", reminders_cmd), ("board", board_cmd), ("help", help_cmd)):
        app.add_handler(CommandHandler(name, fn, filters=filters.ChatType.PRIVATE))
    app.add_handler(CallbackQueryHandler(reminder_button, pattern=r"^rem:"))
    app.add_handler(CallbackQueryHandler(park_button, pattern=r"^(park|unpark):"))
    app.add_handler(MessageHandler(
        filters.ChatType.PRIVATE & ~filters.COMMAND &
        (filters.TEXT | filters.PHOTO | filters.CAPTION | filters.Document.ALL | filters.VIDEO |
         filters.ANIMATION | filters.VIDEO_NOTE | filters.VOICE | filters.AUDIO), direct))
    app.add_error_handler(on_error)
    app.job_queue.run_repeating(tick, interval=5, first=5)
    app.job_queue.run_repeating(remind_tick, interval=REMIND_EVERY_S, first=8)
    app.job_queue.run_daily(weekly, time(10, 30, tzinfo=ZoneInfo(TZ)))
    log.info("Alfred is listening")
    app.run_polling(allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY])


if __name__ == "__main__":
    main()
