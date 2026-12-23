"""One bundle, end to end: read it, look things up, act on it, publish, answer the owner.

    run(messages)          new messages → chat answers, cards, reminders, card instructions, boards
    followup(messages)     his reply to a card → that same card updated, or an instruction carried out
    check_now(card id)     a queued web pass: the "Look it up" button, or the weekly slot
    card_ops_now(ops)      park / move / close from a button

Since 15 Nov 2026 (Haiku 5.5: a read ~$0.001, a lookup ~$0.025) his questions are looked up at once,
up to AUTO_LOOKUPS_PER_DAY; past that a lookup waits behind a button. The monthly cap still holds.

If anything after the store write fails (validate, deploy), the store is restored
from the snapshot and the board is rebuilt, so a bad item can never leave the
board half-changed. The messages stay queued and the owner gets told once.
"""

import html
import json
import logging
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import build
import capture
import db
import deploy
import guard
import models
import notify
import prompts
import retrieve
import store_ops
from config import (AUTO_LOOKUPS_PER_DAY, CARD_CAP, FIRST_READ_EFFORT, FIRST_READ_MODEL, MONTHLY_CAP_USD,
                    RESEARCH_MODEL, ROOT, TZ)

sys.path.insert(0, str(ROOT))


spent_this_month = db.spent_this_month


def bump_state(ids):
    """Keep the Mac's old manual flow in step: it fetches only above this id."""
    p = ROOT / "state.json"
    if not p.exists():
        return
    s = json.loads(p.read_text())
    s["last_message_id"] = max(s.get("last_message_id", 0), max(ids))
    p.write_text(json.dumps(s, indent=2) + "\n")


def today():
    return datetime.now(ZoneInfo(TZ)).strftime("%a %-d %b %Y")


def item_text(content):
    return "\n".join(b["text"] for b in content if b.get("type") == "text")


log = logging.getLogger("alfred")
MSG_KEYS = ("chat", "unclear", "reminders", "card_ops")
CHAT_MEMORY, CHAT_MEMORY_H = 8, 3            # how much recent conversation a read is shown


def day_key():
    return datetime.now(ZoneInfo(TZ)).strftime("%Y-%m-%d")


def lookups_left():
    if spent_this_month() >= MONTHLY_CAP_USD:
        return 0
    return max(0, AUTO_LOOKUPS_PER_DAY - db.count("auto_lookups", day_key()))


def remember(who, text):
    """A short rolling memory of the conversation, so "and the cheaper one?" makes sense a minute later."""
    text = " ".join((text or "").split())
    if text:
        logbook = db.get("chatlog", []) + [{"at": db.now(), "who": who, "text": text[:400]}]
        db.put("chatlog", logbook[-CHAT_MEMORY:])


def recent_chat():
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=CHAT_MEMORY_H)).isoformat(timespec="seconds")
    rows = [r for r in db.get("chatlog", []) if r["at"] >= cutoff]
    if not rows:
        return []
    return [{"type": "text", "text": "RECENT CONVERSATION (already handled — context only, do not act on it again):\n"
             + "\n".join(f"{r['who']}: {r['text']}" for r in rows)}]


def first_read(msgs, extra_system="", extra_blocks=()):
    """Enrich + first read + guard. No side effects beyond the API call and the usage log.
    The model sees the bundle's messages numbered 1..n; ids are mapped back before the guard."""
    ids = [m["id"] for m in msgs]
    alias = {mid: i + 1 for i, mid in enumerate(ids)}
    back = {v: k for k, v in alias.items()}
    enriched = capture.enrich(msgs)
    d = store_ops.load()
    query = " ".join(m["text"] for m in enriched["messages"]) + " " + " ".join(
        (L.get("title") or "") + " " + (L.get("description") or "")
        for m in enriched["messages"] for L in m["links"])
    live, shelf = retrieve.related(d["nodes"], d["layout"], query)
    bundle = capture.prompt_blocks(enriched, alias)
    content = ([{"type": "text", "text": prompts.related_block(live, shelf)}] + list(extra_blocks)
               + recent_chat() + bundle)
    system = prompts.system_prompt(today(), d["boards"]) + extra_system
    boards = {k for k in d["boards"] if k not in ("attic", "parked")}

    def read(extra=(), tag="live"):
        out, _, cost, _ = models.first_read(FIRST_READ_MODEL, system, content + list(extra), prompts.SCHEMA,
                                            tag=f"{tag} {ids}", effort=FIRST_READ_EFFORT)
        for n in out.get("nodes", []):
            n["messages"] = [back.get(m, m) for m in n.get("messages", [])]
        for b_ in out.get("new_boards", []):
            b_["messages"] = [back.get(m, m) for m in b_.get("messages", [])]
        for k in MSG_KEYS:
            for x in out.get(k, []):
                x["message"] = back.get(x.get("message"), x.get("message"))
        return (*guard.check(out, ids, boards), cost)

    out, problems, missing, cost = read()
    if missing:
        out, p2, missing, c2 = read([guard.retry_note([alias[m] for m in missing])], "live retry")
        problems += p2
        cost += c2
    return enriched, item_text(bundle), out, missing, problems, cost


