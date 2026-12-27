"""Calm Favorite Basket — live bot for predicted-predictions-week-01.

Runs on the entrant's own machine against https://api.predicted.gg during
the race window 2026-12-26T23:47Z .. 2027-01-02T23:47Z. Every race order
is tagged client_order_id "mf1.<commit8>.<n>".

Why this shape (MPPM gamma=10 over eight UTC daily splits):
The variance penalty is (gamma/2)*sigma^2, so a single binary coin-flip
is scored far worse than its expected return suggests, while paid places
still require beating the zero-return cash par. The book therefore holds
a diversified basket of moderate-to-strong favorites instead of a
lottery ticket:

- 8-10 contracts, whichever side (YES or NO) is the favorite, priced
  roughly 0.62-0.90 (a reduced-weight sleeve may reach 0.97 for
  long-dated near-certainties). The listed universe is small and most
  YES sides are longshots, so restricting to YES only would force
  concentrated, correlated picks; the favorite side is the same
  economics with real diversification.
- Tight books only (spread <= 0.03), real traded volume, one contract
  per event, at most two per theme cluster (Cuba / Iran / Fed / ...).
- Contracts ending after the race window are preferred: their mark
  moves in steps rather than resolving 0/1 inside a scored split.
  Contracts resolving inside the window are only used when they end
  on/after Dec 31 and are priced like near-certainties.
- ~60% of equity invested at full build, <= 8% per contract, entered
  in two clips per contract (>= 12 fills with margin), the second clip
  at least 12h later and only if price has not run away or broken down
  (no chasing, no aggressive averaging down).
- Take profit: sell half at >= 0.93 or +12% versus entry, sell the
  rest at >= 0.97. Stop: exit a contract that falls 15% relative to
  entry. Hard stop: equity 4% below start liquidates and stops.
- From Jan 1 12:00Z the book trims in stages toward cash so the final
  splits lock in the result instead of riding binary marks; only
  near-certain (>= 0.95) positions may ride to the deadline.
- No new entries after Dec 30, no second clips after Dec 31 12:00Z.
- If instruments or prices cannot be fetched, the tick places no
  orders at all — never trade blind.

Prices come from Polymarket's public API (predicted.gg serves no
quotes): Gamma for the market list, CLOB books for best bid/ask, the
same public source the starter documents. Symbols are rebuilt from
market slugs exactly the way predicted.gg names them.

State lives outside the repo in ~/.predicted/predictions-week-state.json
(order counter, picks, clips, entry prices) so restarts never re-place
a clip or reuse a client_order_id. The API key is read from CT_API_KEY
or ~/.predicted/predictions-week01.json and is never committed.

Usage:
  RACE_COMMIT8=<8 hex> python3 python/main.py          # one tick
  RACE_COMMIT8=<8 hex> python3 python/main.py --loop   # tick every 30 min
  python3 python/main.py --status                      # read-only report
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131 Safari/537.36"
KEY_PATH = Path.home() / ".predicted" / "predictions-week01.json"
STATE_PATH = Path.home() / ".predicted" / "predictions-week-state.json"

RACE_END = datetime(2027, 1, 2, 23, 47, tzinfo=timezone.utc).timestamp()
NEW_ENTRIES_CLOSE = datetime(2026, 12, 30, 23, 59, tzinfo=timezone.utc).timestamp()
CLIP2_DEADLINE = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc).timestamp()
TRIM_START = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc).timestamp()
FLATTEN_BY = datetime(2027, 1, 2, 20, 0, tzinfo=timezone.utc).timestamp()
DAY = 86_400

START_EQUITY = 100_000.0
STOP_EQUITY = 96_000.0
TARGET_TOTAL = 0.60          # fraction of equity invested at full build
MAX_PER_CONTRACT = 0.08
MIN_PICKS, MAX_PICKS = 8, 10
CORE_MIN, CORE_MAX = 0.62, 0.90     # favorite band, full weight
SLEEVE_MAX = 0.97                   # long-dated near-certainties, half weight
MAX_SPREAD = 0.03
MIN_VOL24 = 25_000.0
CLIP_GAP_SEC = 12 * 3600
MAX_ORDERS_PER_TICK = 4
TAKE_PROFIT_PRICE = 0.93
TAKE_PROFIT_REL = 0.12
LOCK_PRICE = 0.97
STOP_REL = -0.15

CLUSTERS = {
    "cuba": ("cuba", "diaz", "canel", "havana"),
    "iran": ("iran", "hormuz", "houthi", "taiz"),
    "france": ("french", "france", "lisnard", "melenchon", "bardella", "philippe", "villepin"),
    "bitcoin": ("bitcoin", "satoshi"),
    "fed": ("fed", "interest_rate"),
    "us_politics": ("trump", "president", "democratic", "republican", "hegseth", "maduro", "putin", "xi_jinping"),
    "ai": ("ai_model", "openai", "google", "chip"),
}


# ---------------------------------------------------------------- http --

def api_key() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    return json.loads(KEY_PATH.read_text())["api_key"]


def http_json(url: str, payload=None, key: str | None = None, timeout: int = 30,
              retries: int = 0):
    """JSON request via curl. api.predicted.gg truncates large bodies
    read through urllib (IncompleteRead on the instruments list, plain
    or gzipped); curl reads them whole. Retries are only for idempotent
    reads (market data, account, positions) — never for orders."""
    cmd = ["curl", "-sS", "--compressed", "-A", UA,
           "-H", "Accept: application/json",
           "-H", "Content-Type: application/json",
           "-X", "GET" if payload is None else "POST", url]
    if key:
        cmd += ["-H", f"Authorization: Bearer {key}"]
    if payload is not None:
        cmd += ["-d", json.dumps(payload)]
    cmd += ["-w", "\n%{http_code}"]
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True,
                                 timeout=timeout)
            if out.returncode != 0:
                raise RuntimeError(f"curl rc={out.returncode}: "
                                   f"{out.stderr[:200]}")
            body, _, code = out.stdout.rpartition("\n")
            if not code.startswith("2"):
                raise RuntimeError(f"HTTP {code} {url}: {body[:300]}")
            return json.loads(body)
        except RuntimeError as exc:
            if str(exc).startswith("HTTP"):
                raise  # a venue answer, not a transport failure
            last = exc
        except Exception as exc:  # timeouts, bad JSON
            last = exc
        if attempt < retries:
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{url}: {last}") from last


def api(path: str, payload=None):
    return http_json(API + path, payload, key=api_key(),
                     retries=2 if payload is None else 0)


# ---------------------------------------------------------------- state --

def load_state() -> dict:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text())
    return {"seq": 0, "picks": {}, "log": [], "meta": {}, "meta_at": 0,
            "stopped": False, "fills": 0}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(STATE_PATH)


# ------------------------------------------------------- market data ----

def contract_symbol(slug: str, side: str, token: str) -> str:
    """predicted.gg's symbol for one side of a Polymarket market."""
    suffix = f"_{side}.POLYMARKET"
    name = re.sub(r"[^A-Z0-9]+", "_", slug.upper()).strip("_")
    room = 64 - len(suffix)
    if len(name) > room:
        digest = hashlib.sha256(f"{name}:{token}".encode()).hexdigest()[:8].upper()
        name = f"{name[:room - 9].rstrip('_')}_{digest}"
    return name + suffix


