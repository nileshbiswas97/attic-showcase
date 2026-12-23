# Attic

**A brain store: a place to keep the things I save, where each one is read and connected to the idea it belongs to.**

> **This is a sample.** Attic is a personal project, so my real boards, messages and history are private. Everything you see here uses invented data.

I'm a consultant, not a software engineer. I built this with AI tools, mainly Claude Code, which wrote the code.

## The problem

I save screenshots, videos, links and half-thoughts all day, then never look at them again. Saving feels like progress. What I needed was someone to read each one and say: does this change anything?

## What it does

1. **I send anything to a Telegram chat.** No sorting, no labels.
2. **It reads the actual content:** the text inside screenshots, video captions, web pages, PDFs.
3. **It gives a verdict:** ↑ strengthens · ↓ weakens · → no impact · ⚠ worth checking.
4. **It keeps a card on a private board,** linked to related cards, and replies in the chat.

Storing and connecting is the point. It can also act on what's stored, such as setting a reminder or parking a card I'm done with.

It can't listen to voice notes or open Instagram links. It says so instead of guessing.

![The sample board after one run](docs/board.jpg)

## How it works

```mermaid
flowchart TD
    A[Telegram chat] --> B[Group messages<br/>sent close together]
    B --> C[Read screenshots,<br/>captions, links, PDFs]
    C --> D[Find related cards<br/>keyword search]
    D --> E[One Claude call<br/>fixed answer format]
    E --> F{Checks in code}
    F -- message skipped --> E
    F -- card tied to no message --> X[Dropped]
    F -- passes --> G[Snapshot, file,<br/>validate, publish]
    G --> H[Private board]
    G --> I[Reply in chat]
```

The AI makes one judgement. Plain code does the rest: grouping, filing, undo, a monthly spending cap.

## One worked example (invented data)

The board holds an idea for free neighbourhood repair evenings. One card says the room is the only real cost, budgeted at 40 an evening.

| | |
|---|---|
| **I send** | a link to the town hall's new prices, then "does this kill the repair evening?" |
| **It reads** | the page: the room goes from 40 to 90, but the library annexe stays free |
| **Verdict** | ↓ weakens, linked to the budget card: "breaks the budget assumption" |
| **It replies** | "It kills the town hall version, not the idea. The room goes from 40 to 90, but the library annexe next door stays free on weekday evenings." |

## How often I use it

I've used it since August 2026. In its current form it handled 45 items between 2 October and 13 December, about four a week. The first two months were busier.

## What I didn't trust it with, and how I checked it

**Messaging people and deleting things.** It doesn't do either on its own.

- **Messages:** the bot is set up to write only to my own chat.
- **Deleting:** there is no delete action for cards. If I say "delete", the card is parked and can come back. `/undo` reverses its last change.

**How I checked:** I don't check every verdict by hand. I rely on limits in the code: cards tied to no message are dropped, skipped messages are caught, and unproven claims are marked "worth checking". Two of those checks came from replaying old messages and seeing a model get them wrong. You can run [the tests](tests/test_guard.py) yourself.

It's a personal tool, so I don't limit which personal things I save. That's why my real board is private.

## What broke and what I changed

- **Images I couldn't read back.** I first saved things in Notion, but its image links expire, and screenshots were half the point. I moved capture to Telegram.
- **A message that vanished.** The "all done" marker moved the bookmark past something I'd sent while a run was still going. The marker no longer touches the bookmark.
- **"Success" that wasn't.** Three updates reported success but went to a preview copy, so my board stayed old. The code now asks the host what is actually live.
- **A cheap model that made things up.** I replayed old messages through a small model. It invented a card and silently dropped an item. I used a stronger model and added [checks in code](live/guard.py). A newer small model later matched the stronger one on 16 past batches, so it took over at a fraction of the cost.

## Try it

Needs Python 3.11+. No keys, no cost. Node.js is optional and adds the board check.

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python run_sample.py
.venv/bin/python tests/test_guard.py
```

Then open `site/index.html`. The sample runs the real pipeline without Telegram or publishing. **The model answers in `sample_data` are hand-written stand-ins.**

### Use your own API key

No key is included. To get real answers from Claude on the same sample data:

1. Copy `.env.example` to `.env`.
2. Put your own key after `ANTHROPIC_API_KEY=`. Git ignores `.env`, so it stays on your machine.
3. Run `.venv/bin/python run_sample.py --live`. Your account is charged for the usage.

I left out the parts tied to my own setup (backups, a desk display, the regular digest, saving board layout).