class PublishError(RuntimeError):
    """The board check or the deploy refused; .short is one line fit for Telegram."""
    def __init__(self, short, full):
        super().__init__(full)
        self.short = short


def publish(label, lenient=True, strict=()):
    """mark new -> build -> validate -> deploy -> commit. Raises on any failure.
    Layout is lenient — where HE put a card is his call — except for `strict`: the cards being placed
    by code in this publish, which must land inside their board and clear of others."""
    import mark_new
    mark_new.main()
    build.write_site()
    args = (["--lenient-layout"] if lenient else []) + ([f"--strict={','.join(strict)}"] if strict else [])
    v = subprocess.run([sys.executable, str(ROOT / "validate.py")] + args, capture_output=True, text=True)
    if v.returncode:
        bad = [l.strip(" ✗") for l in v.stdout.splitlines() if l.strip().startswith("✗")]
        raise PublishError("the board check failed: " + "; ".join(bad[:2]), "validate failed:\n" + v.stdout[-800:])
    url = deploy.deploy(label)
    if (ROOT / "site" / ".git").exists():        # only ever commit to the board's own local repo
        subprocess.run(["git", "-C", str(ROOT / "site"), "add", "-A"], capture_output=True)
        subprocess.run(["git", "-C", str(ROOT / "site"), "commit", "-q", "-m", label], capture_output=True)
    return url


def cap_reached(ids, tell):
    db.mark(ids, "waiting", error="monthly cap reached")
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    if tell and db.get("cap_told") != month:
        notify.say(f"🎩 This month's ${MONTHLY_CAP_USD:.2f} is spent, so new items are queued, not lost. "
                   "They'll be read on the 1st — or tell me to raise the cap.")
        db.put("cap_told", month)
    return {"ids": ids, "status": "waiting"}


def _publish_or_restore(snap, ids, label, tell, strict=()):
    try:
        publish(label, strict=strict)
    except Exception as e:
        store_ops.restore(snap)
        build.write_site()
        tries = db.fail(ids, str(e)[:500])
        if tell:
            why = html.escape(getattr(e, "short", None) or str(e).splitlines()[0][:200])
            if tries < db.MAX_TRIES:
                notify.say(f"🎩 I read it but couldn't put it on the board ({why}). The board is unchanged; "
                           f"I'll try again in about {db.RETRY_MIN} minutes.")
            else:
                notify.say(f"🎩 I've tried {tries} times and still can't put this on the board ({why}). "
                           "It's kept, not lost — this needs a fix on my side.")
        raise