def list_instruments() -> list[dict]:
    items, cursor = [], ""
    while True:
        path = "/v1/instruments?asset_class=prediction&resolution_status=open&limit=500"
        if cursor:
            path += f"&cursor={quote(cursor, safe='')}"
        page = api(path)
        items += [i for i in page["items"]
                  if i.get("tradable") and not i.get("close_only")]
        cursor = page.get("next_cursor") if page.get("has_more") else ""
        if not cursor:
            return items


def polymarket_meta(symbols: set[str]) -> dict:
    """Map predicted.gg symbols to Polymarket token/volume/end via Gamma."""
    found: dict[str, dict] = {}
    for offset in range(0, 1000, 100):
        markets = http_json(
            "https://gamma-api.polymarket.com/markets?active=true&closed=false"
            f"&order=volume24hr&ascending=false&limit=100&offset={offset}",
            timeout=20, retries=2)
        for m in markets:
            tokens = m.get("positionIds" if m.get("version") == "v2"
                           else "clobTokenIds") or []
            if isinstance(tokens, str):
                tokens = json.loads(tokens)
            if not m.get("slug") or len(tokens) != 2:
                continue
            for side, token in zip(("YES", "NO"), tokens):
                sym = contract_symbol(m["slug"], side, token)
                if sym in symbols:
                    ends = 0.0
                    if m.get("endDate"):
                        try:
                            ends = datetime.fromisoformat(
                                m["endDate"].replace("Z", "+00:00")).timestamp()
                        except ValueError:
                            ends = 0.0
                    found[sym] = {"token": token,
                                  "vol24": float(m.get("volume24hr") or 0),
                                  "ends_at": ends}
        if len(markets) < 100 or len(found) == len(symbols):
            break
    return found


