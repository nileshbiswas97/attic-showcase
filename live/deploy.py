"""Publish site/ to Cloudflare Pages — and prove it reached production.

The 17 Aug lesson, encoded: wrangler prints "Success" for a preview deploy too.
So this always passes --branch main, then asks Cloudflare's own API what is live.
"""

import json
import os
import subprocess
import time
import urllib.request
from datetime import datetime, timezone

from config import ROOT

ACCOUNT = os.getenv("CLOUDFLARE_ACCOUNT_ID", "")
TOKEN = os.getenv("CLOUDFLARE_API_TOKEN", "")
PROJECT = os.getenv("ATTIC_PAGES_PROJECT", "")


class DeployError(Exception):
    pass


def latest():
    req = urllib.request.Request(
        f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/pages/projects/{PROJECT}/deployments?per_page=1",
        headers={"Authorization": f"Bearer {TOKEN}"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)["result"][0]


def deploy(message="Alfred"):
    # The box owns the board since 2 Oct 2026. A deploy from any other copy (the Mac's is a stale
    # snapshot) would roll production back to whatever that copy last saw.
    if os.getenv("ATTIC_ROLE") != "box":
        raise DeployError("only the box deploys the board now — this copy isn't the box (ATTIC_ROLE != box)")
    started = datetime.now(timezone.utc)
    env = {**os.environ, "CLOUDFLARE_API_TOKEN": TOKEN, "CLOUDFLARE_ACCOUNT_ID": ACCOUNT}
    r = subprocess.run(["npx", "--yes", "wrangler", "pages", "deploy", "site", "--project-name", PROJECT,
                        "--branch", "main", "--commit-message", message[:300], "--commit-dirty=true"],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    if r.returncode:
        raise DeployError(f"wrangler failed: {(r.stderr or r.stdout)[-400:]}")
    for _ in range(6):                     # the API can lag the upload by a few seconds
        d = latest()
        made = datetime.fromisoformat(d["created_on"].replace("Z", "+00:00"))
        if made >= started.replace(microsecond=0):
            if d.get("environment") != "production":
                raise DeployError(f"deployed, but as {d.get('environment')} — the board did not change")
            return d.get("url")
        time.sleep(3)
    raise DeployError("deploy finished but Cloudflare doesn't list it yet — check the dashboard")
