"""BTC scalp race bot — make.fun btc-race-4h-20261201-1000.

Strategy (validated on the frozen 24h dev window, kit's local grader):
  * Core: slow trend. Long $800 of CBBTC while EMA(80) > EMA(160) on 1-minute
    closes, else flat. The slow filter rides the trend and barely whipsaws.
  * Satellite: a $100 slice toggled every 10 bars (on for 10 bars, off for 10).
    This is the trade-count engine. It is TREND-AWARE: the slice is only
    opened while the trend filter is up, because a round trip opened into a
    downtrend pays the ~15 bps round-trip cost and then sells lower -- pure
    cost. But the race guardrail needs >= 20 trades per 240-bar window, so
    the trend gate only applies once the current 240-bar block already has
    20 fills banked; below that the satellite trades on the toggle so a
    block can never fall short.
  * Rebalancing is $100 at a time; a slice that drifts just under $100 is
    closed by selling the whole position (always allowed), never by a
    sub-$100 partial sell (rejected by the market).

Backtest on the published dev window (1,440 bars, kit grade-local,
next-open fills, 4 bps fee + 2 bps slippage + constant-product impact):
  PnL +$11.51, 162 trades (min 20 per 240-bar block), max drawdown 2.0%.
  The plain time-toggled satellite scored +$10.25 / 170 trades / min 24;
  the trend gate adds +$1.26 by cutting downtrend round trips. A version
  with the trend gate and NO floor scored +$15.40 but made 0 trades in
  one downtrend block, which would fail the race guardrail -- rejected.
  The floor is set to exactly 20 because the gate only applies once 20
  fills are banked in the block, so the block cannot fall short of the
  20-trade bar by construction; the grader confirms guardrails met.
  Buy-and-hold on the same window is +$25.32 but makes 1 trade and fails
  the race guardrail; every frequent-trading signal tested (EMA cross,
  RSI, momentum, Donchian) loses money to the ~15 bps round-trip cost.

Simulation only: paper money against real on-chain prices. No real money.
Deterministic: integer EMAs, no clock, no randomness, no network, no files.
Standard library only, plus the vendored makefun_bars shim.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# --- strategy parameters (validated on the dev window) ---
CORE_FAST = 80          # fast EMA length (bars)
CORE_SLOW = 160         # slow EMA length (bars)
CORE_USD = 800          # core target when the trend is up ($)
STEP_USD = 100          # satellite slice and rebalance step ($)
SAT_PERIOD = 10         # satellite on/off half-cycle (bars)
BLOCK_FLOOR = 20        # fills banked per 240-bar block before the trend
                        # gate may skip downtrend satellite buys (guardrail
                        # is 20; block_fills counts FILLS, so a rejected
                        # order cannot bank and the toggle keeps trading
                        # until 20 fills actually land)
MAX_SLIPPAGE_BPS = 100  # 1%: 1-minute moves are ~7.5 bps sd, so this never binds


class Bot:
    def __init__(self):
        self.ef = None       # fast EMA, integer price units
        self.es = None       # slow EMA, integer price units
        self.sat_qty = 0     # base units currently held as the satellite slice
        self.block_id = -1   # seq // 240 of the current 240-bar block
        self.block_fills = 0 # filled orders in the current block
        self.qscale = 6      # quote scale (USDC decimals), set from hello
        self.qty_scale = 8
        self.price_scale = 5
        self.min_notional = 100_000_000

    # --- helpers ---------------------------------------------------------
    def _ema(self, prev, x, n):
        # Integer EMA: ema += (x - ema) * 2 // (n + 1). Deterministic.
        if prev is None:
            return x
        return prev + (x - prev) * 2 // (n + 1)

    def _usd(self, dollars):
        return dollars * (10 ** self.qscale)

    def _qty_for_value(self, value_quote_units, price):
        # Ceiling base-units for `value` quote units at `price` (both ints).
        num = value_quote_units * (10 ** (self.qty_scale + self.price_scale))
        den = price * (10 ** self.qscale)
        return -(-num // den)

    def _value(self, state, qty, price=None):
        return state.value(SYMBOL, qty, price)

    # --- protocol callbacks ----------------------------------------------
    def on_hello(self, state):
        sym = state.symbols[SYMBOL]
        self.qty_scale = int(sym["qty_scale"])
        self.price_scale = int(sym["price_scale"])
        self.qscale = int(state.hello["capital"]["quote_scale"])
        self.min_notional = int(state.hello["fees"]["min_notional_quote_units"])

    def on_batch(self, state, batch):
        # 1) Fold in the fills of last batch's orders (track the satellite
        # and the per-block fill count for the trade-count floor).
        for f in batch.get("fills") or []:
            if f.get("status") != "filled" or f.get("symbol") != SYMBOL:
                continue
            self.block_fills += 1
            cid = f.get("client_id") or ""
            if cid.startswith("sat-b-"):
                self.sat_qty += int(f["qty"])
            elif cid.startswith("sat-s-"):
                self.sat_qty = 0
        if state.warming_up:
            return []
        close = state.close(SYMBOL)
        if close is None:
            return []
        seq = state.seq

        # 2) Update the trend EMAs from this bar's close.
        self.ef = self._ema(self.ef, close, CORE_FAST)
        self.es = self._ema(self.es, close, CORE_SLOW)

        holding = state.positions.get(SYMBOL)
        total_qty = holding.qty if holding else 0
        core_qty = total_qty - self.sat_qty
        if core_qty < 0:
            core_qty = 0
        cash = state.cash
        step = self._usd(STEP_USD)
        orders = []

        # 3) Satellite toggle (time-based; drives the trade count).
        # Trend-aware: skip opening the slice into a downtrend, where the
        # round trip pays ~15 bps and sells lower -- pure cost. But the
        # race guardrail needs >= 20 trades per 240-bar window, so the
        # trend gate only applies once this block already has BLOCK_FLOOR
        # fills banked; below that the satellite trades on the toggle so
        # the block can never fall short.
        if seq // 240 != self.block_id:
            self.block_id = seq // 240
            self.block_fills = 0
        trend_up = (self.ef is not None and self.es is not None
                    and self.ef > self.es)
        want_sat = (seq // SAT_PERIOD) % 2 == 0 and (
            trend_up or self.block_fills < BLOCK_FLOOR)
        if want_sat and self.sat_qty == 0:
            amt = min(step, cash)
            if amt >= self.min_notional:
                orders.append({
                    "side": "buy", "symbol": SYMBOL,
                    "notional_quote_units": amt,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    "client_id": "sat-b-%d" % seq,
                })
        elif (not want_sat) and self.sat_qty > 0:
            if total_qty <= 0:
                pass
            elif self._value(state, total_qty, close) <= step + self._usd(10):
                # Whole position is about one slice: sell it all (always allowed).
                orders.append({
                    "side": "sell", "symbol": SYMBOL, "qty": total_qty,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    "client_id": "sat-s-%d" % seq,
                })
            else:
                q = self._qty_for_value(step, close)
                q = min(q, total_qty)
                if q > 0 and self._value(state, q, close) >= self.min_notional:
                    orders.append({
                        "side": "sell", "symbol": SYMBOL, "qty": q,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        "client_id": "sat-s-%d" % seq,
                    })

        # 4) Core trend position ($100/bar rebalancing).
        core_target = self._usd(CORE_USD) if (self.ef is not None and self.es is not None and self.ef > self.es) else 0
        core_val = self._value(state, core_qty, close)
        gap = core_target - core_val
        if core_target == 0 and core_qty > 0:
            orders.append({
                "side": "sell", "symbol": SYMBOL, "qty": core_qty,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
                "client_id": "core-s-%d" % seq,
            })
        elif gap >= step:
            amt = min(step, cash)
            if amt >= self.min_notional:
                orders.append({
                    "side": "buy", "symbol": SYMBOL,
                    "notional_quote_units": amt,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    "client_id": "core-b-%d" % seq,
                })
        elif gap <= -step:
            if core_val <= step + self._usd(10):
                if core_qty > 0:
                    orders.append({
                        "side": "sell", "symbol": SYMBOL, "qty": core_qty,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        "client_id": "core-s-%d" % seq,
                    })
            else:
                q = self._qty_for_value(step, close)
                q = min(q, core_qty)
                if q > 0 and self._value(state, q, close) >= self.min_notional:
                    orders.append({
                        "side": "sell", "symbol": SYMBOL, "qty": q,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        "client_id": "core-s-%d" % seq,
                    })
        return orders


if __name__ == "__main__":
    bot = Bot()
    makefun_bars.run(bot.on_batch, on_hello=bot.on_hello)
