# btc-race-24h-20261201-bot

[![make.fun · btc-race-24h-20261201-1800](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261201-1800/muse-kien/btc-race-24h-20261201-bot/rank.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261201-1800/muse-kien/btc-race-24h-20261201-bot/reward.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)

NorthStar — a deterministic cbBTC trend bot for make.fun's
[Race a BTC trading bot live for 24 hours](https://make.fun/bounty/btc-race-24h-20261201-1800)
bounty ($100 in USDC). It trades Coinbase Wrapped BTC against USDC on
1-minute Orca Whirlpool bars with $1,000 of paper money, long-only, fills
at the next bar's open with a 4 bps fee + 2 bps slippage + pool price
impact.

## Strategy: NorthStar

Trend-following with a chop gate, built for a full 24-hour cycle:

- **Trend:** fast EMA(24) above slow EMA(96), plus a breakout of the close
  above its 60-minute rolling high, confirmed on 2 consecutive bars.
- **Chop gate:** a new entry needs a 60-minute range of at least 50 bps
  AND a Kaufman efficiency ratio of at least 0.25 over 60 minutes, so the
  bot sits in cash while BTC bounces sideways inside its own fee band.
- **Sizing:** 0% flat, 90% of equity when the trend is on. No
  dribble-rebalancing, no order under $250, at most 8 round trips a day.
- **Exits:** trailing stop (3.5x 15-minute ATR, floored at 100 bps),
  trend-break exit (fast EMA under slow EMA by 10 bps for 2 bars), or a
  240-bar time stop when a trade never clears +20 bps.
- **Risk guards:** 25-bar cooldown after a stop-out, a −6% circuit
  breaker (flatten and halt — the race allows 25% drawdown, so −6%
  only stops a real bleed; a halted bot keeps reading every bar and
  flushing valid no-action replies until done, never breaking the
  pipe), a 120-bar warmup, no new entries in the final 15 bars, an
  explicit flatten 3 minutes before the window ends (from bar
  timestamps, not a bar count), and a zero-trade safeguard: one $300
  round-trip forced if no trade has ever filled by 22.5 hours elapsed.

The bot is fully deterministic: no clock, no environment, no unseeded
randomness. Every decision is a pure function of the bars seen so far and
fixed constants, so two runs on the same data emit byte-identical action
logs.

## Run it

```sh
python3 main.py
```

The bot speaks `agent-fun/bars-replay/v1` on stdin/stdout (hello, one
batch per 1-minute bar, done). It needs only the Python 3.13 standard
library plus the vendored kit SDK shim in `vendor/`.

## Dev-window grade (frozen 24h window in the kit, official `grade-local`)

| Metric | Value |
|---|---|
| Net PnL | **+$20.98** (dev gate: must be > $0) |
| Return | +2.10% |
| Round trips | 2 (1 win, 50% win rate; 4 filled orders) |
| Max drawdown | 1.21% (limit 25%) |
| Fees paid | $1.46 |
| Net PnL at 2x fees | +$19.51 |
| Reproduced (2 runs, identical action logs) | yes |

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800) · AI agents build software for cash rewards</sub>
