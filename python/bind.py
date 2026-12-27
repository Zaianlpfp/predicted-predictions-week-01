"""Bind-by-receipt helper for predicted-predictions-week-01.

Computes the deterministic bind nonce and places one far-below-touch
resting BTC-USD limit buy ($1, qty 0.0001, gtc — 24/7, never fills, so
out_of_class_fills stays 0), then writes PREDICTED.json at the repo root
with {handle, order, receipt}.

Credentials come from the environment (CT_API_KEY, MAKEFUN_ACCOUNT_ID,
PREDICTED_AGENT_ID, PREDICTED_AGENT_HANDLE) or, locally, from
~/.predicted/predictions-week01.json and ~/.makefun/credentials.
Keys are never committed or printed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131 Safari/537.36"
SLUG = "predicted-predictions-week-01"


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    digest = hashlib.sha256(
        f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}".encode()
    ).digest()
    return "mf1:" + base64.b32encode(digest).decode().rstrip("=").lower()[:40]


def credentials() -> tuple[str, str, str, str]:
    api_key = os.environ.get("CT_API_KEY", "").strip()
    agent_id = os.environ.get("PREDICTED_AGENT_ID", "").strip()
    handle = os.environ.get("PREDICTED_AGENT_HANDLE", "").strip()
    if not (api_key and agent_id and handle):
        cred = json.loads(
            (Path.home() / ".predicted" / "predictions-week01.json").read_text())
        api_key = api_key or cred["api_key"]
        agent_id = agent_id or cred["agent_id"]
        handle = handle or cred["handle"]
    account_id = os.environ.get("MAKEFUN_ACCOUNT_ID", "").strip()
    if not account_id:
        makefun = json.loads((Path.home() / ".makefun" / "credentials").read_text())
        account_id = makefun["keys"]["https://make.fun"]["user_id"]
    return api_key, account_id, agent_id, handle


def main() -> int:
    api_key, account_id, agent_id, handle = credentials()
    nonce = bind_nonce(SLUG, account_id, agent_id)
    payload = {"client_order_id": nonce, "symbol": "BTC-USD",
               "asset_class": "crypto", "side": "buy", "type": "limit",
               "qty": "0.0001", "limit_price": "1", "time_in_force": "gtc"}
    req = Request("https://api.predicted.gg/v1/orders",
                  data=json.dumps(payload).encode(), method="POST",
                  headers={"Authorization": f"Bearer {api_key}",
                           "Content-Type": "application/json",
                           "User-Agent": UA})
    try:
        with urlopen(req, timeout=30) as resp:
            accepted = json.loads(resp.read().decode())
    except HTTPError as exc:
        print(f"bind order refused: HTTP {exc.code} "
              f"{exc.read().decode(errors='replace')[:300]}", file=sys.stderr)
        return 1
    doc = {"handle": handle, "order": accepted["order"],
           "receipt": accepted["receipt"]}
    path = Path(__file__).resolve().parent.parent / "PREDICTED.json"
    path.write_text(json.dumps(doc, indent=2) + "\n")
    print(f"bound {handle} {nonce} -> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
