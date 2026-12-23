"""Pick the few existing nodes a new item should be judged against — locally, for free.

The first plan sent the whole board index with every item. Most of it is noise for
any one item, and a quarter of it is parked or closed. BM25 over titles and notes
finds the dozen that matter; parked/closed nodes sit on a shelf and come back only
when an item genuinely matches one.
"""

import math
import re
from collections import Counter

STOP = set("""the and for with that this from have has are was were you your yours but not all any can
how what why who when which will would could should about into over just more most than then them they
their there here its it's out get got one two use using been being also very really need want like
make made does did done dont don't i'm im ive i've lot lots thing things something some only even""".split())


def tokens(text):
    return [w for w in re.findall(r"[a-z0-9₹$]+", (text or "").lower()) if len(w) > 2 and w not in STOP]


def node_text(n):
    return " ".join(str(n.get(k) or "") for k in ("headline", "title", "body", "cap", "note", "board")) + \
           " " + " ".join((n.get("detail") or [])[:2])


class Index:
    def __init__(self, nodes):
        self.nodes = nodes
        self.docs = [Counter(tokens(node_text(n))) for n in nodes]
        self.lens = [sum(d.values()) for d in self.docs]
        self.avg = (sum(self.lens) / len(self.lens)) if self.lens else 1
        df = Counter(t for d in self.docs for t in d)
        N = len(nodes)
        self.idf = {t: math.log(1 + (N - c + .5) / (c + .5)) for t, c in df.items()}

    def search(self, query, k=12, k1=1.4, b=.75):
        q = set(tokens(query))
        scored = []
        for n, d, L in zip(self.nodes, self.docs, self.lens):
            s = sum(self.idf.get(t, 0) * d[t] * (k1 + 1) / (d[t] + k1 * (1 - b + b * L / self.avg))
                    for t in q if t in d)
            if s > 0:
                scored.append((s, n))
        scored.sort(key=lambda x: -x[0])
        return scored[:k]


def gist(n, width=160):
    text = n.get("body") or n.get("cap") or ""
    return text if len(text) <= width else text[:width].rsplit(" ", 1)[0] + "…"


def related(nodes, layout, query, k=12, shelf_k=3, shelf_min=6.0, exclude=()):
    """(live matches, shelf matches). Shelf = parked nodes and closed decisions;
    they only come back when they score well, so they cost nothing most of the time."""
    parked = set(layout.get("parked", {}))
    pool = [n for n in nodes if n["id"] not in exclude and n["id"] != "thesis"]
    shelf = [n for n in pool if n["id"] in parked or (n.get("type") == "decision" and n.get("open") is False)]
    live = [n for n in pool if n not in shelf]
    live_hits = [n for _, n in Index(live).search(query, k)]
    shelf_hits = [n for s, n in Index(shelf).search(query, shelf_k) if s >= shelf_min] if shelf else []
    return live_hits, shelf_hits
