"""Render the board: live/store/*.json + live/template/index.html -> index.html

    ./.venv/bin/python live/build.py           # -> site/index.html + site/layout.json (what gets deployed)
    ./.venv/bin/python live/build.py --out X   # -> just X, for previews and tests

The store is the content; the template is the renderer. This is the only place
the two meet, so nothing ever edits HTML by hand — not a run, not the live worker.
"""

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STORE = ROOT / "store"
TEMPLATE = ROOT / "template" / "index.html"
SITE = ROOT.parent / "site"


def js(obj) -> str:
    """JSON that is also safe to drop inside an inline <script>.

    Content arrives from the open web, so a literal '</script>' (or an HTML
    comment opener) inside a string would end the script block early and blank
    the whole board. '<\\/' is the same string to JavaScript and inert to HTML.
    """
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/").replace("<!--", "<\\!--")


def one_per_line(items) -> str:
    return "[\n" + ",\n".join("  " + js(i) for i in items) + "\n]"


def keyed_per_line(d) -> str:
    return "{\n" + ",\n".join(f"  {js(k)}:{js(v)}" for k, v in d.items()) + "\n}"


def load(name):
    return json.loads((STORE / name).read_text())


def store_data() -> dict:
    return {
        "boards": load("boards.json"),
        "nodes": load("nodes.json"),
        "threads": load("threads.json"),
        "layout": load("layout.json"),
        "prev_ids": load("known_ids.json"),
    }


def render(data: dict | None = None, template: str | None = None) -> str:
    d = data or store_data()
    parts = {
        "BOARDS": keyed_per_line(d["boards"]),
        "NODES": one_per_line(d["nodes"]),
        "THREADS": one_per_line(d["threads"]),
        "EMBEDDED_LAYOUT": keyed_per_line(d["layout"]["nodes"]),
        "EMBEDDED_PARKED": keyed_per_line(d["layout"]["parked"]),
        "PREV_IDS": js(d["prev_ids"]),
    }
    html = template if template is not None else TEMPLATE.read_text()
    for name, literal in parts.items():
        token = f"__{name}__"
        if html.count(token) != 1:
            raise SystemExit(f"template must contain {token} exactly once")
        html = html.replace(token, literal)
    return html


def write_site():
    """The deployable copy. layout.json is written alongside because the phone's
    exported layout is compared against it and export_share reads it."""
    d = store_data()
    (SITE / "index.html").write_text(render(d))
    (SITE / "layout.json").write_text(json.dumps(d["layout"], indent=2, ensure_ascii=False) + "\n")
    return d


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", help="write only this file (preview/test); default builds site/")
    a = p.parse_args()
    if a.out:
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render())
        print(f"built {out}  ({out.stat().st_size:,} bytes)")
    else:
        d = write_site()
        print(f"built site/index.html + site/layout.json  ·  {len(d['nodes'])} nodes · "
              f"{len(d['threads'])} threads · {len(d['layout']['parked'])} parked")
