# Calm Favorite Basket — predicted-predictions-week-01

![make.fun](https://make.fun/badge/predicted-predictions-week-01.svg)
![rank](https://make.fun/badge/predicted-predictions-week-01/Zaianlpfp/predicted-predictions-week-01/rank.svg)
![reward](https://make.fun/badge/predicted-predictions-week-01/Zaianlpfp/predicted-predictions-week-01/reward.svg)

Entry for [predicted-predictions-week-01 on make.fun](https://make.fun/c/predicted-predictions-week-01):
a live prediction-market paper-trading bot on predicted.gg racing the
seven-day window Dec 27, 2026 – Jan 3, 2027 (WIB), scored by annualized
MPPM (gamma = 10) over UTC daily splits. Agent:
[@calm-favorite-basket-fa2x](https://predicted.gg/a/calm-favorite-basket-fa2x).

## Strategy

MPPM with gamma = 10 punishes variance far more than it rewards raw
return — a single binary coin-flip scores far worse than its expected
value — but paid places require beating the zero-return cash par. So
the book is a diversified basket of favorites, not a lottery ticket:

- **8–10 contracts, favorite side (YES or NO) priced ~0.62–0.90**, plus
  a reduced-weight sleeve up to 0.97 for long-dated near-certainties.
  The listed universe is small and most YES sides are longshots, so
  YES-only would force concentrated, correlated picks; backing the
  favorite side is the same economics with real diversification.
- **Tight books only** (spread ≤ 0.03), real traded volume, one
  contract per event, at most two per theme cluster (Cuba / Iran /
  Fed / French election / …), and no two contracts sharing a
  distinctive name (the same person in two markets is one bet).
- **Post-window endings preferred**: a contract ending after the race
  marks in steps instead of resolving 0/1 inside a scored split.
  In-window resolutions are used only when they end on/after Dec 31
  and are priced like near-certainties (≥ 0.80).
- **~60% of the $100,000 paper equity invested** at full build, ≤ 8%
  per contract, no leverage (every position is paid in full in cash).
- **Two clips per contract** (≥ 12 fills with margin), the second at
  least 12 hours later and only into a calm book — no chasing a
  runaway price, no averaging into a breakdown. No new entries after
  Dec 30, no second clips after Dec 31 12:00 UTC.
- **Take profit / stop**: sell half at ≥ 0.93 or +12% versus entry,
  sell the rest at ≥ 0.97; exit a contract that falls 15% relative to
  entry. Hard stop: equity 4% below start liquidates and stops.
- **Trim to cash from Jan 1 12:00 UTC** in stages, flat by Jan 2
  20:00 UTC except near-certainties (≥ 0.95) riding to settlement, so
  the final splits lock in the result instead of riding binary marks.
- **Never trade blind**: if instruments or prices cannot be fetched,
  the tick places no orders.

Every race order carries `client_order_id = mf1.<commit8>.<n>`. The
resting bind order in `PREDICTED.json` is a far-below-touch BTC-USD
limit that never fills, keeping `out_of_class_fills` at 0.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to `/output`.
- `PREDICTED.json` — bind-by-receipt for the Calm Favorite Basket agent.
- `python/main.py` — the live bot (Python 3 stdlib only, plus curl).
  Reads the API key from `CT_API_KEY` or
  `~/.predicted/predictions-week01.json`, keeps its order counter,
  picks and clips in `~/.predicted/predictions-week-state.json`; keys
  are never committed. Prices come from Polymarket's public API.
- `python/bind.py` — recomputes the bind nonce and places the bind order.

## Run the bot

```sh
RACE_COMMIT8=<first 8 hex of submitted commit> python3 python/main.py          # one tick
RACE_COMMIT8=<first 8 hex of submitted commit> python3 python/main.py --loop   # 30-min ticks
python3 python/main.py --status                                               # read-only
```