class Speaker:
    """Alfred's side of one exchange: the first thing he says replaces his "on it" message, the rest follow."""

    def __init__(self, ack, tell, first_id):
        self.ack, self.tell, self.problems = ack, tell, []
        self.mid = notify.where(first_id)[1] if first_id >= notify.DM_BASE else None

    def take(self):
        ack, self.ack = self.ack, None
        return ack

    def progress(self, text):
        if self.tell and self.ack:
            notify.edit(notify.OWNER, self.ack, text)

    def _note(self, r):
        if not r.get("ok"):
            self.problems.append("telegram: " + str(r.get("description", "?")))
        return r

    def text(self, text, buttons=None):
        if not self.tell:
            return {"ok": True, "result": {"message_id": 0}}
        ack = self.take()
        r = notify.edit(notify.OWNER, ack, text, buttons=buttons or []) if ack else {"ok": False}
        if not r.get("ok"):
            r = notify.say(text, reply_to=self.mid, buttons=buttons)
        return self._note(r)

    def card(self, node, nid, ids, updated=False, check=None):
        if self.tell:
            self._note(notify.filed(node, nid, "", ids, ack=self.take(), updated=updated, check=check))

    def reminder(self, r):
        if self.tell:
            self._note(notify.reminder_set(r, reply_to=self.mid, ack=self.take()))


def look_up(x, bundle_text, tag):
    """Run the web pass for one card draft or chat answer and fold what it found back in. -> cost."""
    is_card = "title" in x
    draft = {k: x[k] for k in ("title", "body", "reply") if x.get(k)}
    try:
        res, usage, cost, _, _ = models.research(RESEARCH_MODEL, bundle_text, draft, x["lookup"], tag=tag,
                                                 mode="lookup" if is_card else "answer", today=today())
    except Exception as e:                       # a failed lookup never loses the item: the draft stands
        log.warning("lookup failed (%s) — keeping the first draft", str(e).splitlines()[0][:200])
        return 0.0
    db.bump("auto_lookups", day_key())
    if is_card and res.get("title") and res.get("detail"):
        x.update(title=res["title"], body=res["body"] or x["body"], detail=res["detail"],
                 reply=res["reply"] or x["reply"], nudge=res["nudge"], needs_lookup=False)
        if x["type"] not in ("fact", "decision"):
            x["verdict"] = res["verdict"]
        x["_sources"], x["_looked_up"] = res["sources"], len(res["sources"]) or usage["searches"]
    elif not is_card and res.get("reply"):
        x.update(reply=res["reply"], needs_lookup=False)
        x["_sources"] = res["sources"]
    return cost


def update_card(d, nid, node, ids):
    """His reply folded into an existing card (never a second card)."""
    card = next(n for n in d["nodes"] if n["id"] == nid)
    stamp = datetime.now(ZoneInfo(TZ))
    card.update({"title": node["title"], "body": node["body"], "detail": node["detail"]})
    if card.get("img"):
        card["cap"] = node["body"]
    if card["type"] not in ("fact", "decision"):
        card["verdict"] = node["verdict"]
    card["meta"] = [m for m in card.get("meta", []) if not m.startswith(("updated", "looked up"))] + [
        ("looked up " if node.get("_looked_up") else "updated ") + stamp.strftime("%-d %b")]
    card["tg"] = sorted(set(card.get("tg", []) + list(ids)))
    if card["type"] == "decision" and node.get("open") is False and card.get("open") is not False:
        card["open"] = False                        # he decided it in his reply
        card["meta"] = [m for m in card["meta"] if m != "open"] + ["closed " + stamp.strftime("%-d %b %Y")]
    if node.get("_sources"):
        have = {s["url"] for s in card.get("sources", [])}
        card["sources"] = card.get("sources", []) + [s for s in node["_sources"] if s["url"] not in have]
    taken = {n["id"] for n in d["nodes"]}
    have = {(t["a"], t["b"]) for t in d["threads"]}
    d["threads"] += [{"a": nid, "b": t["id"], "label": t["label"].strip()} for t in node["related"]
                     if t["id"] in taken and t["id"] != nid and (nid, t["id"]) not in have and t["label"].strip()]
    return card


def due_utc(when):
    """The model's local 'YYYY-MM-DDTHH:MM' -> UTC ISO. A moment already gone moves to the same time tomorrow."""
    t = datetime.fromisoformat(when)
    t = t.replace(tzinfo=ZoneInfo(TZ)) if t.tzinfo is None else t
    now = datetime.now(timezone.utc)
    while t <= now:
        t += timedelta(days=1)
    return t.astimezone(timezone.utc).isoformat(timespec="seconds")


