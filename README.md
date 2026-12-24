<img src="docs/logo.png" width="96" alt="Attic logo: a head in profile with a tangle of thoughts inside">

# Attic

**A brain store: a place to keep the things I save, where each one is read and connected to the idea it belongs to.**

The inspiration is Sherlock Holmes's mind palace: a place in his head where every fact is kept and linked, ready when he needs it. Attic is my version, on a board I can open on my phone.

> **This is a sample.** Attic is a personal project, so my real cards, messages and history are private. The examples and code samples use invented data. Only the zoomed-out board and the usage counts are real.

I'm a consultant, not a software engineer. I built this with AI tools, mainly Claude Code, which wrote the code.

## The problem

I save screenshots, videos, links and half-thoughts all day, then never look at them again. Saving feels like progress. What I needed was someone to read each one and say: does this change anything?

## What it does

1. **I send anything to a Telegram chat.** No sorting, no labels.
2. **It reads the actual content:** the text inside screenshots, video captions, web pages, PDFs. If it can't open something, such as an Instagram link, it says so.
3. **It gives a verdict:** ↑ strengthens · ↓ weakens · → no impact · ⚠ worth checking.
4. **It keeps a card on a private board,** linked to related cards, and replies in the chat.

Storing and connecting is the point. It can also act on what's stored, such as setting a reminder or parking a card I'm done with.

### Sorting: open or parked

**Parked means closed.** When I've read it, decided on it or no longer need it, I park it. The card leaves my working board but keeps its place in the store, so I can reopen it any time. What's left is only what still needs my attention.

![My whole board, zoomed all the way out](docs/board-overview.jpg)

*My real board on 24 December 2026, zoomed all the way out. Each dot is a card. Some topic names are changed, the text is removed and the dots are enlarged.*

### Up close (invented data)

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

## How I use it

In use since August 2026. My board on 24 December:

| Cards filed | Parked (closed) | Still open | Topics |
|:---:|:---:|:---:|:---:|
| **126** | **89** | **37** | **13** |

**7 in 10 cards are already closed.** Things get read, decided and cleared.

## On my phone

Attic runs as an app on my phone, installed from the browser with its own icon. Saving something takes one step: share it to the Telegram chat. On the board I drag to move, pinch to zoom and hold a card to park it.

<img src="docs/phone.jpg" width="260" alt="The sample board at phone size">

The first version was hard to use on a phone. What I improved:

| Before | Now |
|---|---|
| The board flickered and tore when zooming | Fixed, so it zooms cleanly |
| No way to refresh inside the app | A refresh button on the board |
| Phone kept showing old card positions | Changes save themselves and match on phone and desktop |

## What I didn't trust it with, and how I checked it

I kept two decisions for myself and built the checks into the code, so I don't have to review every verdict by hand.

| I didn't trust it to | So it now |
|---|---|
| Message people | Writes only to my own chat |
| Delete things | Parks a card instead, and `/undo` reverses its last change |
| Stick to what I sent | Drops any card that isn't tied to a real message |
| Read everything | Spots a skipped message and asks the AI again |
| Judge unproven claims | Marks them "worth checking" until verified |

**How I checked:** I replayed old messages through it, and the mistakes that turned up became [checks in the code](live/guard.py). You can run [the tests](tests/test_guard.py) yourself.

## What broke and what I changed

| What broke | What I changed | Result |
|---|---|---|
| Notion's image links expired | Moved saving to Telegram | Every screenshot can be read |
| A message sent mid-run was skipped | Separated the "done" marker from the reading position | New messages wait for the next read |
| Updates went to a preview copy | The code confirms what is live | The board I open is the current one |
| A small AI model made up a card | Added checks, then tested a newer model on 16 past batches | Same quality at a fraction of the cost |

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
