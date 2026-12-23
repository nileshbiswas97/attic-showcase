"""Follow one batch of invented messages through the real Attic pipeline.

    python run_sample.py            offline: no keys, no internet, no cost. The model's answers are
                                    read from sample_data/model_answers.json.
    python run_sample.py --live     asks Claude for real. Needs ANTHROPIC_API_KEY in .env.
    python run_sample.py --live --record     the same, and saves the answers for offline use.

What is real here: grouping, reading, the keyword search, the prompt, the checks on the model's answer
(live/guard.py), filing, placing, and the validation that gates publishing.
What is not: nothing goes to Telegram, nothing is published, and the sample links are invented, so their
contents come from sample_data/links.json rather than the web.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SAMPLE = ROOT / "sample_data"
ANSWERS = SAMPLE / "model_answers.json"
STORE, SITE, DATA = ROOT / "live/store", ROOT / "site", ROOT / "live/data"
MARK = ".sample"          # only folders this script made are ever cleared
VERDICT = {"up": "↑ strengthens", "down": "↓ weakens", "none": "→ no impact", "warn": "⚠ worth checking"}


def fresh_start():
    for folder in (STORE, SITE, DATA):
        if folder.exists():
            if not (folder / MARK).exists():
                sys.exit(f"{folder} already holds something this script didn't make, so it won't touch it.")
            shutil.rmtree(folder)
    shutil.copytree(SAMPLE / "store", STORE)
    (SITE / "media").mkdir(parents=True)
    DATA.mkdir(parents=True)
    for folder in (STORE, SITE, DATA):
        (folder / MARK).write_text("made by run_sample.py; safe to delete\n")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--live", action="store_true", help="ask Claude for real (costs a fraction of a cent)")
    p.add_argument("--record", action="store_true", help="with --live: save the answers")
    a = p.parse_args()
    if a.record and not a.live:
        p.error("--record needs --live")

    os.environ["ATTIC_AUTO_LOOKUPS_PER_DAY"] = "0"      # the sample never searches the web
    if not a.live:
        os.environ["ANTHROPIC_API_KEY"] = "not-used-offline"
    fresh_start()
    sys.path[:0] = [str(ROOT / "live"), str(ROOT)]
    import build
    import capture
    import mark_new
    import models
    import store_ops
    import worker
    from config import ANTHROPIC_API_KEY, FIRST_READ_MODEL
    if a.live and not ANTHROPIC_API_KEY:
        sys.exit("--live needs ANTHROPIC_API_KEY in .env (copy .env.example)")

    # the sample links don't exist on the web, so their contents come from a file
    pages = json.loads((SAMPLE / "links.json").read_text())
    capture.fetch_page = lambda url: {"url": url, **pages[url]}
    capture.fetch_video = lambda url: (pages[url]["transcript"], "", pages[url])
    save_image = store_ops.save_image
    store_ops.save_image = lambda src, name: None if str(src).startswith("http") else save_image(src, name)

    saved = json.loads(ANSWERS.read_text())
    ask, recorded = models.first_read, {}

    def first_read(model, system, content, schema, tag="", effort="low"):
        key = tag.split(" ", 1)[1]                       # "live [2, 3]" -> "[2, 3]"
        if not a.live:
            return json.loads(json.dumps(saved["answers"][key])), {}, 0.0, 0.0
        r = ask(model, system, content, schema, tag=tag, effort=effort)
        recorded[key] = json.loads(json.dumps(r[0]))
        return r

    models.first_read = first_read

    msgs = json.loads((SAMPLE / "messages.json").read_text())
    for m in msgs:
        m["images"] = [str(ROOT / i) for i in m["images"]]
    bundles = capture.bundle(msgs)
    print(f"Model answers: {'live from ' + FIRST_READ_MODEL if a.live else saved['source']}")
    print(f"{len(msgs)} messages came in, grouped into {len(bundles)} thoughts\n")

    cost = 0.0
    for b in bundles:
        for m in b:
            print(f"  in   #{m['id']}  {m['text']}" + ("  [+ screenshot]" if m["images"] else ""))
        r = worker.run(b, publish_site=False, tell=False)
        cost += r["usd"]
        cards = {n["id"]: n for n in store_ops.load()["nodes"]}
        for nid in r["filed"] + [x for x in r["merged"] if x]:
            n = cards[nid]
            print(f"  out  {VERDICT.get(n.get('verdict'), n['type'])}  ·  {n['board']}  ·  {n['title']}")
        for s in r["spoken"]:
            print(f"       reply: {s}")
        if not r["filed"] and r["chat"]:
            print("       answered in chat, no card made")
        for problem in r["problems"]:
            print(f"       check: {problem}")
        print()

    mark_new.main()
    build.write_site()
    print(flush=True)
    if shutil.which("node"):
        if subprocess.run([sys.executable, str(ROOT / "validate.py")]).returncode:
            sys.exit("the board failed validation; the real system would not publish it")
    else:
        print("(Node.js isn't installed, so the board validation step was skipped)")
    if a.live:
        print(f"cost of this run: ${cost:.4f}")
    if a.record:
        ANSWERS.write_text(json.dumps({"source": f"recorded from a real {FIRST_READ_MODEL} run",
                                       "answers": recorded}, ensure_ascii=False, indent=1) + "\n")
        print(f"answers saved to {ANSWERS.relative_to(ROOT)}")
    print("\nNow open site/index.html in a browser to see the board.")


if __name__ == "__main__":
    main()
