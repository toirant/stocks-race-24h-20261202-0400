[![make.fun](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/toirant/stocks-race-24h-20261202-0400/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/toirant/stocks-race-24h-20261202-0400/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)

# Momentum-weighted rotation bot

Entry for [Race a tokenized stock trading bot live for 24 hours](https://make.fun/bounty/stocks-race-24h-20261202-0400) on make.fun.

The bot trades the four xStocks (NVDAX, QQQX, SPYX, TSLAX) against USDC, minute
by minute, from $1,000 of paper money, over the `agent-fun/bars-replay/v1`
protocol (`main.py`, Python 3.13, standard library only).

## Strategy

Slow cross-sectional momentum, rebalanced once an hour:

- Each asset is scored on its trailing 240-minute return.
- The bot invests only while the basket as a whole is still trending up (mean
  240-minute return above 0.1%); when the trend fades it sells back to cash
  instead of holding through the chop.
- While invested it splits its money across the assets in proportion to their
  positive trailing returns, capped at 35% of equity per name, 90% invested
  overall.
- Rebalancing toward moving targets, with a $10 dead band, produces a steady
  trickle of small trades without paying a round trip on every minute of noise.

A full round trip costs about 40 bps (10 bps fee, 5 bps slippage, a few bps of
pool impact each way), so the bot never chases a move smaller than the trend
it is riding. It is long only, never uses leverage, and its orders are pure
functions of the bars it has been sent, so two runs on the same data answer
byte for byte alike.

## Local dev grade

Graded with the kit CLI on the published frozen 24-hour dev window:

- **Net PnL: +$10.01** (after every fee, slippage and price impact)
- **Trades: 24** (guardrail: at least 20)
- **Max drawdown: 1.02%** (guardrail: at most 25%)
- Fees: $2.47, rejected orders: 0, deterministic across runs (identical action logs)

For comparison, the kit baselines on the same window: buy-and-hold +$1.96
(4 trades), momentum −$36.40, ema-cross −$64.77, rsi-bollinger −$31.87.

## Layout

- `main.py` — the bot (entrypoint; original strategy code written for this entry)
- `vendor/makefun_bars.py` — the kit's Python protocol shim, copied byte for byte
- `LICENSE` — MIT
