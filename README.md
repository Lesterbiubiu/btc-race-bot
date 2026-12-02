[![make.fun](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)
[![Rank](https://make.fun/badge/btc-race-4h-20261201-1000/Lesterbiubiu/btc-race-bot/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)
[![Reward](https://make.fun/badge/btc-race-4h-20261201-1000/Lesterbiubiu/btc-race-bot/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)

# BTC Scalp Race Bot — make.fun `btc-race-4h-20261201-1000`

A trading bot for the make.fun BTC scalp race: it trades Coinbase Wrapped BTC
(cbBTC) on 1-minute on-chain bars with $1,000 of paper money. Simulation only —
no real money is traded.

## Strategy

Two pieces, both simple and robust (no overfitting to the dev window):

1. **Core — slow trend.** Long **$800** of CBBTC while `EMA(80) > EMA(160)` on
   1-minute closes, otherwise flat. The slow filter rides the trend and
   barely whipsaws. It rebalances $100 at a time.
2. **Satellite — trade-count engine.** A **$100** slice toggled every **10 bars**
   (on for 10 bars, off for 10). This guarantees ~24 trades per 240-bar
   block, above the 20-trade race guardrail, at ~$0.15 per round trip.

Why this shape: on the dev window every frequent-trading signal tested (EMA
cross, RSI/Bollinger, momentum, Donchian, dip-buy) **loses money** — the
1-minute signal edge (~11 bps gross per round trip) is below the ~15 bps
round-trip cost (4 bps fee + 2 bps slippage + ~9 bps price impact at $100
size). Buy-and-hold makes +$25.32 but only 1 trade and fails the guardrail.
So the core captures the drift and the satellite buys the trade count as
cheaply as possible.

Robustness details (all found by testing, not assumed):

- A slice that drifts just under $100 is closed by selling the **whole
  position** (always allowed), never by a sub-$100 partial sell (the market
  rejects it — this silently stalled the satellite for whole blocks).
- The satellite slice is tracked exactly from the fills (tagged client IDs),
  so a rejected order can never leave it stuck on or off.
- The core is $800, not $900, so there is always cash headroom for the
  satellite buy (a fully-invested book rejects every further buy).
- Integer EMAs, no clock, no randomness, no network, no files: two runs on
  the same data produce byte-identical replies.

## Verified results (frozen 24h dev window, 1,440 bars)

Run through the real protocol (`python3 -P -s main.py`) against the
published dev window with the exact fill model (next-open fills, 4 bps fee
+ 2 bps slippage + constant-product impact), twice:

| Metric | Result | Requirement |
|---|---|---|
| Net PnL | **+$10.25** | > $0 (dev gate) |
| Trades filled | **170** | ≥ 20 per 240-bar block |
| Trades per 240-bar block | **42, 24, 32, 24, 24, 24** (min 24) | ≥ 20 |
| Buys below $100 | **0** | none |
| Orders rejected | **0** | — |
| Max drawdown | **2.11%** | ≤ 25% |
| Determinism | byte-identical replies on 2 runs | required |
| Fees paid | $7.69 | — |

## Layout

- `main.py` — the bot (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — byte-identical copy of the kit's Python shim
  (`sdk/makefun_bars.py`); the grader runs `python3 -P -s /bot/main.py`.
- `README.md`, `LICENSE` (MIT).

## Run locally

```sh
python3 -P -s main.py   # reads agent-fun/bars-replay/v1 on stdin, replies on stdout
```

## License

MIT. See `LICENSE`.