def sources_line(sources, n=3):
    e = html.escape
    links = [f'<a href="{e(s_["url"], quote=True)}">{e(s_["label"][:40])}</a>' for s_ in (sources or [])[:n]
             if s_.get("url", "").startswith("http")]
    return ("\n\n<i>🔎 " + " · ".join(links) + "</i>") if links else ""


def run(msgs, publish_site=True, tell=True):
    return _handle(msgs, None, publish_site, tell)


def followup(msgs, publish_site=True, tell=True, card_only=False):
    """His reply to a card: the same card, updated — or an instruction about it carried out."""
    nid = msgs[0].get("follow")
    if not any(n["id"] == nid for n in store_ops.load()["nodes"]):     # card gone (undone?) — a new item then
        for m in msgs:
            m["follow"] = None
        return _handle(msgs, None, publish_site, tell)
    return _handle(msgs, nid, publish_site, tell, card_only)


def _handle(msgs, current, publish_site, tell, card_only=False):
    """card_only: a merge pass — these messages' reminders, answers and instructions were already handled
    by the read that found the card; this pass only folds the new information into it."""
    ids = [m["id"] for m in msgs]
    if spent_this_month() >= MONTHLY_CAP_USD:
        return cap_reached(ids, tell)
    say = Speaker(next((m.get("ack") for m in msgs if m.get("ack")), None), tell, ids[0])
    spoken = []                                   # goes into the conversation memory once this exchange is over

    if current:
        card0 = next(n for n in store_ops.load()["nodes"] if n["id"] == current)
        enriched, bundle_text, out, missing, problems, cost = first_read(msgs, prompts.FOLLOW_UP, [card_block(card0)])
        out["nodes"] = out["nodes"][:1]
        for n in out["nodes"]:
            n["same_as"] = ""
        for op in out["card_ops"]:
            op["id"] = op.get("id") or current
        if card_only:
            out["reminders"], out["chat"], out["card_ops"], out["unclear"] = [], [], [], []
    else:
        enriched, bundle_text, out, missing, problems, cost = first_read(msgs)

    # one thing, one card: a node that develops an existing card is re-read against that card, below
    d0 = store_ops.load()
    mergeable = {n["id"] for n in d0["nodes"] if n["id"] not in d0["layout"]["parked"] and n["type"] != "thesis"}
    merges = [] if current else [n for n in out["nodes"] if (n.get("same_as") or "").strip() in mergeable]
    nodes = [n for n in out["nodes"] if n not in merges]

    # 1 · the web, straight away, for what he asked
    wants = [x for x in nodes + [c for c in out["chat"] if c["kind"] == "answer"]
             if x.get("needs_lookup") and (x.get("lookup") or "").strip()]
    for x in wants[:2]:
        if lookups_left() <= 0:
            break
        say.progress("🔎 Looking it up…")
        cost += look_up(x, bundle_text, f"auto {ids}")

    # 2 · the board
    d = store_ops.load()
    placed, filed, updated, ops_done = [], [], None, []
    made = [store_ops.add_board(d, b) for b in out["new_boards"] if b["key"] not in d["boards"]]
    if current and nodes:
        updated = nodes[0]
        update_card(d, current, updated, ids)
    else:
        for node in nodes:
            nid, board = store_ops.add(d, node, enriched, placed)
            n = next(x for x in d["nodes"] if x["id"] == nid)
            if node.get("_sources"):
                n["sources"] = (n.get("sources") or []) + node["_sources"]
            if node.get("_looked_up"):
                n["meta"] = [n["meta"][0], "looked up"]
            filed.append((node, nid, board))
    strict = [nid for _, nid, _ in filed]
    for op in out["card_ops"]:
        r = store_ops.card_op(d, op, placed)
        if r:
            ops_done.append(r[0])
            strict += [r[1]] if r[1] else []
    if made or filed or updated or ops_done:
        snap = store_ops.snapshot(f"before {ids}")
        store_ops.save(d)
        if publish_site:
            label = "; ".join([f"new board {b['label']}" for b in made] + [n["title"][:60] for n, _, _ in filed] +
                              ([f"updated {current}"] if updated else []) + [o[2:60] for o in ops_done])
            _publish_or_restore(snap, ids, "Alfred: " + label, tell, strict=strict)

    # 3 · what only the database holds — after the publish, so a retry can't double it
    checks = {}
    for node, nid, _ in filed:
        for loop in node["open_loops"]:
            db.add_loop(nid, loop["kind"], loop["ask"])
        for dt in node["dates"]:
            db.add_loop(nid, "date", dt["what"], due=dt["date"])
        checks[nid] = queue_web(nid, node)
    if updated:
        db.replace_loops(current, updated["open_loops"])
        for dt in updated["dates"]:
            db.add_loop(current, "date", dt["what"], due=dt["date"])
        checks[current] = queue_web(current, updated)
    set_ = []
    for r in out["reminders"]:
        node_id = current or next((nid for node, nid, _ in filed if r["message"] in node["messages"]), None) \
            or next((n["same_as"].strip() for n in merges if r["message"] in n["messages"]), None) \
            or ((r.get("card") or "").strip() if (r.get("card") or "").strip() in mergeable else None)
        due = due_utc(r["when"])
        rid = db.add_reminder(due, r["text"].strip()[:200], node_id, r["repeat"])
        set_.append({"id": rid, "due": due, "text": r["text"].strip()[:200], "repeat": r["repeat"], "node": node_id})

    # 4 · the answer, in the chat
    e = html.escape
    for b in made:
        say.text(notify.board_made(b))
    for node, nid, board in filed:
        say.card({**node, "board": board}, nid, node["messages"], check=checks.get(nid))
        spoken.append(node["reply"])
    if updated:
        cardnow = next(n for n in d["nodes"] if n["id"] == current)
        say.card({**updated, "board": cardnow["board"]}, current, ids, updated=True, check=checks.get(current))
        spoken.append(updated["reply"])
    if ops_done:
        say.text("\n".join(e(o) for o in ops_done) + over_cap_line(d))
    for r in set_:
        say.reminder(r)
        spoken.append(f"(set a reminder: {r['text']} — {notify.when_text(r['due'])})")
    for c in out["chat"]:
        if c["kind"] == "status":
            say.text(status_text(exclude=ids))
        else:
            tail = sources_line(c.get("_sources"))
            if c.get("needs_lookup") and not tail:
                tail = "\n\n<i>From memory — today's web lookups are used up, so check anything that may have changed.</i>"
            say.text("🎩 " + e(c["reply"]) + tail)
            spoken.append(c["reply"])
    asked = set()
    for q in out["unclear"]:
        if tell:
            if say.ack:                                  # the question is its own message, so he can reply to it
                say.text("🎩 One question so I get this right — just below.")
            r = notify.ask(q["question"], q["message"])
            if r.get("ok"):
                asked_map = db.get("questions", {})
                asked_map[str(r["result"]["message_id"])] = q["message"]
                db.put("questions", asked_map)
        asked.add(q["message"])
        spoken.append(q["question"])
    problems += say.problems

    # 5 · the queue
    by_msg = {}
    for node, nid, _ in filed:
        for i in node["messages"]:
            by_msg.setdefault(i, []).append(nid)
    merging = {i for n in merges for i in n["messages"]}
    for i in ids:
        if i in by_msg:
            db.mark([i], "filed", nodes=by_msg[i])
        elif updated:
            db.mark([i], "filed", nodes=[current])
        elif i in asked:
            db.mark([i], "asked")
        elif i not in missing and i not in merging:
            db.mark([i], "filed", nodes=[current] if current else None)   # answered, reminded or carried out
    if missing:
        db.fail(missing, "not covered after retry")
    merged = []
    for mnode in merges:
        sub = [{**m, "follow": mnode["same_as"].strip(), "ack": say.take()} for m in msgs if m["id"] in mnode["messages"]]
        if sub:
            r = followup(sub, publish_site, tell, card_only=True)
            merged.append(r.get("updated"))
            spoken += r.get("spoken", [])
            cost += r.get("usd", 0)
    if tell and say.ack and not (made or filed or updated or ops_done or set_ or out["chat"] or asked or merged):
        say.text("🎩 Noted." if not missing else "🎩 I couldn't make sense of that one — I'll try again in a few minutes.")
    channel_ids = [i for i in ids if i < notify.DM_BASE]
    if channel_ids:
        bump_state(channel_ids)
    if ops_done:
        spoken.append("(" + "; ".join(ops_done) + ")")
    if not card_only:                             # his words, then Alfred's — remembered for the next exchange
        for m in msgs:
            remember("Owner", m.get("text") or ("(sent a photo)" if m.get("images") else "(sent a file)"))
        for line in spoken:
            remember("Alfred", line)
    return {"ids": ids, "spoken": spoken, "filed": [nid for _, nid, _ in filed], "updated": current if updated else None,
            "merged": merged, "ops": ops_done, "reminders": [r["id"] for r in set_],
            "chat": len(out["chat"]), "asked": sorted(asked), "boards": [b["key"] for b in made],
            "missing": missing, "problems": problems, "usd": round(cost, 4)}