def fetch_books(tokens: list[str]) -> dict[str, tuple[float, float]]:
    books: dict[str, tuple[float, float]] = {}
    for i in range(0, len(tokens), 20):
        chunk = tokens[i:i + 20]
        for doc in http_json("https://clob.polymarket.com/books",
                             [{"token_id": t} for t in chunk], timeout=20, retries=2):
            bids = [float(x["price"]) for x in doc.get("bids") or []]
            asks = [float(x["price"]) for x in doc.get("asks") or []]
            if bids and asks:
                books[doc["asset_id"]] = (max(bids), min(asks))
    return books


def cluster_of(symbol: str) -> str:
    low = symbol.lower()
    for name, words in CLUSTERS.items():
        if any(w in low for w in words):
            return name
    return symbol.split("_")[0].lower()


def candidates(state: dict, now: float) -> list[dict]:
    """Ranked favorite-side candidates with live book prices.

    Raises on any data failure so the caller can skip the tick entirely.
    """
    instruments = list_instruments()
    by_symbol = {i["symbol"]: i for i in instruments}
    if not by_symbol:
        raise RuntimeError("no open prediction instruments")
    meta = state.get("meta") or {}
    if now - float(state.get("meta_at") or 0) > DAY or not meta:
        meta = polymarket_meta(set(by_symbol))
        state["meta"], state["meta_at"] = meta, now
    usable = {s: m for s, m in meta.items() if s in by_symbol}
    if len(usable) < MIN_PICKS:
        raise RuntimeError(f"only {len(usable)} instruments mapped to Polymarket")
    books = fetch_books([m["token"] for m in usable.values()])
    if not books:
        raise RuntimeError("empty Polymarket books")

    rows = []
    for sym, m in usable.items():
        book = books.get(m["token"])
        if not book:
            continue
        bid, ask = book
        mid, spread = (bid + ask) / 2, ask - bid
        ends = float(m.get("ends_at") or 0)
        if spread > MAX_SPREAD or m["vol24"] < MIN_VOL24:
            continue
        if ends and ends < now + 12 * 3600:
            continue  # resolves almost immediately: pure binary jump
        core = CORE_MIN <= mid <= CORE_MAX
        sleeve = CORE_MAX < mid <= SLEEVE_MAX and ends > RACE_END + 7 * DAY
        inside = ends <= RACE_END
        if inside and not (mid >= 0.80 and ends >= RACE_END - 2 * DAY):
            continue  # in-window resolution only for late near-certainties
        if not (core or sleeve):
            continue
        # Score: band centre, volume, tight spread, post-window end.
        score = (1.0 - abs(mid - 0.78)) \
            + 0.15 * math.log10(max(m["vol24"], 1) / MIN_VOL24) \
            - 4.0 * spread \
            + (0.25 if ends > RACE_END + 2 * DAY else 0.0) \
            - (0.20 if inside else 0.0)
        rows.append({"symbol": sym, "mid": mid, "bid": bid, "ask": ask,
                     "spread": spread, "vol24": m["vol24"], "ends_at": ends,
                     "event": by_symbol[sym].get("event_id") or sym,
                     "name": by_symbol[sym].get("name") or sym,
                     "cluster": cluster_of(sym), "sleeve": sleeve,
                     "score": score})
    rows.sort(key=lambda r: r["score"], reverse=True)
    return rows


