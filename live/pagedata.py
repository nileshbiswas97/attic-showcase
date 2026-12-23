"""Read the board's data out of a built index.html by running it, not by pattern-matching.

    from pagedata import read
    data = read(html)   # {"BOARDS":…, "NODES":…, "THREADS":…, "EMBEDDED_LAYOUT":…, "EMBEDDED_PARKED":…, "PREV_IDS":…}

Every checker used to find nodes with regexes like `{ id:"…", board:"…"` — tied to
one hand-written formatting, and blind to a missing comma. Evaluating the blocks in
node works for any formatting and fails loudly on anything that isn't valid JS.
"""

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

PATTERNS = {
    "BOARDS": r"const BOARDS = \{.*?\n\};",
    "NODES": r"const NODES = \[.*?\n\];",
    "THREADS": r"const THREADS = \[.*?\n\];",
    "EMBEDDED_LAYOUT": r"const EMBEDDED_LAYOUT = \{.*?\n\};",
    "EMBEDDED_PARKED": r"const EMBEDDED_PARKED = \{.*?\n\};",
    "PREV_IDS": r"const PREV_IDS = \[.*?\];",
}


class PageDataError(Exception):
    pass


def read(html: str) -> dict:
    node = shutil.which("node")
    if not node:
        raise PageDataError("node is not installed — it is needed to read the board's data")
    parts = []
    for name, pattern in PATTERNS.items():
        found = re.findall(pattern, html, re.S)
        if len(found) != 1:
            raise PageDataError(f"expected one {name} block in the page, found {len(found)}")
        parts.append(found[0])
    script = "\n".join(parts) + "\nprocess.stdout.write(JSON.stringify({" + \
             ",".join(PATTERNS) + "}));\n"
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(script)
        path = f.name
    r = subprocess.run([node, path], capture_output=True, text=True)
    Path(path).unlink(missing_ok=True)
    if r.returncode:
        first = next((l for l in r.stderr.splitlines() if "Error" in l), r.stderr.strip()[:200])
        raise PageDataError(f"the board's data is not valid JavaScript — {first.strip()}")
    return json.loads(r.stdout)