def over_cap_line(d):
    n = store_ops.live_count(d)
    return f"\n\n<i>🗂 {n} cards on the board · your cap is {CARD_CAP}.</i>" if n > CARD_CAP else \
           f"\n\n<i>🗂 {n} cards on the board.</i>"


def card_ops_now(ops, label="Alfred: card action"):
    """park / unpark / move / close from a button. -> the lines to show (empty when nothing changed)."""
    d = store_ops.load()
    placed, done, strict = [], [], []
    for op in ops:
        r = store_ops.card_op(d, op, placed)
        if r:
            done.append(r[0])
            strict += [r[1]] if r[1] else []
    if done:
        snap = store_ops.snapshot(label)
        store_ops.save(d)
        try:
            publish(f"{label}: " + "; ".join(o[2:60] for o in done), strict=strict)
        except Exception:
            store_ops.restore(snap)
            build.write_site()
            raise
    return done


def short_error(err):
    """The one line of an error that says what actually went wrong."""
    bad = [l.strip(" ✗") for l in (err or "").splitlines() if l.strip().startswith("✗")]
    return (bad[0] if bad else (err or "unknown").splitlines()[0])[:140]


def status_text(exclude=()):
    """His "what's the issue?" — answered from the real state, never guessed."""
    e = html.escape
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT id, status, error, tries, text FROM messages "
                                           "WHERE status IN ('failed','new','waiting','asked') ORDER BY date")]
        last = c.execute("SELECT MAX(filed_at) FROM messages WHERE status='filed'").fetchone()[0]
    rows = [r for r in rows if r["id"] not in set(exclude)]
    lines = ["🎩 <b>Where things stand</b>", ""]
    if not rows:
        lines.append("Nothing is stuck — everything you've sent is on the board.")
    for r in rows[:6]:
        what = e(" ".join((r["text"] or "a photo").split())[:50])
        if r["status"] == "failed":
            nxt = (f"I'll retry in ~{db.RETRY_MIN} min" if r["tries"] < db.MAX_TRIES
                   else f"gave up after {r['tries']} tries — needs a fix on my side")
            lines.append(f"✗ “{what}” — {e(short_error(r['error']))}; {nxt}")
        elif r["status"] == "asked":
            lines.append(f"❓ “{what}” — waiting for your answer to my question")
        elif r["status"] == "waiting":
            lines.append(f"⏸ “{what}” — held: {e(r['error'] or 'monthly cap reached')}")
        else:
            lines.append(f"⏳ “{what}” — in the queue, reading shortly")
    if len(rows) > 6:
        lines.append(f"…and {len(rows) - 6} more")
    if last:
        lines += ["", "Last thing filed: " + datetime.fromisoformat(last).astimezone(ZoneInfo(TZ)).strftime("%-d %b, %H:%M")]
    lines.append(f"Spent ${spent_this_month():.2f} of ${MONTHLY_CAP_USD:.2f} this month.")
    return "\n".join(lines)