GENERIC_TOKENS = {"WILL", "BEFORE", "DECEMBER", "JANUARY", "PRESIDENT",
                  "PRESIDENTIAL", "ELECTION", "DEMOCRATIC", "REPUBLICAN",
                  "NOMINATION", "POLYMARKET", "THROUGH", "CONTINUES",
                  "LEADER", "REGIME"}


def name_tokens(symbol: str) -> set[str]:
    base = re.sub(r"_(YES|NO)\.POLYMARKET$", "", symbol)
    return {t for t in base.split("_")
            if len(t) >= 6 and t not in GENERIC_TOKENS and not t.isdigit()}


def choose_basket(rows: list[dict], held: set[str]) -> list[dict]:
    """Greedy diversified basket: one per event, <=2 per cluster, and no
    two contracts sharing a distinctive name token (e.g. the same person
    in a nomination and a general-election market are one bet, not two)."""
    picks, events, clusters, tokens = [], set(), {}, set()
    for row in rows:
        if row["symbol"] in held:
            continue
        if row["event"] in events or clusters.get(row["cluster"], 0) >= 2:
            continue
        if name_tokens(row["symbol"]) & tokens:
            continue
        picks.append(row)
        events.add(row["event"])
        tokens |= name_tokens(row["symbol"])
        clusters[row["cluster"]] = clusters.get(row["cluster"], 0) + 1
        if len(picks) >= MAX_PICKS:
            break
    # Weights by tier, scaled to the total target, capped per contract.
    raw = [0.035 if p["sleeve"] else 0.065 if p["mid"] <= 0.85 else 0.055
           for p in picks]
    scale = TARGET_TOTAL / sum(raw) if raw else 1.0
    for pick, weight in zip(picks, raw):
        pick["weight"] = min(MAX_PER_CONTRACT, weight * scale)
    return picks


# ---------------------------------------------------------------- orders --

def place(state: dict, commit8: str, payload: dict, note: str) -> dict:
    state["seq"] += 1
    payload["client_order_id"] = f"mf1.{commit8}.{state['seq']}"
    save_state(state)  # counter is durable before the order leaves
    resp = api("/v1/orders", payload)
    order = resp.get("order") or {}
    filled = float(order.get("filled_qty") or 0)
    if filled > 0:
        state["fills"] = int(state.get("fills") or 0) + 1
    entry = {"ts": datetime.now(timezone.utc).isoformat(), "note": note,
             "client_order_id": payload["client_order_id"],
             "symbol": payload["symbol"], "side": payload["side"],
             "status": order.get("status"), "filled_qty": order.get("filled_qty"),
             "order_id": order.get("id")}
    state["log"].append(entry)
    save_state(state)
    print(json.dumps(entry))
    return resp


def floor_qty(qty: float) -> str:
    return f"{math.floor(qty * 100 + 1e-9) / 100:.2f}"


def sell(state, commit8, symbol, qty_text, note):
    return place(state, commit8,
                 {"symbol": symbol, "asset_class": "prediction",
                  "side": "sell", "type": "market", "qty": qty_text,
                  "time_in_force": "gtc"}, note)


def equity_and_positions() -> tuple[float, float, dict]:
    acct = api("/v1/account")
    equity = float(acct.get("equity") or 0)
    if equity <= 0:
        raise RuntimeError(f"implausible equity {equity}: {str(acct)[:200]}")
    pos = api("/v1/positions")
    positions = {item["symbol"]: item for item in pos.get("items", [])}
    return equity, float(acct.get("cash") or 0), positions


# ------------------------------------------------------------------ tick --

