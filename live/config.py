"""Paths, keys, models and prices for the live worker — one place to change any of them."""

import os
from pathlib import Path

from dotenv import load_dotenv

LIVE = Path(__file__).resolve().parent
ROOT = LIVE.parent
STORE = LIVE / "store"
DATA = LIVE / "data"                  # usage log, queue — data, not code (gitignored)
SITE = ROOT / "site"

load_dotenv(ROOT / ".env")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
ATTIC_BOT_TOKEN = os.getenv("ATTIC_BOT_TOKEN", "")

# 15 Nov 2026: Claude Haiku 5.5 reads every item and does the web lookups. Replayed on 16 real bundles
# it matched what Sonnet 5.5 had filed, at ~$0.001 a read instead of ~$0.018, and a lookup is ~$0.025
# instead of $0.12–0.20 (the search fee is most of it). Sonnet 5.5 stays one env var away.
# (History: 2 Oct, Haiku 4.5 failed the same replay — invented content, dropped an item — so Sonnet read.)
FIRST_READ_MODEL = os.getenv("ATTIC_FIRST_READ_MODEL", "claude-haiku-5-5")
FIRST_READ_EFFORT = os.getenv("ATTIC_FIRST_READ_EFFORT", "medium")
READ_ON_ARRIVAL = True
BUNDLE_QUIET_S = 20                   # start reading this long after his last message…
BUNDLE_MAX_S = 60                     # …but never more than this after his first (his rule: 60 s at most)
RESEARCH_MODEL = os.getenv("ATTIC_RESEARCH_MODEL", "claude-haiku-5-5")
RESEARCH_EFFORT = os.getenv("ATTIC_RESEARCH_EFFORT", "medium")
AUTO_LOOKUPS_PER_DAY = int(os.getenv("ATTIC_AUTO_LOOKUPS_PER_DAY", "8"))   # his questions get looked up at once;
                                                                           # past this, a lookup waits behind a button
CARD_CAP = 25                         # his rule, 13 Oct 2026: no more than 25 live cards at a time
RESEARCH_PER_MONTH = int(os.getenv("ATTIC_RESEARCH_PER_MONTH", "4"))
RESEARCH_PER_WEEK = 1
DIGEST_EVERY_DAYS = 3        # the "what's waiting on you" note; code-built, $0
DIGEST_MAX = 5
DIGEST_AT = (9, 30)          # local time; a missed morning just means the next one
MONTHLY_CAP_USD = float(os.getenv("ATTIC_MONTHLY_CAP_USD", "2.00"))

# $ per million tokens — platform.claude.com/docs/en/about-claude/pricing, read 15 Nov 2026
PRICES = {
    "claude-haiku-5-5":  dict(i=0.10, w=0.125, r=0.01, o=0.50),   # ×5 when the prompt is over 100K tokens
    "claude-haiku-4-5":  dict(i=1.00, w=1.25, r=0.10, o=5.00),
    "claude-sonnet-5-5": dict(i=2.00, w=2.50, r=0.10, o=10.0),
    "claude-opus-5-5":   dict(i=4.00, w=5.00, r=0.20, o=20.0),
}
LONG_PROMPT = {"claude-haiku-5-5": (100_000, 5)}                  # (prompt tokens, price multiplier above it)
WEB_SEARCH_USD = 10.0 / 1000          # per search; web fetch has no fee beyond tokens

BOARD_GEOMETRY = dict(rx=660, ry=620, clearance=235)   # every board is the same size

TZ = os.getenv("ATTIC_TZ", "UTC")