def queue_web(nid, node):
    """Queue the web work a card needs, if any. Returns the kind, so the reply can carry the button."""
    if node.get("needs_lookup") and node.get("lookup", "").strip():
        db.queue_check(nid, node["lookup"], "lookup")
        return "lookup"
    if node.get("needs_check") and node.get("verdict") == "warn":
        db.queue_check(nid, node["check_reason"], "check")
        return "check"
    return None


def check_now(nid, how="tapped", tell=True):
    """Run the queued web pass for one card: his question looked up, or a claim checked."""
    row = next((r for r in db.open_checks() if r["node"] == nid), None)
    if not row:
        return {"node": nid, "status": "nothing queued"}
    if spent_this_month() >= MONTHLY_CAP_USD:
        if tell:
            notify.say(f"🎩 This month's ${MONTHLY_CAP_USD:.2f} is spent — the lookup stays queued for the 1st.")
        return {"node": nid, "status": "cap"}
    d = store_ops.load()
    card = next((n for n in d["nodes"] if n["id"] == nid), None)
    if not card:
        db.finish_check(nid, 0, "gone")
        return {"node": nid, "status": "card gone"}
    content = [card_block(card)]
    node = {"messages": card.get("tg", []), "type": card["type"], "title": card["title"],
            "body": card["body"], "detail": card["detail"], "verdict": card.get("verdict", "none"),
            "reply": "", "nudge": "", "lookup": row["reason"]}
    problems = []
    try:
        res, usage, cost, _, _ = models.research(RESEARCH_MODEL, item_text(content),
                                                 {"title": card["title"], "body": card["body"]}, row["reason"],
                                                 tag=f"{how} {row['kind']} {nid}", mode=row["kind"] or "check",
                                                 today=today())
    except models.ModelError as e:
        if tell:
            notify.say(f"🎩 The lookup didn't work this time ({e}). It stays queued.")
        return {"node": nid, "status": "failed", "error": str(e)}
    if not (res.get("title") and res.get("detail")):
        return {"node": nid, "status": "nothing usable", "raw": res.get("raw", "")[:300]}

    snap = store_ops.snapshot(f"before {row['kind']} {nid}")
    d = store_ops.load()
    card = next(n for n in d["nodes"] if n["id"] == nid)
    card.update({"title": res["title"], "body": res["body"] or card["body"], "detail": res["detail"]})
    if card.get("img"):
        card["cap"] = card["body"]
    if card["type"] not in ("fact", "decision"):
        card["verdict"] = res["verdict"]
    label = "looked up" if row["kind"] == "lookup" else "checked"
    card["meta"] = [m for m in card.get("meta", []) if not m.startswith(("looked up", "checked", "first read"))] + [
        f"{label} " + datetime.now(ZoneInfo(TZ)).strftime("%-d %b")]
    have = {s["url"] for s in card.get("sources", [])}
    card["sources"] = card.get("sources", []) + [s for s in res.get("sources", []) if s["url"] not in have]
    store_ops.save(d)
    _publish_or_restore(snap, card.get("tg", [0])[:1], f"Alfred: {label} {nid}", tell)
    db.finish_check(nid, cost, how)

    if tell:
        node.update({"board": card["board"], "verdict": card.get("verdict", "none"), "title": res["title"],
                     "reply": res.get("reply") or res["title"], "nudge": res.get("nudge", ""),
                     "_looked_up": len(res.get("sources", [])) or usage.get("searches", 0)})
        text = notify.card_text(node, nid, updated=True)
        r = notify.edit(notify.OWNER, row["msg"], text, buttons=notify.card_buttons(nid)) if row.get("msg") else {"ok": False}
        if not r.get("ok"):
            notify.remember_card(notify.say(text, buttons=notify.card_buttons(nid)), nid)
    return {"node": nid, "status": "done", "usd": round(cost, 4), "sources": len(res.get("sources", [])),
            "tool_errors": res.get("tool_errors", [])}


def card_block(n):
    lines = [f"CURRENT CARD ({n['id']}, board {n['board']}, type {n['type']}, verdict {n.get('verdict', '-')}):"]
    for k in ("headline", "title", "body", "note"):
        if n.get(k):
            lines.append(f"{k}: {n[k]}")
    lines += [f"detail: {p}" for p in n.get("detail", [])]
    if n["type"] == "decision":
        lines.append("decision is " + ("closed" if n.get("open") is False else "OPEN"))
    for l in db.open_loops(n["id"]):
        if l["kind"] != "date":
            lines.append(f"still open for him ({l['kind']}): {l['ask']}")
    return {"type": "text", "text": "\n".join(lines)}
