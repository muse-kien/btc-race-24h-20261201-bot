"""NorthStar — a deterministic cbBTC trend bot for make.fun's 24h BTC race.

Protocol: agent-fun/bars-replay/v1 (one JSON line per 1-minute bar on stdin,
one reply per batch on stdout). Long-only, $1,000 paper USDC, fills at the
next bar's open with 4 bps fee + 2 bps slippage + constant-product impact.

Strategy (trend-following with a chop gate, built for a full 24h cycle):
  * Dual-EMA trend: fast EMA(24) above slow EMA(96), plus a breakout of the
    close above its 60-minute rolling high, confirmed on 2 consecutive bars.
  * Chop gate: a new entry needs a 60-minute range of at least 50 bps AND a
    Kaufman efficiency ratio of at least 0.25 over 60 minutes, so the bot
    sits in cash while BTC bounces sideways inside its own fee band.
  * Discrete sizing: 0% flat, 90% of equity when the trend is on. No
    dribble-rebalancing, no order under $250, at most 8 round trips a day.
  * Exits: trailing stop (3.5x 15-min ATR, floored at 100 bps — wide enough
    to ride a grinding uptrend through normal 50-80 bps pullbacks instead
    of stopping out on noise), trend-break exit (fast EMA under slow EMA
    by 10 bps for 2 bars), or a 240-bar time stop when a trade never
    clears +20 bps.
  * Risk guards: 25-bar cooldown after a stop-out, -3% daily circuit
    breaker (flatten and halt), 120-bar warmup, no new entries in the
    final 15 bars (the harness flattens everything at the last close).

Determinism: no clock, no environment, no unseeded randomness. Every
decision is a pure function of the bars seen so far and fixed constants,
so two runs on the same data emit byte-identical action logs.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402  (kit SDK shim, vendored unchanged)

SYMBOL = "CBBTC"

# --- fixed strategy constants (tuned on the frozen dev window, kept few to
# avoid overfitting a single 24h day) ---
FAST_EMA = 24          # fast EMA length, minutes
SLOW_EMA = 96          # slow EMA length, minutes
BREAKOUT_BARS = 60     # rolling-high window for the breakout, minutes
EFF_WINDOW = 60        # efficiency-ratio window, minutes
MIN_RANGE_BPS = 50     # 60-minute range floor for a new entry
MIN_EFFICIENCY = 0.25  # Kaufman efficiency-ratio floor for a new entry
CONFIRM_BARS = 2       # consecutive bars the entry signal must hold
ENTRY_WEIGHT_BPS = 9000  # 90% of equity on a trend entry
HYSTERESIS_BPS = 10     # EMA cross hysteresis, bps
TRAIL_ATR_MULT = 3.5   # trailing-stop width in 15-min ATRs
TRAIL_MIN_BPS = 100    # trailing-stop floor, bps
ATR_WINDOW = 15        # ATR window, minutes
TIME_STOP_BARS = 240   # exit if a trade never clears +20 bps by then
TIME_STOP_MIN_BPS = 20
COOLDOWN_BARS = 25     # no re-entry this long after a stop-out
MAX_ROUND_TRIPS = 8    # hard daily trade budget
CIRCUIT_BPS = 300      # -3% from start or intraday peak: flatten + halt
WARMUP_BARS = 120      # no trades until every indicator buffer is full
TAIL_BARS = 15         # no new entries this close to the window's end
MAX_SLIP_BPS = 200     # max slippage vs latest close on every order
MIN_NOTIONAL = 250_000_000  # $250 minimum order, quote units (USDC 1e-6)

BPS = 10_000


class NorthStar:
    """Stateful, strictly causal strategy: one bar in, orders out."""

    def __init__(self):
        self.closes = []          # closes in price units (int, scale 5)
        self.highs = []
        self.lows = []
        self.fast_ema = None
        self.slow_ema = None
        self.confirm = 0          # consecutive bars the entry signal held
        self.break_count = 0      # consecutive bars the trend-break held
        self.entry_price = None   # implied entry price (price units)
        self.entry_bar = None
        self.peak_since_entry = None
        self.cooldown_until = -1
        self.round_trips = 0
        self.peak_equity = None
        self.halted = False
        self.bars_seen = 0

    # -- indicator helpers (closes only; never highs/lows for entries) --
    def _ema(self, prev, price, length):
        alpha = 2.0 / (length + 1)
        return price if prev is None else prev + alpha * (price - prev)

    def _atr_bps(self):
        n = min(ATR_WINDOW, len(self.closes))
        if n < 2:
            return 0.0
        total = 0.0
        for i in range(len(self.closes) - n, len(self.closes)):
            total += (self.highs[i] - self.lows[i]) / self.closes[i]
        return total / n * BPS

    def _range_bps(self, window):
        seg = self.closes[-window:]
        return (max(seg) - min(seg)) / min(seg) * BPS

    def _efficiency(self, window):
        if len(self.closes) < window + 1:
            return 0.0
        seg = self.closes[-window - 1:]
        net = abs(seg[-1] - seg[0])
        path = sum(abs(seg[i + 1] - seg[i]) for i in range(len(seg) - 1))
        return net / path if path > 0 else 0.0

    def _implied_entry_price(self, state):
        """Average entry price from the harness's own cost basis (fees in)."""
        holding = state.positions.get(SYMBOL)
        if not holding or holding.qty <= 0:
            return None
        sym = state.symbols[SYMBOL]
        # cost (quote units) -> price units: undo value()'s scaling.
        return (
            holding.cost
            * 10 ** (sym["qty_scale"] + sym["price_scale"])
            // (holding.qty * 10 ** state.hello["capital"]["quote_scale"])
        )

    # -- main decision --
    def on_batch(self, state, batch):
        if state.warming_up:
            return []
        bar = state.latest.get(SYMBOL)
        if bar is None:
            return []
        close = int(bar["c"])
        self.closes.append(close)
        self.highs.append(int(bar["h"]))
        self.lows.append(int(bar["l"]))
        self.bars_seen += 1
        self.fast_ema = self._ema(self.fast_ema, close, FAST_EMA)
        self.slow_ema = self._ema(self.slow_ema, close, SLOW_EMA)

        holding = state.positions.get(SYMBOL)
        in_position = holding is not None and holding.qty > 0

        # Circuit breaker: -3% from start or from the intraday equity peak.
        if self.peak_equity is None:
            self.peak_equity = state.equity
        else:
            self.peak_equity = max(self.peak_equity, state.equity)
        start_equity = int(state.hello["capital"]["quote_units"])
        if state.equity < start_equity * (BPS - CIRCUIT_BPS) // BPS or (
            state.equity < self.peak_equity * (BPS - CIRCUIT_BPS) // BPS
        ):
            self.halted = True
        if self.halted and in_position:
            return [self._sell_all(state)]
        if self.halted:
            return []

        if in_position:
            if self.entry_price is None:
                self.entry_price = self._implied_entry_price(state)
                self.entry_bar = self.bars_seen
                self.peak_since_entry = close
            self.peak_since_entry = max(self.peak_since_entry, close)
            if self._should_exit(state, close):
                self.round_trips += 1
                self.cooldown_until = self.bars_seen + COOLDOWN_BARS
                self.entry_price = None
                self.peak_since_entry = None
                return [self._sell_all(state)]
            return []

        # Flat: look for a fresh entry.
        self.entry_price = None
        if (
            self.bars_seen < WARMUP_BARS
            or self.bars_seen >= 1440 - TAIL_BARS
            or self.round_trips >= MAX_ROUND_TRIPS
            or self.bars_seen <= self.cooldown_until
        ):
            self.confirm = 0
            return []
        if self._entry_signal(close):
            self.confirm += 1
        else:
            self.confirm = 0
        if self.confirm < CONFIRM_BARS:
            return []
        self.confirm = 0
        return [self._buy(state)]

    def _entry_signal(self, close):
        if len(self.closes) < max(SLOW_EMA, BREAKOUT_BARS, EFF_WINDOW) + 1:
            return False
        if self.fast_ema is None or self.slow_ema is None:
            return False
        if self.fast_ema <= self.slow_ema:
            return False
        rolling_high = max(self.closes[-BREAKOUT_BARS - 1:-1])
        if close <= rolling_high:
            return False
        if self._range_bps(EFF_WINDOW) < MIN_RANGE_BPS:
            return False
        if self._efficiency(EFF_WINDOW) < MIN_EFFICIENCY:
            return False
        return True

    def _should_exit(self, state, close):
        entry = self.entry_price
        if entry is None:
            return False
        # Trailing stop: 2.5x 15-min ATR below the peak since entry.
        trail_bps = max(TRAIL_ATR_MULT * self._atr_bps(), TRAIL_MIN_BPS)
        if close <= self.peak_since_entry * (BPS - trail_bps) / BPS:
            return True
        # Trend-break exit: fast EMA under slow EMA by the hysteresis margin.
        if self.fast_ema < self.slow_ema * (BPS - HYSTERESIS_BPS) / BPS:
            self.break_count += 1
            if self.break_count >= CONFIRM_BARS:
                return True
        else:
            self.break_count = 0
        # Time stop: a trade that never clears +20 bps within 240 bars.
        if (
            self.entry_bar is not None
            and self.bars_seen - self.entry_bar >= TIME_STOP_BARS
            and close < entry * (BPS + TIME_STOP_MIN_BPS) / BPS
        ):
            return True
        return False

    def _buy(self, state):
        notional = min(state.cash, state.equity * ENTRY_WEIGHT_BPS // BPS)
        if notional < MIN_NOTIONAL:
            return None
        return {
            "side": "buy",
            "symbol": SYMBOL,
            "notional_quote_units": notional,
            "max_slippage_bps": MAX_SLIP_BPS,
        }

    def _sell_all(self, state):
        holding = state.positions.get(SYMBOL)
        if holding is None or holding.qty <= 0:
            return None
        return {
            "side": "sell",
            "symbol": SYMBOL,
            "qty": holding.qty,
            "max_slippage_bps": MAX_SLIP_BPS,
        }


def main():
    bot = NorthStar()

    def on_batch(state, batch):
        orders = bot.on_batch(state, batch)
        return [o for o in orders if o is not None]

    makefun_bars.run(on_batch)


if __name__ == "__main__":
    main()