def tick(commit8: str) -> None:
    now = time.time()
    state = load_state()
    equity, cash, positions = equity_and_positions()
    held = {s: float(p.get("qty") or 0) for s, p in positions.items()
            if float(p.get("qty") or 0) > 0}
    print(f"{datetime.now(timezone.utc).isoformat()} equity={equity:.2f} "
          f"cash={cash:.2f} positions={held} fills={state.get('fills', 0)}")
    if now > RACE_END:
        print("race window over; no orders")
        return
    if state.get("stopped"):
        print("hard stop hit earlier; no orders")
        return

    # Prices first: any failure means no orders this tick.
    try:
        rows = candidates(state, now)
    except Exception as exc:
        print(f"market data failed, tick skipped: {exc}", file=sys.stderr)
        return
    save_state(state)  # persist refreshed meta cache
    price = {r["symbol"]: r for r in rows}
    # Held contracts may have left the candidate band; price them too.
    missing = [s for s in held if s not in price]
    if missing:
        meta = state.get("meta") or {}
        toks = {s: meta[s]["token"] for s in missing if s in meta}
        if toks:
            try:
                books = fetch_books(list(toks.values()))
                for sym, tok in toks.items():
                    if tok in books:
                        bid, ask = books[tok]
                        price[sym] = {"symbol": sym, "mid": (bid + ask) / 2,
                                      "bid": bid, "ask": ask}
            except Exception as exc:
                print(f"held-position pricing failed: {exc}", file=sys.stderr)

    orders = 0

    def budget() -> bool:
        return orders < MAX_ORDERS_PER_TICK

    # Hard stop: liquidate everything and stop for the week.
    if equity < STOP_EQUITY and held:
        state["stopped"] = True
        for sym in list(held):
            sell(state, commit8, sym, str(positions[sym].get("qty")), "hard-stop")
            orders += 1
        save_state(state)
        return

    picks: dict = state.setdefault("picks", {})

    # --- exits first: stop-loss, take-profit, staged trim ---------------
    for sym, qty in list(held.items()):
        if not budget():
            break
        row = price.get(sym)
        if not row:
            continue
        mid = row["mid"]
        pick = picks.get(sym, {})
        entry = float(pick.get("entry_avg") or 0)
        qty_text = str(positions[sym].get("qty"))
        rel = (mid / entry - 1) if entry > 0 else 0.0
        if entry > 0 and rel <= STOP_REL:
            sell(state, commit8, sym, qty_text, f"stop {rel:.1%}")
            pick["closed"] = "stop"
            orders += 1
        elif mid >= LOCK_PRICE and entry > 0 and entry < LOCK_PRICE:
            sell(state, commit8, sym, qty_text, f"lock @{mid:.3f}")
            pick["closed"] = "lock"
            orders += 1
        elif entry > 0 and ((mid >= TAKE_PROFIT_PRICE and entry <= CORE_MAX)
                            or rel >= TAKE_PROFIT_REL) \
                and not pick.get("tp_half_done"):
            half = floor_qty(qty / 2)
            if float(half) >= 5:
                sell(state, commit8, sym, half, f"take-profit half {rel:.1%}")
                pick["tp_half_done"] = True
                orders += 1
        elif now >= TRIM_START and mid < 0.95:
            stage = int(pick.get("trim_stage") or 0)
            # Stage 0 from Jan 1 12:00Z: sell half. Stage 1 on Jan 2:
            # sell half of what remains. Stage 2 by Jan 2 20:00Z: flat,
            # unless the position is a near-certainty riding to settle.
            want = None
            if stage == 0:
                want = qty / 2
            elif stage == 1 and now >= RACE_END - DAY:
                want = qty / 2
            elif stage >= 2 and now >= FLATTEN_BY:
                want = qty
            if want is not None:
                text = qty_text if want >= qty else floor_qty(want)
                if float(text) >= 5 or text == qty_text:
                    sell(state, commit8, sym, text, f"trim stage {stage}")
                    pick["trim_stage"] = stage + 1
                    orders += 1
        if sym in picks:
            picks[sym] = pick
    save_state(state)

    # --- entries ---------------------------------------------------------
    active = {s for s, p in picks.items() if not p.get("closed")}
    if now <= NEW_ENTRIES_CLOSE and len(active) < MIN_PICKS:
        for row in choose_basket(rows, active | set(held)):
            if len(active) >= MAX_PICKS:
                break
            picks[row["symbol"]] = {
                "weight": row["weight"], "event": row["event"],
                "cluster": row["cluster"], "ends_at": row["ends_at"],
                "name": row["name"], "clips": [], "entry_avg": 0.0,
                "entry_notional": 0.0}
            active.add(row["symbol"])
        save_state(state)

    for sym, pick in list(picks.items()):
        if not budget():
            break
        if pick.get("closed") or now >= TRIM_START:
            continue
        row = price.get(sym)
        if not row:
            continue
        clips = pick.get("clips") or []
        if len(clips) >= 2:
            continue
        if clips:
            last = clips[-1]
            if now - float(last["ts"]) < CLIP_GAP_SEC:
                continue
            if now > CLIP2_DEADLINE:
                continue
            # Second clip only into a calm book: no chasing a runaway,
            # no averaging into a breakdown.
            first_price = float(clips[0]["price_est"])
            if not (first_price - 0.06 <= row["mid"] <= first_price + 0.05):
                continue
            if row["mid"] >= TAKE_PROFIT_PRICE:
                continue
        if not (CORE_MIN - 0.03 <= row["mid"] <= SLEEVE_MAX):
            continue
        target = START_EQUITY * float(pick["weight"])
        spent = float(pick.get("entry_notional") or 0)
        notional = target / 2 if not clips else target - spent
        held_value = held.get(sym, 0.0) * row["mid"]
        notional = min(notional, MAX_PER_CONTRACT * equity - held_value,
                       cash - 500.0)
        if notional < 500:
            continue
        resp = place(state, commit8,
                     {"symbol": sym, "asset_class": "prediction",
                      "side": "buy", "type": "market",
                      "notional": f"{notional:.2f}",
                      "time_in_force": "gtc"},
                     f"clip {len(clips) + 1} @{row['mid']:.3f}")
        order = resp.get("order") or {}
        fill_price = row["ask"]
        for field in ("avg_fill_price", "average_fill_price", "fill_price",
                      "price"):
            if order.get(field):
                try:
                    fill_price = float(order[field])
                    break
                except (TypeError, ValueError):
                    pass
        clips.append({"ts": now, "notional": notional,
                      "price_est": fill_price})
        pick["clips"] = clips
        total = spent + notional
        pick["entry_avg"] = (float(pick.get("entry_avg") or 0) * spent
                             + fill_price * notional) / total
        pick["entry_notional"] = total
        picks[sym] = pick
        cash -= notional
        orders += 1
        save_state(state)

    print(f"tick done: {orders} order(s), picks={sorted(active)}, "
          f"fills={state.get('fills', 0)}")


