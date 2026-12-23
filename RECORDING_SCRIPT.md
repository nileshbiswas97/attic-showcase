# Screen recording: about 80 seconds, sample data only

**Before you press record**
- Run `clear`, then `PS1='$ '` in the terminal so your username and folder don't show.
- Turn on Do Not Disturb. Close other tabs, hide bookmarks, and close Telegram.
- Run `.venv/bin/python run_sample.py` once, then open `site/index.html` and press **Home**.
- Record only the terminal and that one browser window.

| Time | Show | Say |
|---|---|---|
| 0–10s | README, top | "I save screenshots, videos and links all day and never look at them again. Attic is my brain store: it keeps them, reads them, and connects each one to an idea. My real one is private, so this is all sample data." |
| 10–22s | `sample_data/images/poll.png` | "Normally I'd send these to a private Telegram bot. Here's a screenshot, a price page, a video and a claim from a reel." |
| 22–38s | Run `.venv/bin/python run_sample.py`, scroll to the four verdicts | "Each gets one verdict. The poll strengthens the idea. The room price weakens it. The video changes nothing." |
| 38–50s | Point at ⚠ worth checking | "This one is a number with no source, so it's marked worth checking. It doesn't count until it's verified." |
| 50–64s | Browser: click **Repair Evenings**, then **Read** on the room hire card | "Everything lands on a board, linked to what it affects. This price breaks the budget on that card." |
| 64–76s | Run `.venv/bin/python tests/test_guard.py` | "I don't take the AI's word for it. If it invents a card, code drops it. If it skips a message, code notices and asks again." |
| 76–82s | README, "What I didn't trust it with" | "What I didn't trust it with, and how I checked, is written up here." |

The offline answers are hand-written, so add at 22s: "The answers in this offline demo are pre-written; the pipeline is real."