def status() -> int:
    state = load_state()
    equity, cash, positions = equity_and_positions()
    print(json.dumps({"equity": equity, "cash": cash,
                      "positions": positions,
                      "fills": state.get("fills", 0),
                      "seq": state.get("seq", 0),
                      "picks": state.get("picks", {})}, indent=2))
    try:
        rows = candidates(state, time.time())
    except Exception as exc:
        print(f"candidate scan failed: {exc}", file=sys.stderr)
        return 1
    print("\ntop candidates (favorite side):")
    for row in choose_basket(rows, set()):
        end = datetime.fromtimestamp(row["ends_at"], timezone.utc).date() \
            if row["ends_at"] else "?"
        print(f"  {row['mid']:.3f} w={row['weight']:.1%} "
              f"vol24=${row['vol24']:,.0f} end={end} {row['symbol']}")
        print(f"      {row['name']}")
    return 0


def main() -> int:
    if "--status" in sys.argv:
        return status()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{8}", commit8):
        print("RACE_COMMIT8 must be the first 8 hex chars of the submitted "
              "commit", file=sys.stderr)
        return 2
    if "--loop" in sys.argv:
        while True:
            try:
                tick(commit8)
            except Exception as exc:  # keep the week alive through hiccups
                print(f"tick error: {exc}", file=sys.stderr)
            time.sleep(1800)
    tick(commit8)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
